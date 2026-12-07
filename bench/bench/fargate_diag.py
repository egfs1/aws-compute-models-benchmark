"""Diagnostico das pausas do Fargate na virada do minuto (bench fargate-diag).

Roda do computador local, com a stack fargate-diag implantada e o gerador ligado. Cada etapa liga uma variante
(tamanho de tarefa, com ou sem monitor), aquece, mede com o wrk2 do gerador (pelo SSM) e desliga. O numero de
conexoes segue a regra da bateria. Tudo e gravado em results/fargate-diag/<execucao>/ no bucket de resultados.

A analise liga as requisicoes do log do ALB as tarefas, pelo IP, e as pausas aos contadores que o monitor imprime.
"""

from __future__ import annotations

import csv
import datetime as dt
import gzip
import json
import statistics as st
import time
from dataclasses import dataclass
from pathlib import Path

from .capacity import ContainerCapacity, ContainerEndpoint
from .config import Wrk2Settings
from .wrk2 import command, connections, parse

STACK = "fargate-diag"
PREFIX = "results/fargate-diag"
# Os mesmos limites da analise da bateria: muito acima do tempo normal de cada carga.
SLOW_MS = {"cpu-media": 100.0, "cpu-pesada": 200.0}


@dataclass(frozen=True)
class Step:
    n: int
    load: str
    path: str
    rate: int
    variant: str

    @property
    def name(self) -> str:
        return f"{self.n:02d}-{self.variant}-{self.load}-{self.rate}rps"


def plan(raw: dict) -> list[Step]:
    cfg, loads = raw["fargate_diag"], raw["bench"]["loads"]
    steps: list[Step] = []
    for s in cfg["steps"]:
        for v in s["variants"]:
            if v not in cfg["variants"]:
                raise ValueError(f"variante desconhecida no fargate_diag: {v}")
            steps.append(Step(len(steps), s["load"], loads[s["load"]], int(s["rate"]), v))
    return steps


def total_minutes(raw: dict) -> float:
    cfg = raw["fargate_diag"]
    # 3 min por etapa: subida das tarefas, aquecimento e desligamento.
    return len(plan(raw)) * (cfg["measure_min"] + 3)


def in_boundary(epoch_ms: float) -> bool:
    """Chegou perto da virada do minuto: do segundo 59 ao 4."""
    sec = (epoch_ms / 1000) % 60
    return sec >= 59 or sec < 5


class DiagRun:
    def __init__(self, cloud, raw: dict, log=print):
        self.cloud, self.raw, self.cfg, self.log = cloud, raw, raw["fargate_diag"], log
        w = raw["bench"]["wrk2"]
        self.wrk2 = Wrk2Settings(
            threads=int(w["threads"]), connections_factor=float(w["connections_factor"]),
            min_connections=int(w["min_connections"]), max_connections=int(w["max_connections"]),
            warmup_latency_ms=float(w["warmup_latency_ms"]), calibration_s=int(w["calibration_s"]),
            timeout_s=int(w["timeout_s"]))
        self.capacity = ContainerCapacity(cloud, log=log)
        self.run_id = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d-%H%M%S")

    def endpoint(self, variant: str) -> ContainerEndpoint:
        out = self.cloud.outputs(STACK)
        # O CDK tira o que nao e letra ou numero do nome da saida; as variantes usam so letras e numeros.
        return ContainerEndpoint(STACK, out["Url"].rstrip("/"), out["ClusterName"], out[f"ServiceName{variant}"],
                                 out["TargetGroupArn"])

    def wrk(self, url: str, rate: int, duration_s: int, conns: int, label: str) -> tuple[str, float, float]:
        """Roda o wrk2 no gerador e devolve a saida inteira e os horarios (epoch, em s, do relogio do gerador)."""
        cmd = " ".join(f"'{a}'" for a in command(url, rate, duration_s, conns, self.wrk2.threads,
                                                  timeout_s=self.wrk2.timeout_s))
        instance = self.cloud.output("loadgen", "InstanceId")
        bucket, prefix = self.cloud.results_bucket, f"ssm/fargate-diag/{self.run_id}/{label}"
        ssm = self.cloud.ssm
        cid = ssm.send_command(
            InstanceIds=[instance], DocumentName="AWS-RunShellScript", Comment=label[:100], TimeoutSeconds=600,
            Parameters={"commands": ["ulimit -n 65535", "date +T0=%s.%N", cmd, "date +T1=%s.%N"],
                        "executionTimeout": [str(duration_s + 300)]},
            OutputS3BucketName=bucket, OutputS3KeyPrefix=prefix)["Command"]["CommandId"]
        status = "Pending"
        while status in ("Pending", "InProgress", "Delayed"):
            time.sleep(5)
            try:
                status = ssm.get_command_invocation(CommandId=cid, InstanceId=instance)["Status"]
            except ssm.exceptions.InvocationDoesNotExist:
                continue
        if status != "Success":
            raise RuntimeError(f"wrk2 no gerador terminou com {status} ({label})")
        # A saida completa esta no S3 (a resposta da API do SSM corta em 24 mil caracteres).
        for _ in range(12):
            # Com a barra: sem ela, o nome da medicao tambem casa com o do aquecimento (<nome>-aquecimento).
            keys = [k for k in self.cloud.list_keys(bucket, prefix + "/") if k.endswith("stdout")]
            if keys:
                break
            time.sleep(5)
        text = self.cloud.get_text(bucket, keys[0])
        times = {l[:2]: float(l[3:]) for l in text.splitlines() if l.startswith(("T0=", "T1="))}
        return text, times["T0"], times["T1"]

    def step(self, s: Step) -> dict:
        ep, n, name = self.endpoint(s.variant), int(self.cfg["tasks"]), s.name
        self.log(f"{name}: subindo {n} tarefas")
        info = self.capacity.set_tasks(ep, n)
        try:
            # O MODEL das tarefas e fargate; o endereco e o ALB da stack de diagnostico.
            url = ep.url + s.path
            warm_c = connections(s.rate, self.wrk2.warmup_latency_ms, self.wrk2)
            warm, _, _ = self.wrk(url, s.rate, int(self.cfg["warmup_s"]), warm_c, f"{name}-aquecimento")
            conns = connections(s.rate, parse(warm).percentiles_ms["p99"], self.wrk2)
            duration = int(self.cfg["measure_min"] * 60) + self.wrk2.calibration_s
            self.log(f"{name}: medindo {duration} s com {conns} conexoes")
            text, t0, t1 = self.wrk(url, s.rate, duration, conns, name)
            result = parse(text)
        finally:
            self.capacity.release(ep)
        meta = {"step": s.name, "n": s.n, "variant": s.variant, "load": s.load, "rate": s.rate, "tasks": n,
                "variant_config": self.cfg["variants"][s.variant], "connections": conns, "start_s": t0, "end_s": t1,
                "calibration_s": self.wrk2.calibration_s,
                "capacity": info, "wrk2": result.to_dict()}
        key = f"{PREFIX}/{self.run_id}"
        self.cloud.put_json(self.cloud.results_bucket, f"{key}/{name}.json", meta)
        self.cloud.put_text(self.cloud.results_bucket, f"{key}/{name}.wrk2.txt", text)
        p = result.percentiles_ms
        self.log(f"{name}: p50 {p['p50']:.1f} p99 {p['p99']:.1f} max {p['max']:.0f} ms, {result.errors} erros")
        return meta

    def run(self, steps: list[Step]) -> str:
        for s in steps:
            self.step(s)
        self.log(f"execucao {self.run_id} terminada")
        return self.run_id


# Analise

def parse_monitor(lines) -> tuple[dict, dict]:
    """Linhas do monitor, por tarefa: (dados da partida por stream, registros por stream)."""
    start, rows = {}, {}
    for stream, text in lines:
        if '"diag"' not in text:
            continue
        try:
            d = json.loads(text)
        except json.JSONDecodeError:
            continue
        if d.get("diag") == "start":
            start[stream] = d
        else:
            rows.setdefault(stream, []).append(d)
    return start, rows


def boundary_stats(records: list[tuple[float, float, str]], t0_ms: float, t1_ms: float, slow_ms: float) -> dict:
    """records: (chegada em ms, tempo do alvo em ms, alvo). Viradas de minuto com pausa, por tarefa."""
    recs = [r for r in records if t0_ms <= r[0] <= t1_ms]
    targets = sorted({r[2] for r in recs})
    slow = [r for r in recs if r[1] > slow_ms]
    first = int(t0_ms // 60000) + 1
    bounds = [m for m in range(first, int(t1_ms // 60000) + 1)
              if m * 60000 - 1000 >= t0_ms and m * 60000 + 5000 <= t1_ms]
    hits = {(m, r[2]) for r in slow for m in bounds if -1000 <= r[0] - m * 60000 < 5000}
    outside = sorted(r[1] for r in recs if not in_boundary(r[0]))
    return {
        "requests": len(recs), "targets": len(targets), "slow": len(slow),
        "slow_pct": 100 * len(slow) / len(recs) if recs else None,
        "slow_in_boundary_pct": 100 * sum(in_boundary(r[0]) for r in slow) / len(slow) if slow else None,
        "boundaries": len(bounds) * len(targets), "boundaries_with_pause": len(hits),
        "pause_pct": 100 * len(hits) / (len(bounds) * len(targets)) if bounds and targets else None,
        "max_ms": max((r[1] for r in recs), default=None),
        "p99_outside_ms": outside[int(0.99 * len(outside))] if outside else None,
    }


# Colunas das tarefas com monitor; nas outras, o processador nao e conhecido.
TASK_COLUMNS = {"cpu_model": "", "vcpus_seen": "", "steal_boundary_ms": "", "steal_boundary_max_ms": "",
                "steal_outside_ms": "", "steal_outside_max_ms": ""}


def steal_stats(secs: list[dict]) -> dict:
    """Steal por segundo, em ms (1 jiffy = 10 ms), na virada do minuto e fora dela."""
    out = {}
    for kind, sel in (("boundary", [r["steal"] * 10 for r in secs if in_boundary(r["t"])]),
                      ("outside", [r["steal"] * 10 for r in secs if not in_boundary(r["t"])])):
        out[f"steal_{kind}_ms"] = round(st.mean(sel), 1) if sel else ""
        out[f"steal_{kind}_max_ms"] = max(sel) if sel else ""
    return out


def counter_stats(rows: list[dict], vcpus: int) -> dict:
    """Contadores por segundo: segundos com pausa (atraso > 250 ms) contra os segundos normais."""
    # Se o processo inteiro para, a thread principal bate antes de o monitor conferir: vale o maior dos dois atrasos.
    def late(r):
        return max(r["main_lag"], r["drift"])
    paused = [r for r in rows if r["diag"] == "s" and late(r) > 250]
    normal = [r for r in rows if r["diag"] == "s" and late(r) <= 100]
    out: dict = {"seconds": len(rows), "paused_seconds": len(paused),
                 "paused_in_boundary": sum(in_boundary(r["t"]) for r in paused)}
    for kind, sel in (("paused", paused), ("normal", normal)):
        if not sel:
            continue
        def mean(f):
            return round(st.mean(f(r) for r in sel), 2)
        out[kind] = {
            # Um segundo tem 100 jiffies por vCPU.
            "steal_j": mean(lambda r: r["steal"]),
            "others_j": mean(lambda r: r["user"] + r["sys"] + r["irq"] - r["self"]),
            "self_j": mean(lambda r: r["self"]),
            "idle_j": mean(lambda r: r["idle"]), "iowait_j": mean(lambda r: r["iowait"]),
            "throttled_ms": mean(lambda r: r["throttled_us"] / 1000),
            "main_delay_ms": mean(lambda r: r["main_delay_us"] / 1000),
            "mon_delay_ms": mean(lambda r: r["mon_delay_us"] / 1000),
            "psi_cpu_ms": mean(lambda r: r["psi_cpu_us"] / 1000),
            "psi_mem_ms": mean(lambda r: r["psi_mem_us"] / 1000),
            "psi_io_ms": mean(lambda r: r["psi_io_us"] / 1000),
            "drift_ms": mean(lambda r: r["drift"]), "main_lag_ms": mean(lambda r: r["main_lag"]),
        }
    out["vcpus_seen"] = vcpus
    return out


def collect(cloud, run_id: str) -> None:
    """Salva no bucket os logs do monitor (o grupo de log some com a stack). O log do ALB ja esta no bucket."""
    bucket, base = cloud.results_bucket, f"{PREFIX}/{run_id}"
    group = cloud.output(STACK, "LogGroup")
    for key in cloud.list_keys(bucket, base + "/"):
        if not key.endswith("rps.json"):
            continue
        m = cloud.get_json(bucket, key)
        if not m["variant_config"].get("monitor"):
            continue
        # A linha de partida do monitor sai quando a tarefa sobe, antes da medicao.
        ev = cloud.filter_logs(group, int((m["start_s"] - 600) * 1000), int((m["end_s"] + 60) * 1000))
        cloud.put_jsonl_gz(bucket, key.replace(".json", ".monitor.jsonl.gz"),
                           [{"stream": e["logStreamName"], "t": e["timestamp"], "m": e["message"]} for e in ev])


def analyze(cloud, run_id: str, out_dir: Path) -> Path:
    from .decomposition import parse_alb_line

    bucket, base = cloud.results_bucket, f"{PREFIX}/{run_id}"
    metas = [cloud.get_json(bucket, k) for k in sorted(cloud.list_keys(bucket, base + "/")) if k.endswith("rps.json")]
    lo, hi = min(m["start_s"] for m in metas) * 1000, max(m["end_s"] for m in metas) * 1000
    alb: list[tuple[float, float, str]] = []
    for key in cloud.list_keys(bucket, f"alb-logs/{STACK}/"):
        if not key.endswith(".gz"):
            continue
        for line in gzip.decompress(cloud.s3.get_object(Bucket=bucket, Key=key)["Body"].read()).decode().splitlines():
            p = parse_alb_line(line)
            if p and lo <= p[0] <= hi:
                alb.append((p[0], p[2], line.split(" ", 5)[4]))

    rows, counters, tasks = [], [], []
    for m in metas:
        # O wrk2 descarta a calibracao do comeco; o log do ALB e o monitor usam o mesmo trecho.
        t0, t1 = (m["start_s"] + m.get("calibration_s", 10)) * 1000, m["end_s"] * 1000
        p = m["wrk2"]["percentiles_ms"]
        rows.append({"step": m["step"], "variant": m["variant"], "load": m["load"], "rate": m["rate"],
                     "client_p50": p["p50"], "client_p99": p["p99"], "client_max": p["max"],
                     **boundary_stats(alb, t0, t1, SLOW_MS[m["load"]])})
        by_ip: dict[str, dict] = {}
        if m["variant_config"].get("monitor"):
            logs = cloud.get_jsonl_gz(bucket, f"{base}/{m['step']}.monitor.jsonl.gz")
            start, mon = parse_monitor((e["stream"], e["m"]) for e in logs)
            for stream, recs in mon.items():
                recs = [r for r in recs if t0 <= r["t"] <= t1]
                if recs:
                    s = start.get(stream, {})
                    secs = [r for r in recs if r["diag"] == "s"]
                    for ip in s.get("ips", []):
                        by_ip[ip] = {"cpu_model": s.get("cpu_model"), "vcpus_seen": s.get("vcpus_seen"),
                                     **steal_stats(secs)}
                    c = counter_stats(recs, s.get("vcpus_seen", 0))
                    counters.append({"step": m["step"], "variant": m["variant"], "task": s.get("task") or stream, "start": s, **c})
        for target in sorted({r[2] for r in alb if t0 <= r[0] <= t1}):
            own = [r for r in alb if r[2] == target]
            b = boundary_stats(own, t0, t1, SLOW_MS[m["load"]])
            tasks.append({"step": m["step"], "variant": m["variant"], "load": m["load"], "target": target,
                          "requests": b["requests"], "slow": b["slow"], "boundaries": b["boundaries"],
                          "boundaries_with_pause": b["boundaries_with_pause"], "max_ms": b["max_ms"],
                          **TASK_COLUMNS, **by_ip.get(target.rsplit(":", 1)[0], {})})
    out = out_dir / "fargate-diag" / run_id
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "steps.csv", "w", encoding="utf8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    with open(out / "tasks.csv", "w", encoding="utf8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(tasks[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(tasks)
    (out / "counters.json").write_text(json.dumps(counters, ensure_ascii=False, indent=2), encoding="utf8")
    return out
