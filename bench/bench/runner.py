"""Execucao de uma janela: o protocolo de cada teste, validacao e gravacao no S3.

Protocolo: preparar a capacidade, conferir as rotas, aquecer, medir, pausar e
registrar. Teste invalido e refeito uma vez no fim da janela, e o original fica guardado com a marca.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import math
import os
import platform
import socket
import subprocess
import sys
import time
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path

from . import __version__, capacity, probe, wrk2
from .config import CONTAINER_MODELS, Profile, tasks_per_instance
from .plan import Target, TestSpec, build_plan

LOCK_FILE = "/var/lock/bench.lock"
COMMIT_FILE = Path("/opt/bench/COMMIT")
WRK2_COMMIT_FILE = Path("/usr/local/share/wrk2.commit")


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def stamp(t: dt.datetime) -> dict:
    return {"iso": t.isoformat(timespec="milliseconds"), "epoch_ms": int(t.timestamp() * 1000)}


@dataclass
class Endpoint:
    stack: str
    url: str
    function: str | None = None
    alias: str | None = None
    container: capacity.ContainerEndpoint | None = None


def endpoint_dict(ep: Endpoint) -> dict:
    """Endpoint para os metadados, com o do conteiner como dicionario (cluster, servico, ASG)."""
    return {**ep.__dict__, "container": asdict(ep.container) if ep.container else None}


def resolve_endpoint(cloud, target: Target) -> Endpoint:
    if target.model in ("lambda", "lambda-pc"):
        stack = target.model
        m = target.memory_mb
        return Endpoint(
            stack=stack,
            url=cloud.output(stack, f"Url{m}").rstrip("/"),
            function=cloud.output(stack, f"Function{m}"),
            alias=cloud.output(stack, f"Alias{m}") if stack == "lambda-pc" else None,
        )
    if target.model in CONTAINER_MODELS:
        ce = capacity.resolve(cloud, target.model)
        return Endpoint(stack=target.model, url=ce.url, container=ce)
    raise ValueError(f"modelo desconhecido: {target.model}")


@contextlib.contextmanager
def single_instance_lock():
    """Dois `bench run` ao mesmo tempo disputariam o gerador: o segundo falha na hora."""
    try:
        import fcntl
    except ImportError:  # Windows: so o ensaio local em modo --dry-run chega aqui
        yield
        return
    Path(LOCK_FILE).parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK_FILE, "w") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit("outro bench run esta rodando neste gerador")
        yield


def _imds() -> dict:
    """Identidade da instancia do gerador (IMDSv2). Vazio fora da EC2."""
    try:
        token_req = urllib.request.Request(
            "http://169.254.169.254/latest/api/token",
            method="PUT",
            headers={"X-aws-ec2-metadata-token-ttl-seconds": "60"},
        )
        token = urllib.request.urlopen(token_req, timeout=1).read().decode()
        out = {}
        for key in ("instance-id", "instance-type", "ami-id", "placement/availability-zone"):
            req = urllib.request.Request(
                f"http://169.254.169.254/latest/meta-data/{key}", headers={"X-aws-ec2-metadata-token": token}
            )
            out[key] = urllib.request.urlopen(req, timeout=1).read().decode()
        return out
    except Exception:
        return {}


def versions() -> dict:
    commit = os.environ.get("BENCH_COMMIT")
    if not commit and COMMIT_FILE.exists():
        commit = COMMIT_FILE.read_text().strip()
    if not commit:
        with contextlib.suppress(Exception):
            commit = subprocess.run(
                ["git", "describe", "--always", "--dirty"], capture_output=True, text=True, check=True
            ).stdout.strip()
    return {
        "bench": __version__,
        "repo_commit": commit,
        "wrk2_commit": WRK2_COMMIT_FILE.read_text().strip() if WRK2_COMMIT_FILE.exists() else None,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "hostname": socket.gethostname(),
        "generator": _imds(),
    }


class Runner:
    def __init__(self, profile: Profile, window: str, cloud=None, date: str | None = None, dry_run: bool = False,
                 out_dir: Path | None = None, wrk2_bin: str = wrk2.WRK2_BIN, log=print):
        self.p = profile
        self.window = window
        self.cloud = cloud
        self.dry_run = dry_run
        self.wrk2_bin = wrk2_bin
        self.log = log
        start = now_utc()
        self.date = date or start.astimezone(dt.timezone(dt.timedelta(hours=-3))).date().isoformat()
        # Uma pasta por execucao; o horario evita sobrescrever uma janela rodada de novo.
        self.run_id = f"{profile.name}/{self.date}-{window}-{start.strftime('%H%M%S')}"
        self.out_dir = (out_dir or Path("results")) / self.run_id
        self.bucket = None if dry_run else cloud.results_bucket
        self._seen_env_ids: dict[str, set[str]] = {}
        self._pc_on: dict[str, str] = {}  # funcao -> alias com PC ligado
        self._containers_on: dict[str, capacity.ContainerEndpoint] = {}  # modelo -> endpoint com capacidade
        self._capacity = None if dry_run else capacity.ContainerCapacity(cloud, log=log)

    # Gravacao: disco local e S3 (prefixo results/<execucao>/)
    def _save(self, rel: str, data, text: bool = False):
        path = self.out_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if text:
            path.write_text(data, encoding="utf8")
        else:
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf8")
        if self.bucket:
            key = f"results/{self.run_id}/{rel}"
            (self.cloud.put_text if text else self.cloud.put_json)(self.bucket, key, data)

    # Capacidade
    def _prepare(self, t: TestSpec, ep: Endpoint) -> dict:
        if t.target.model == "lambda":
            return self.cloud.reset_lambda(ep.function, f"{self.run_id}/{t.test_id}")
        if t.target.model == "lambda-pc":
            return self._ensure_pc(ep)
        return self._capacity.set_tasks(ep.container, t.capacity or 1)

    def _start_container_block(self, ep: Endpoint, tests: list[TestSpec]) -> dict:
        """Inicio do bloco: no EC2, todas as instancias que o bloco vai usar sobem de uma vez."""
        self._containers_on[ep.container.model] = ep.container
        if ep.container.asg:
            per = tasks_per_instance(self.p.raw, ep.container.model) if self.p.raw else 1
            n = math.ceil(max(t.capacity or per for t in tests) / per)
            self.log(f"{ep.container.model}: ligando {n} instancias")
            return self._capacity.set_instances(ep.container, n)
        return {}

    def _release_containers(self):
        for model, ce in list(self._containers_on.items()):
            try:
                self._capacity.release(ce)
            except Exception as e:  # segue para os outros; o problema fica no log da janela
                self.log(f"ERRO ao zerar {model}: {e!r}")
            del self._containers_on[model]

    def _ensure_pc(self, ep: Endpoint) -> dict:
        """Aplica o N no alias no inicio do bloco e espera READY; nos testes seguintes so confere."""
        lam = self.cloud.lambda_
        if ep.function not in self._pc_on:
            lam.put_provisioned_concurrency_config(
                FunctionName=ep.function, Qualifier=ep.alias,
                ProvisionedConcurrentExecutions=self.p.provisioned_concurrency,
            )
            self._pc_on[ep.function] = ep.alias
        t0 = time.time()
        while True:
            cfg = lam.get_provisioned_concurrency_config(FunctionName=ep.function, Qualifier=ep.alias)
            if cfg["Status"] == "READY":
                break
            if cfg["Status"] == "FAILED":
                raise RuntimeError(f"PC falhou: {cfg.get('StatusReason')}")
            time.sleep(10)
        return {"provisioned_concurrency": cfg["AllocatedProvisionedConcurrentExecutions"],
                "pc_wait_s": round(time.time() - t0, 1)}

    def _release_pc(self):
        """Remove o PC no fim do bloco: ele cobra por hora configurada mesmo sem trafego."""
        for fn, alias in list(self._pc_on.items()):
            self.cloud.lambda_.delete_provisioned_concurrency_config(FunctionName=fn, Qualifier=alias)
            self.log(f"PC removido de {fn}:{alias}")
            del self._pc_on[fn]

    # wrk2
    def _wrk2(self, url: str, rate: int, duration_s: int, conns: int) -> tuple[list[str], str, int]:
        cmd = wrk2.command(url, rate, duration_s, conns, self.p.wrk2.threads, self.wrk2_bin, self.p.wrk2.timeout_s)
        if self.dry_run:
            return cmd, "", 0
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=duration_s + 120)
        return cmd, res.stdout + ("\n# stderr\n" + res.stderr if res.stderr.strip() else ""), res.returncode

    def run_test(self, t: TestSpec, ep: Endpoint, attempt: int = 0) -> dict:
        test_id = t.test_id + (f"-r{attempt}" if attempt else "")
        url = ep.url + t.path
        meta: dict = {
            "run_id": self.run_id, "profile": self.p.name, "window": self.window, "date": self.date,
            "test_id": test_id, "attempt": attempt, **t.to_dict(), "url": url, "endpoint": endpoint_dict(ep),
            "ensaio": self.p.is_ensaio,
        }
        self.log(f"[{t.position:03d}] {t.target.key} {t.load} {t.rate} rps")
        if self.dry_run:
            warm_c = wrk2.connections(t.rate, self.p.wrk2.warmup_latency_ms, self.p.wrk2)
            meta["warmup_cmd"] = self._wrk2(url, t.rate, self.p.warmup_s, warm_c)[0]
            return meta

        # 1. Capacidade
        meta["capacity"] = {"prepared_at": stamp(now_utc()), **self._prepare(t, ep)}

        # 2. Conferir: uma requisicao por rota do perfil. A primeira, logo depois do reinicio, tem de ser fria.
        checks = [probe.get(ep.url + path) for path in self.p.loads.values()]
        meta["checks"] = checks
        seen = self._seen_env_ids.setdefault(ep.function or ep.url, set())
        env_ids = {c.get("headers", {}).get("x-env-id") for c in checks} - {None}
        if t.target.model in CONTAINER_MODELS:
            meta["model_ok"] = all((c.get("headers") or {}).get("x-model") == t.target.model for c in checks)
        if t.target.model == "lambda":
            first = checks[0].get("headers", {})
            meta["reset_ok"] = first.get("x-cold-start") == "true" and not (env_ids & seen)
        seen |= env_ids
        checks_ok = all(c.get("status") == 200 for c in checks)

        # 3. Aquecer (descartado). O C vem de uma latencia suposta, que o aquecimento mede.
        warm_c = wrk2.connections(t.rate, self.p.wrk2.warmup_latency_ms, self.p.wrk2)
        w_start = now_utc()
        w_cmd, w_out, w_rc = self._wrk2(url, t.rate, self.p.warmup_s, warm_c)
        w_end = now_utc()
        self._save(f"{test_id}/wrk2-warmup.txt", w_out, text=True)
        try:
            warm = wrk2.parse(w_out)
            warm_p99 = warm.percentiles_ms["p99"]
        except ValueError:
            warm, warm_p99 = None, self.p.wrk2.warmup_latency_ms
        meta["warmup"] = {"start": stamp(w_start), "end": stamp(w_end), "cmd": w_cmd, "connections": warm_c,
                          "returncode": w_rc, "p99_ms": warm_p99,
                          "summary": warm.to_dict() if warm else None}

        # 4. Medir
        conns = wrk2.connections(t.rate, max(warm_p99, 1.0), self.p.wrk2)
        with probe.CpuSampler() as cpu:
            m_start = now_utc()
            # A calibracao do wrk2 (os primeiros ~10 s) nao entra no histograma: ela vem antes dos duration_s medidos.
            cmd, out, rc = self._wrk2(url, t.rate, self.p.duration_s + self.p.wrk2.calibration_s, conns)
            m_end = now_utc()
        self._save(f"{test_id}/wrk2.txt", out, text=True)
        recorded = m_start + dt.timedelta(seconds=self.p.wrk2.calibration_s)
        meta["measure"] = {"start": stamp(m_start), "end": stamp(m_end), "recorded_start": stamp(recorded),
                           "calibration_s": self.p.wrk2.calibration_s, "cmd": cmd, "connections": conns,
                           "returncode": rc}
        meta["generator_cpu"] = cpu.summary()

        # Validacao automatica
        problems: list[str] = []
        try:
            result = wrk2.parse(out)
            meta["wrk2"] = result.to_dict()
            if result.requests_per_s < self.p.min_rate_fraction * t.rate:
                problems.append(f"taxa obtida de {result.requests_per_s:.2f} req/s, abaixo do minimo de "
                                f"{self.p.min_rate_fraction * t.rate:.2f} ({self.p.min_rate_fraction:.0%} de {t.rate})")
            # Erros raros da propria AWS (503 do API Gateway, 5xx do servico da Lambda) nao invalidam o teste ate a
            # fracao tolerada; a contagem fica nos metadados e entra na analise como metrica.
            allowed = math.ceil(self.p.max_error_fraction * result.requests)
            meta["errors"] = {"count": result.errors, "allowed": allowed, "fraction": self.p.max_error_fraction,
                              "rate": round(result.errors / result.requests, 6) if result.requests else None}
            if result.errors > allowed:
                se = result.socket_errors or {}
                conn = sum(v for k, v in se.items() if k != "timeout")
                problems.append(f"{result.errors} erros, acima dos {allowed} tolerados "
                                f"({self.p.max_error_fraction:.1%} de {result.requests}): {se.get('timeout', 0)} sem "
                                f"resposta em {self.p.wrk2.timeout_s} s, {conn} falhas de conexao, "
                                f"{result.non_2xx} respostas com status fora de 2xx")
        except ValueError as e:
            problems.append(f"saida do wrk2 ilegivel: {e}")
        if rc != 0:
            problems.append(f"wrk2 saiu com codigo {rc}")
        if not checks_ok:
            problems.append("checagem das rotas falhou")
        if meta.get("model_ok") is False:
            problems.append("a resposta veio de outro modelo (x-model)")
        if meta.get("reset_ok") is False:
            problems.append("o reinicio nao descartou os ambientes (checagem nao foi fria ou repetiu x-env-id)")
        cpu_mean = meta["generator_cpu"].get("mean")
        if cpu_mean is not None and cpu_mean > self.p.max_generator_cpu:
            problems.append(f"CPU do gerador {cpu_mean:.0%} acima de {self.p.max_generator_cpu:.0%}")
        meta["valid"] = not problems
        meta["problems"] = problems
        self._save(f"{test_id}/metadata.json", meta)
        self.log(f"      {'ok' if not problems else 'INVALIDO: ' + '; '.join(problems)}"
                 + (f" | p50 {meta['wrk2']['percentiles_ms']['p50']:.1f} ms p99 {meta['wrk2']['percentiles_ms']['p99']:.1f} ms"
                    if "wrk2" in meta else ""))

        # 5. Pausar
        time.sleep(self.p.pause_s)
        return meta

    def run(self) -> dict:
        # Tarefas por cenario nos conteineres, do piloto de capacidade (secao capacity do experiment.yaml).
        capacity_map = self.p.raw.get("capacity") or {}
        plan = build_plan(self.p, self.date, self.window, capacity_map)
        header = {
            "run_id": self.run_id, "profile": self.p.name, "window": self.window, "date": self.date,
            "seed": self.p.seed, "ensaio": self.p.is_ensaio, "started": stamp(now_utc()),
            "parameters": {k: v for k, v in self.p.__dict__.items() if k != "raw"},
            "capacity_map": capacity_map,
            "tests": [t.to_dict() for t in plan],
        }
        self.log(f"execucao {self.run_id}: {len(plan)} testes")
        if self.dry_run:
            return {**header, "dry_run": [self.run_test(t, Endpoint("?", "https://<url>")) for t in plan]}

        with single_instance_lock():
            header["versions"] = versions()
            self._save("plan.json", header)
            endpoints: dict[str, Endpoint] = {}
            functions: dict[str, dict] = {}
            blocks: dict[str, dict] = {}
            results: list[dict] = []
            failed_blocks: dict[str, str] = {}
            retry: list[TestSpec] = []
            try:
                for t in plan:
                    key = t.target.key
                    try:
                        if key in failed_blocks:
                            raise RuntimeError(f"o bloco nao pode comecar: {failed_blocks[key]}")
                        if key not in endpoints:
                            # Fim do bloco anterior: desliga o PC e zera os conteineres antes de seguir
                            if self._pc_on and t.target.model != "lambda-pc":
                                self._release_pc()
                            if self._containers_on:
                                self._release_containers()
                            try:
                                ep = resolve_endpoint(self.cloud, t.target)
                                if ep.function:
                                    functions[key] = self.cloud.function_info(ep.function)
                                    functions[key].pop("environment", None)
                                if ep.container:
                                    block_tests = [x for x in plan if x.target.key == key]
                                    blocks[key] = self._start_container_block(ep, block_tests)
                                endpoints[key] = ep
                            except Exception as e:
                                failed_blocks[key] = repr(e)
                                raise
                        results.append(self.run_test(t, endpoints[key]))
                    except Exception as e:  # um teste ou bloco quebrado nao derruba a janela
                        self.log(f"      ERRO: {e!r}")
                        results.append({"test_id": t.test_id, "valid": False, "problems": [f"erro: {e!r}"]})
                        self._save(f"{t.test_id}/error.json", {"error": repr(e), "test": t.to_dict()})

                # Refaz uma vez, no fim da janela, o que saiu invalido.
                # Os conteineres e o PC sao religados para a repeticao, pela mesma regra dos blocos.
                if self._pc_on:
                    self._release_pc()
                if self._containers_on:
                    self._release_containers()
                # Bloco que nem comecou (stack ausente, instancias que nao subiram) nao e repetido.
                retry = [t for t, r in zip(plan, results) if not r.get("valid") and t.target.key not in failed_blocks]
                for t in retry:
                    ep = endpoints.get(t.target.key)
                    try:
                        if ep is None:
                            raise RuntimeError("alvo sem endpoint (falhou ao resolver as saidas da stack)")
                        if ep.container and t.target.model not in self._containers_on:
                            if self._containers_on:
                                self._release_containers()
                            self._start_container_block(ep, [x for x in retry if x.target.key == t.target.key])
                        results.append(self.run_test(t, ep, attempt=1))
                    except Exception as e:
                        self.log(f"      ERRO na repeticao: {e!r}")
            finally:
                if self._pc_on:
                    self._release_pc()
                if self._containers_on:
                    self._release_containers()

            summary = {
                **{k: header[k] for k in ("run_id", "profile", "window", "date", "seed", "started")},
                "finished": stamp(now_utc()),
                "functions": functions,
                "container_blocks": blocks,
                "failed_blocks": failed_blocks,
                "tests": len(plan),
                "valid": sum(1 for r in results if r.get("valid") and not r.get("attempt")),
                "retried": len(retry),
                "valid_after_retry": sum(1 for r in results if r.get("valid") and r.get("attempt")),
                "invalid": [{"test_id": r.get("test_id"), "problems": r.get("problems")} for r in results if not r.get("valid")],
            }
            # Resultado final de cada teste: a repeticao, quando houve, vem depois da primeira tentativa.
            final = {r.get("test_id"): r for r in results}
            summary["invalid_final"] = [{"test_id": k, "problems": r.get("problems")}
                                        for k, r in final.items() if not r.get("valid")]
            self._save("summary.json", summary)
            self.log(f"fim: {summary['valid']}/{len(plan)} validos, {summary['valid_after_retry']}/{len(retry)} refeitos com sucesso")
            return summary
