"""Rajadas: cold start sob pico subito, no metodo do SeBS (bench burst).

Roda no gerador, fora das janelas da bateria. Para cada memoria da Lambda e cada carga, em cada ciclo:

1. reinicia a funcao (BENCH_RESET), o que descarta todos os ambientes;
2. dispara uma rajada de N requisicoes simultaneas, cada uma em conexao nova: todas caem em ambientes novos;
3. depois de uma pausa curta, dispara outra rajada de N: os N ambientes ja existem, entao todas sao quentes.

Na Lambda com PC, o controle usa N ambientes provisionados para uma rajada de N (nenhuma requisicao deve ter
inicializacao no caminho), em ciclos de duas rajadas, sem reinicio (o PC fica num alias de versao publicada, que
a variavel de ambiente nao atinge). O transbordo usa menos ambientes provisionados que a rajada: o que passa do
PC vai para ambientes sob demanda, frios na primeira vez. Como esses ambientes sob demanda nao podem ser
descartados pela API, o transbordo e uma unica rajada, na primeira carga, antes do controle.

Cada requisicao guarda os tempos de conexao (DNS, TCP e TLS), do envio ao primeiro byte e total, o status e os
cabecalhos do app e do API Gateway. A analise (bench burst-analyze, daqui) liga cada requisicao ao access log do
API Gateway pelo apigw-requestid e, por ele, ao platform.report da invocacao, de onde vem o initDurationMs. A
classificacao e a mesma da baixa taxa (lowrate.classify): so e fria a requisicao cujo tempo no servidor cobre a
inicializacao do report.
"""

from __future__ import annotations

import csv
import datetime as dt
import http.client
import statistics
import threading
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from .collect import REPORT_PATTERN, parse_access, parse_reports
from .lowrate import classify

PREFIX = "results/rajadas"
HEADERS = ("x-env-id", "x-cold-start", "x-init-type", "x-handler-ms", "x-model", "apigw-requestid")
TAIL_MS = 15_000


@dataclass(frozen=True)
class BurstConfig:
    size: int = 50
    cycles: int = 4
    memories_mb: tuple[int, ...] = (1769,)
    loads: tuple[str, ...] = ("ping",)
    pause_s: float = 2.0
    after_reset_s: float = 2.0
    pc_memory_mb: int | None = 1769
    pc_control: int = 50
    pc_spillover: int = 25
    timeout_s: float = 35.0
    paths: dict = field(default_factory=dict)
    ensaio: bool = False


def load_config(raw: dict, ensaio: bool = False) -> BurstConfig:
    b = raw.get("burst") or {}
    paths = (raw.get("bench") or {}).get("loads") or {}
    cfg = BurstConfig(
        size=int(b.get("size", 50)), cycles=int(b.get("cycles", 4)),
        memories_mb=tuple(int(m) for m in b.get("memories_mb", [1769])),
        loads=tuple(b.get("loads", ["ping"])),
        pause_s=float(b.get("pause_s", 2)), after_reset_s=float(b.get("after_reset_s", 2)),
        pc_memory_mb=b.get("pc_memory_mb"), pc_control=int(b.get("pc_control", 50)),
        pc_spillover=int(b.get("pc_spillover", 25)), timeout_s=float(b.get("timeout_s", 35)), paths=paths,
    )
    unknown = [x for x in cfg.loads if x not in paths]
    if unknown:
        raise SystemExit(f"burst.loads fora de bench.loads: {', '.join(unknown)}")
    if cfg.pc_spillover >= cfg.size or cfg.pc_control < cfg.size:
        raise SystemExit("burst: pc_spillover precisa ser menor que size, e pc_control ao menos size")
    if ensaio:  # rodada minima pelo mesmo codigo, para conferir o fluxo antes da rodada que vale
        cfg = replace(cfg, size=5, cycles=1, memories_mb=cfg.memories_mb[-1:], loads=cfg.loads[:1], pc_control=5,
                      pc_spillover=2, ensaio=True)
    return cfg


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def request(url: str, timeout_s: float) -> dict:
    """Uma requisicao em conexao nova, com os tempos separados (conexao, primeiro byte e total)."""
    parts = urlsplit(url)
    cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = cls(parts.hostname, parts.port, timeout=timeout_s)
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    sent = _now()
    t0 = time.perf_counter()
    out: dict = {"sent": sent.isoformat(timespec="milliseconds"), "sent_ms": int(sent.timestamp() * 1000)}
    try:
        conn.connect()
        t1 = time.perf_counter()
        conn.request("GET", path, headers={"Connection": "close"})
        res = conn.getresponse()
        t2 = time.perf_counter()
        res.read()
        t3 = time.perf_counter()
        out.update({"status": res.status, "connect_ms": round((t1 - t0) * 1000, 3),
                    "server_ms": round((t2 - t1) * 1000, 3), "total_ms": round((t3 - t0) * 1000, 3),
                    "headers": {h: res.getheader(h) for h in HEADERS}})
    except Exception as e:  # timeout, conexao recusada: a requisicao entra como erro
        out.update({"status": None, "error": repr(e), "total_ms": round((time.perf_counter() - t0) * 1000, 3)})
    finally:
        conn.close()
    return out


def fire(url: str, n: int, timeout_s: float, send=request) -> list[dict]:
    """N requisicoes ao mesmo tempo: cada thread espera na barreira e envia quando todas estao prontas."""
    barrier = threading.Barrier(n)
    results: list[dict | None] = [None] * n

    def worker(i):
        barrier.wait()
        results[i] = {"index": i, **send(url, timeout_s)}

    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout_s + 30)
    return [r if r is not None else {"index": i, "status": None, "error": "thread nao terminou"}
            for i, r in enumerate(results)]


def _spread_ms(rows: list[dict]) -> float | None:
    sent = [r["sent_ms"] for r in rows if r.get("sent_ms")]
    return max(sent) - min(sent) if sent else None


@dataclass
class Setup:
    """Uma configuracao medida: funcao, URL, grupos de log e, no PC, o alias."""
    key: str
    model: str
    memory_mb: int
    function: str
    url: str
    access_log_group: str
    alias: str | None = None


def setups(cloud, cfg: BurstConfig) -> list[Setup]:
    out = [Setup(f"lambda-{m}", "lambda", m, cloud.output("lambda", f"Function{m}"),
                 cloud.output("lambda", f"Url{m}").rstrip("/"), cloud.output("lambda", f"AccessLogGroup{m}"))
           for m in cfg.memories_mb]
    if cfg.pc_memory_mb:
        m = int(cfg.pc_memory_mb)
        out.append(Setup(f"lambda-pc-{m}", "lambda-pc", m, cloud.output("lambda-pc", f"Function{m}"),
                         cloud.output("lambda-pc", f"Url{m}").rstrip("/"),
                         cloud.output("lambda-pc", f"AccessLogGroup{m}"), alias=cloud.output("lambda-pc", f"Alias{m}")))
    return out


def set_pc(cloud, s: Setup, n: int, sleep=time.sleep, timeout_s: float = 900) -> dict:
    lam = cloud.lambda_
    lam.put_provisioned_concurrency_config(FunctionName=s.function, Qualifier=s.alias, ProvisionedConcurrentExecutions=n)
    t0 = time.time()
    while True:
        cfg = lam.get_provisioned_concurrency_config(FunctionName=s.function, Qualifier=s.alias)
        if cfg["Status"] == "READY" and cfg["AllocatedProvisionedConcurrentExecutions"] == n:
            return {"provisioned_concurrency": n, "pc_wait_s": round(time.time() - t0, 1)}
        if cfg["Status"] == "FAILED":
            raise RuntimeError(f"PC falhou: {cfg.get('StatusReason')}")
        if time.time() - t0 > timeout_s:
            raise TimeoutError(f"PC de {n} nao ficou pronto em {timeout_s / 60:.0f} min")
        sleep(10)


class BurstRun:
    def __init__(self, cloud, cfg: BurstConfig, log=print, sleep=time.sleep, fire_fn=fire):
        self.cloud = cloud
        self.cfg = cfg
        self.log = log
        self.sleep = sleep
        self.fire = fire_fn
        start = _now()
        self.run_id = ("ensaio-" if cfg.ensaio else "") + start.astimezone(
            dt.timezone(dt.timedelta(hours=-3))).strftime("%Y-%m-%d-%H%M%S")
        self.rows: list[dict] = []
        self.bursts: list[dict] = []

    def _burst(self, s: Setup, load: str, cycle: int, number: int, kind: str, extra: dict | None = None):
        url = s.url + self.cfg.paths[load]
        t0 = _now()
        rows = self.fire(url, self.cfg.size, self.cfg.timeout_s)
        info = {"setup": s.key, "model": s.model, "memory_mb": s.memory_mb, "load": load, "cycle": cycle,
                "burst": number, "kind": kind, "url": url, "start": t0.isoformat(timespec="milliseconds"),
                "end": _now().isoformat(timespec="milliseconds"), "size": self.cfg.size,
                "send_spread_ms": _spread_ms(rows), "errors": sum(1 for r in rows if r.get("status") != 200),
                **(extra or {})}
        self.bursts.append(info)
        for r in rows:
            self.rows.append({"run_id": self.run_id, **{k: info[k] for k in
                              ("setup", "model", "memory_mb", "load", "cycle", "burst", "kind")}, **r})
        cold = sum(1 for r in rows if (r.get("headers") or {}).get("x-cold-start") == "true")
        self.log(f"{s.key} {load} ciclo {cycle} rajada {number} ({kind}): {len(rows) - info['errors']}/{len(rows)} ok, "
                 f"{cold} em ambiente novo, envio espalhado em {info['send_spread_ms']} ms")

    def run_lambda(self, s: Setup):
        for load in self.cfg.loads:
            for cycle in range(1, self.cfg.cycles + 1):
                reset = self.cloud.reset_lambda(s.function, f"rajadas/{self.run_id}/{load}/{cycle}")
                self.sleep(self.cfg.after_reset_s)
                self._burst(s, load, cycle, 1, "apos-reinicio", {"reset": reset})
                self.sleep(self.cfg.pause_s)
                self._burst(s, load, cycle, 2, "em-seguida")

    def run_pc(self, s: Setup):
        try:
            # Transbordo primeiro, com o grupo sob demanda do alias ainda vazio (e uma rajada so: ver o topo).
            pc = set_pc(self.cloud, s, self.cfg.pc_spillover, self.sleep)
            load = self.cfg.loads[0]
            self._burst(s, load, 1, 1, "transbordo", pc)
            self.sleep(self.cfg.pause_s)
            self._burst(s, load, 1, 2, "transbordo-em-seguida", pc)
            pc = set_pc(self.cloud, s, self.cfg.pc_control, self.sleep)
            for load in self.cfg.loads:
                for cycle in range(1, self.cfg.cycles + 1):
                    self._burst(s, load, cycle, 1, "pc", pc)
                    self.sleep(self.cfg.pause_s)
                    self._burst(s, load, cycle, 2, "pc-em-seguida", pc)
                    self.sleep(self.cfg.pause_s)
        finally:
            # O PC cobra por hora configurada mesmo sem trafego.
            self.cloud.lambda_.delete_provisioned_concurrency_config(FunctionName=s.function, Qualifier=s.alias)
            self.log(f"PC removido de {s.function}:{s.alias}")

    def run(self) -> dict:
        bucket = self.cloud.results_bucket
        prefix = f"{PREFIX}/{self.run_id}"
        all_setups = setups(self.cloud, self.cfg)
        meta = {"run_id": self.run_id, "ensaio": self.cfg.ensaio, "started": _now().isoformat(timespec="milliseconds"),
                "config": {k: v for k, v in self.cfg.__dict__.items()},
                "setups": [s.__dict__ for s in all_setups], "functions": {}}
        from .runner import versions
        meta["versions"] = versions()
        failures = []
        for s in all_setups:
            info = self.cloud.function_info(s.function)
            info.pop("environment", None)
            meta["functions"][s.key] = info
            try:
                (self.run_pc if s.alias else self.run_lambda)(s)
            except Exception as e:  # uma configuracao quebrada nao derruba as outras
                self.log(f"ERRO em {s.key}: {e!r}")
                failures.append({"setup": s.key, "error": repr(e)})
            # Grava a cada configuracao: se o comando cair no meio, o que ja rodou fica no bucket.
            self.cloud.put_jsonl_gz(bucket, f"{prefix}/requests.jsonl.gz", self.rows)
            self.cloud.put_json(bucket, f"{prefix}/burst.json", {**meta, "bursts": self.bursts, "failures": failures})
        meta.update({"finished": _now().isoformat(timespec="milliseconds"), "bursts": self.bursts,
                     "failures": failures, "requests": len(self.rows)})
        self.cloud.put_json(bucket, f"{prefix}/burst.json", meta)
        self.log(f"fim: {len(self.bursts)} rajadas, {len(self.rows)} requisicoes em s3://{bucket}/{prefix}/")
        if failures:
            raise SystemExit(f"{len(failures)} configuracoes falharam: " + "; ".join(f["setup"] for f in failures))
        return meta


# Analise (daqui, depois de alguns minutos do fim)

def link(rows: list[dict], access: list[dict], reports: list[dict]) -> list[dict]:
    """Liga requisicao -> access log (requestId = apigw-requestid) -> platform.report (integrationRequestId)."""
    by_req = {a.get("requestId"): a for a in access}
    by_inv = {r["requestId"]: r for r in reports}
    out = []
    for r in rows:
        a = by_req.get((r.get("headers") or {}).get("apigw-requestid"))
        rep = by_inv.get(a.get("integrationRequestId")) if a else None
        init = rep.get("initDurationMs") if rep else None
        out.append({**r, "access_linked": a is not None, "report_linked": rep is not None,
                    "api_response_latency_ms": _num(a.get("responseLatency")) if a else None,
                    "api_integration_latency_ms": _num(a.get("integrationLatency")) if a else None,
                    "init_duration_ms": init, "duration_ms": rep.get("durationMs") if rep else None,
                    "billed_duration_ms": rep.get("billedDurationMs") if rep else None, "class": classify(r, init)})
    return out


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _med(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def _p90(xs):
    xs = sorted(x for x in xs if x is not None)
    if len(xs) < 2:
        return xs[0] if xs else None
    return statistics.quantiles(xs, n=10, method="inclusive")[-1]


def summarize(linked: list[dict]) -> list[dict]:
    """Uma linha por configuracao, carga e tipo de rajada, somando os ciclos."""
    groups: dict[tuple, list[dict]] = {}
    for r in linked:
        groups.setdefault((r["setup"], r["load"], r["kind"]), []).append(r)
    out = []
    for (setup, load, kind), rows in sorted(groups.items()):
        ok = [r for r in rows if r["class"] != "erro"]
        cold = [r for r in ok if r["class"] == "fria"]
        out.append({
            "setup": setup, "load": load, "kind": kind, "requests": len(rows), "errors": len(rows) - len(ok),
            "report_linked": sum(1 for r in rows if r["report_linked"]),
            "cold_in_path": len(cold), "new_env_without_init": sum(1 for r in ok if r["class"].startswith("ambiente")),
            "warm": sum(1 for r in ok if r["class"] == "quente"),
            "total_ms_median": _med(r.get("total_ms") for r in ok), "total_ms_p90": _p90(r.get("total_ms") for r in ok),
            "server_ms_median": _med(r.get("server_ms") for r in ok), "server_ms_p90": _p90(r.get("server_ms") for r in ok),
            "connect_ms_median": _med(r.get("connect_ms") for r in ok),
            "init_ms_median": _med(r["init_duration_ms"] for r in cold), "init_ms_p90": _p90(r["init_duration_ms"] for r in cold),
            "server_ms_median_cold": _med(r.get("server_ms") for r in cold),
            "server_ms_median_not_cold": _med(r.get("server_ms") for r in ok if r["class"] != "fria"),
        })
    return out


def _fmt(x, d=0):
    return "-" if x is None else f"{x:.{d}f}".replace(".", ",")


def analyze(cloud, run_id: str, out_dir: Path, log=print) -> str:
    bucket = cloud.results_bucket
    prefix = f"{PREFIX}/{run_id}"
    meta = cloud.get_json(bucket, f"{prefix}/burst.json")
    rows = cloud.get_jsonl_gz(bucket, f"{prefix}/requests.jsonl.gz")
    linked: list[dict] = []
    for s in meta["setups"]:
        mine = [r for r in rows if r["setup"] == s["key"]]
        if not mine:
            continue
        start = min(r["sent_ms"] for r in mine if r.get("sent_ms")) - 60_000
        end = max(r["sent_ms"] for r in mine if r.get("sent_ms")) + TAIL_MS + 60_000
        group = meta["functions"][s["key"]]["log_group"]
        reports = parse_reports(cloud.filter_logs(group, start, end, REPORT_PATTERN))
        access = parse_access(cloud.filter_logs(s["access_log_group"], start, end))
        got = link(mine, access, reports)
        linked += got
        miss = sum(1 for r in got if r["status"] == 200 and not r["report_linked"])
        log(f"{s['key']}: {len(got)} requisicoes, {sum(1 for r in got if r['class'] == 'fria')} frias"
            + (f", {miss} sem platform.report (logs ainda chegando? rode de novo mais tarde)" if miss else ""))
    cloud.put_jsonl_gz(bucket, f"{prefix}/linked.jsonl.gz", linked)
    table = summarize(linked)
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "summary.csv", "w", newline="", encoding="utf8") as f:
        w = csv.DictWriter(f, fieldnames=list(table[0]))
        w.writeheader()
        w.writerows(table)
    md = [f"# Rajadas {run_id}", "", f"Rajadas de {meta['config']['size']} requisicoes simultaneas; dados em {prefix}/.", "",
          "| Configuracao | Carga | Rajada | Req. | Erros | Fria (init no caminho) | Novo sem init | Init mediana (ms) | "
          "Servidor mediana: fria / nao fria (ms) | Total mediana / p90 (ms) |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for t in table:
        md.append(f"| {t['setup']} | {t['load']} | {t['kind']} | {t['requests']} | {t['errors']} | {t['cold_in_path']} | "
                  f"{t['new_env_without_init']} | {_fmt(t['init_ms_median'])} | {_fmt(t['server_ms_median_cold'])} / "
                  f"{_fmt(t['server_ms_median_not_cold'])} | {_fmt(t['total_ms_median'])} / {_fmt(t['total_ms_p90'])} |")
    text = "\n".join(md) + "\n"
    (out_dir / "summary.md").write_text(text, encoding="utf8")
    return text
