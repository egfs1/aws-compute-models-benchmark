"""Analise do piloto de capacidade: CPU por requisicao numa tarefa e tarefas por cenario da bateria.

O perfil piloto-capacidade roda cada carga em duas taxas com 1 tarefa de 1 vCPU por modelo (Fargate e EC2),
abaixo da saturacao. Para cada teste, a CPU media do servico vem da metrica CPUUtilization do ECS (por minuto,
em % da CPU da tarefa, que e 1 vCPU nos dois modelos), so nos minutos inteiros dentro do trecho gravado pelo
wrk2. A CPU por requisicao e a CPU media dividida pela taxa obtida.

Por modelo e carga vale a maior CPU por requisicao entre as medidas (conservador: o Fargate mistura Intel e
AMD, e o modelo do processador de cada tarefa vem da linha de partida do app). As tarefas de cada cenario da
bateria sao ceil(taxa x CPU por requisicao / alvo de CPU), entre 1 e containers.max_tasks. O resultado sai
como o bloco `capacity:` do experiment.yaml, mais as tabelas da medicao.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import math
from pathlib import Path

from .config import CONTAINER_MODELS, tasks_per_instance
MINUTE_MS = 60_000


def _utc(ms: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc)


def full_minutes(start_ms: int, end_ms: int) -> tuple[int, int] | None:
    """Primeiro e ultimo limite de minuto com ao menos um minuto inteiro entre eles, dentro do trecho."""
    first = math.ceil(start_ms / MINUTE_MS) * MINUTE_MS
    last = math.floor(end_ms / MINUTE_MS) * MINUTE_MS
    return (first, last) if last - first >= MINUTE_MS else None


def service_cpu(cloud, cluster: str, service: str, start_ms: int, end_ms: int) -> list[float]:
    """CPUUtilization media do servico (em %), um valor por minuto inteiro do trecho."""
    span = full_minutes(start_ms, end_ms)
    if not span:
        return []
    res = cloud.client("cloudwatch").get_metric_statistics(
        Namespace="AWS/ECS", MetricName="CPUUtilization",
        Dimensions=[{"Name": "ClusterName", "Value": cluster}, {"Name": "ServiceName", "Value": service}],
        StartTime=_utc(span[0]), EndTime=_utc(span[1]), Period=60, Statistics=["Average"],
    )
    return [d["Average"] for d in sorted(res["Datapoints"], key=lambda d: d["Timestamp"])]


def task_cpu_model(cloud, log_group: str, task: dict) -> str | None:
    """Modelo do processador da tarefa, pela linha de partida do app (o JSON traz o taskId e o cpu)."""
    try:
        started = dt.datetime.fromisoformat(task["started_at"])
    except (KeyError, TypeError, ValueError):
        return None
    start_ms = int(started.timestamp() * 1000) - MINUTE_MS
    for e in cloud.filter_logs(log_group, start_ms, start_ms + 10 * MINUTE_MS, f'"{task["task_id"]}"'):
        try:
            line = json.loads(e["message"])
        except (KeyError, json.JSONDecodeError):
            continue
        if line.get("cpu"):
            return line["cpu"]
    return None


def tasks_needed(rate: float, cpu_ms_per_req: float, target_cpu: float) -> float:
    """Tarefas de 1 vCPU para a taxa ficar no alvo de CPU, sem arredondar."""
    return rate * cpu_ms_per_req / 1000 / target_cpu


def measure(cloud, metas: list[dict], log=print) -> list[dict]:
    """Uma linha por teste valido de conteiner: CPU do servico, taxa obtida e CPU por requisicao."""
    rows = []
    cpu_models: dict[str, str | None] = {}
    groups: dict[str, str] = {}
    for m in metas:
        model = m["target"]["model"]
        if model not in CONTAINER_MODELS or not m.get("valid"):
            continue
        ce = m["endpoint"]["container"]
        if isinstance(ce, str):  # metadados antigos guardavam o repr
            ce = None
        if ce is None:
            out = cloud.outputs(model)
            ce = {"cluster": out["ClusterName"], "service": out["ServiceName"]}
        if model not in groups:
            groups[model] = cloud.output(model, "LogGroup")
        rec = m["measure"].get("recorded_start", m["measure"]["start"])["epoch_ms"]
        cpu = service_cpu(cloud, ce["cluster"], ce["service"], rec, m["measure"]["end"]["epoch_ms"])
        tasks = (m.get("capacity") or {}).get("tasks_detail") or []
        models = []
        for t in tasks:
            if t["task_id"] not in cpu_models:
                cpu_models[t["task_id"]] = task_cpu_model(cloud, groups[model], t)
            models.append(cpu_models[t["task_id"]])
        n_tasks = (m.get("capacity") or {}).get("tasks") or 1
        achieved = m["wrk2"]["requests_per_s"]
        util = sum(cpu) / len(cpu) if cpu else None
        row = {
            "run_id": m["run_id"], "test_id": m["test_id"], "model": model, "load": m["load"], "rate": m["rate"],
            "tasks": n_tasks, "achieved_rps": achieved, "cpu_pct": util, "cpu_minutes": len(cpu),
            "cpu_ms_per_req": util / 100 * n_tasks * 1000 / achieved if util is not None and achieved else None,
            "p50_ms": m["wrk2"]["percentiles_ms"]["p50"], "p99_ms": m["wrk2"]["percentiles_ms"]["p99"],
            "cpu_model": "; ".join(sorted({x for x in models if x})) or None,
        }
        rows.append(row)
        log(f"{row['test_id']}: CPU {util if util is None else round(util, 1)}% em {len(cpu)} min, "
            f"{row['cpu_ms_per_req'] if row['cpu_ms_per_req'] is None else round(row['cpu_ms_per_req'], 2)} ms "
            f"por requisicao ({row['cpu_model']})")
    return rows


def capacity_map(rows: list[dict], rates: dict[str, list[int]], target_cpu: float, max_tasks: int,
                 per_instance: dict[str, int] | None = None) -> tuple[dict, list[dict], list[str]]:
    """Bloco capacity (modelo -> carga -> taxa -> tarefas), a tabela dos cenarios e os avisos. No ec2-intel as
    tarefas vao aos pares (uma por thread da instancia), entao o numero sobe ate o multiplo seguinte."""
    per_instance = per_instance or {}
    per: dict[tuple[str, str], float] = {}
    for r in rows:
        if r["cpu_ms_per_req"] is None:
            continue
        k = (r["model"], r["load"])
        per[k] = max(per.get(k, 0.0), r["cpu_ms_per_req"])
    cap: dict = {}
    table, warnings = [], []
    measured = {m for m, _ in per}
    for model in [m for m in CONTAINER_MODELS if m in measured]:
        for load, load_rates in rates.items():
            cpu = per.get((model, load))
            if cpu is None:
                warnings.append(f"{model} {load}: sem medida valida; a bateria usaria 1 tarefa")
                continue
            unit = per_instance.get(model, 1)
            for rate in load_rates:
                need = tasks_needed(rate, cpu, target_cpu)
                n = min(max(unit, math.ceil(need / unit) * unit), max_tasks)
                util = rate * cpu / 1000 / n
                cap.setdefault(model, {}).setdefault(load, {})[rate] = n
                table.append({"model": model, "load": load, "rate": rate, "cpu_ms_per_req": cpu,
                              "tasks_exact": need, "tasks": n, "expected_cpu": util})
                if math.ceil(need) > max_tasks:
                    warnings.append(f"{model} {load} {rate} req/s pede {math.ceil(need)} tarefas, acima do teto de "
                                    f"{max_tasks}: a CPU esperada fica em {util:.0%}")
    return cap, table, warnings


def capacity_yaml(cap: dict) -> str:
    lines = ["capacity:"]
    for model, loads in cap.items():
        lines.append(f"  {model}:")
        for load, rates in loads.items():
            inner = ", ".join(f"{rate}: {n}" for rate, n in sorted(rates.items()))
            lines.append(f"    {load}: {{{inner}}}")
    return "\n".join(lines) + "\n"


def write(out_dir: Path, rows: list[dict], table: list[dict], cap: dict, warnings: list[str], target_cpu: float
          ) -> str:
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, data in (("measurements.csv", rows), ("scenarios.csv", table)):
        if data:
            with open(out_dir / name, "w", newline="", encoding="utf8") as f:
                w = csv.DictWriter(f, fieldnames=list(data[0]))
                w.writeheader()
                w.writerows(data)
    block = capacity_yaml(cap)
    (out_dir / "capacity.yaml").write_text(block, encoding="utf8")
    md = [f"# Piloto de capacidade", "", f"Alvo de CPU por tarefa: {target_cpu:.0%}.", "",
          "| Modelo | Carga | CPU por requisicao (ms) |", "|---|---|---|"]
    seen = set()
    for t in table:
        if (t["model"], t["load"]) not in seen:
            seen.add((t["model"], t["load"]))
            md.append(f"| {t['model']} | {t['load']} | {t['cpu_ms_per_req']:.2f} |")
    md += ["", "```yaml", block.rstrip(), "```"]
    if warnings:
        md += ["", "Avisos:"] + [f"- {w}" for w in warnings]
    text = "\n".join(md) + "\n"
    (out_dir / "summary.md").write_text(text, encoding="utf8")
    return text


def analyze(cloud, run_ids: list[str], raw: dict, out_dir: Path, log=print) -> str:
    bucket = cloud.results_bucket
    metas = []
    for run_id in run_ids:
        keys = cloud.list_keys(bucket, f"results/{run_id}/")
        metas += [cloud.get_json(bucket, k) for k in sorted(keys) if k.endswith("/metadata.json")]
    rows = measure(cloud, metas, log)
    bench = raw["bench"]
    rates = {load: list(bench["rates"]) for load in bench["loads"]}
    containers = raw["containers"]
    per_instance = {m: tasks_per_instance(raw, m) for m in CONTAINER_MODELS}
    cap, table, warnings = capacity_map(rows, rates, float(containers["target_cpu"]), int(containers["max_tasks"]),
                                        per_instance)
    return write(out_dir, rows, table, cap, warnings, float(containers["target_cpu"]))
