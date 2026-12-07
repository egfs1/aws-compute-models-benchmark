"""Conferencia do custo com a CUR 2.0 (bench cur): o que a AWS cobrou nas horas da bateria contra o uso registrado.

A CUR e horaria e os testes duram minutos, entao a comparacao e por janela (as horas UTC de cada janela da bateria,
do inicio ao fim do summary.json), e nao por teste. Fora das janelas o gerador fica parado, os conteineres ficam com
zero tarefas e o PC e removido, entao a cobranca dos recursos da bateria nessas horas vem dos testes.

Tres conferencias:
- Precos: a tarifa publica sob demanda de cada item da CUR contra o snapshot congelado que o modelo usa.
- Uso: o que a CUR cobrou de cada item do modelo contra o uso registrado pelo executor.
  Lambda e PC: requisicoes e GB-s dos platform.report (trecho medido e aquecimento) mais as checagens de cada teste.
  PC configurado: N x memoria x tempo do bloco, arredondado para 5 minutos como na cobranca.
  Fargate: tarefas de cada teste x tempo ate o teste seguinte (1 vCPU e a memoria da tarefa).
  EC2: instancias do bloco x tempo do bloco; EBS do mesmo jeito, em GB-mes de 720 horas.
  ALB: uma hora por hora da janela; LCU: a soma das ConsumedLCUs dos trechos medidos (o aquecimento fica de fora).
- O que ficou fora do modelo: tudo o que a CUR cobrou desses recursos e o modelo nao inclui (logs do CloudWatch,
  transferencia de dados, monitoramento detalhado), com a fracao do total.

Os IPv4 publicos das tarefas, das instancias e do ALB aparecem na CUR sem tag, pela interface de rede; ficam numa
linha propria, comparados com o esperado (2 por ALB, como no modelo, mais um por tarefa e por instancia). E so
aproximado: o numero de enderecos do ALB acompanha os nos dele (de 2 a 4 por hora, vistos fora das janelas).

Le o Parquet da exportacao com pyarrow, que nao instala no Python do MSYS2: o make cur roda pelo uv.
Saidas em results/analysis/cur/: prices.csv, windows.csv, items.csv, hours.csv, parameters.json e summary.md.
Nada e gravado na AWS.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import math
import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .cost_model import EBS_GB, HOURS_PER_MONTH, MODELS, Setup
from .memory_pilot import br
from .pricing import price

HOUR_MS = 3_600_000
PC_BILLING_MS = 5 * 60_000
LAMBDA_MODELS = ("lambda", "lambda-pc")
CONTAINER_MODELS = ("fargate", "ec2")
ALB_IPV4 = 2
IPV4 = "ipv4"
# (produto, trecho do usage_type, item do snapshot). A ordem importa: o PC antes do GB-s comum.
COMPONENTS = (
    ("AWSLambda", "Lambda-Provisioned-Concurrency", "lambda.pc_gb_second"),
    ("AWSLambda", "Lambda-Provisioned-GB-Second", "lambda.pc_duration_gb_second"),
    ("AWSLambda", "Lambda-GB-Second", "lambda.gb_second"),
    ("AWSLambda", "Request", "lambda.request"),
    ("AmazonApiGateway", "ApiGatewayHttpRequest", "apigw.http_request"),
    ("AmazonECS", "Fargate-vCPU-Hours", "fargate.vcpu_hour"),
    ("AmazonECS", "Fargate-GB-Hours", "fargate.gb_hour"),
    ("AWSELB", "LoadBalancerUsage", "alb.hour"),
    ("AWSELB", "LCUUsage", "alb.lcu_hour"),
    ("AmazonVPC", "PublicIPv4:InUseAddress", "vpc.public_ipv4_hour"),
    ("AmazonEC2", "BoxUsage:", "ec2.{}_hour"),
    ("AmazonEC2", "EBS:VolumeUsage.gp3", "ebs.gp3_gb_month"),
)
# Itens que o executor registra; os demais itens do modelo so tem o lado da CUR.
RECORDED = {
    "lambda": ("lambda.request", "apigw.http_request", "lambda.gb_second"),
    "lambda-pc": ("lambda.request", "apigw.http_request", "lambda.pc_duration_gb_second", "lambda.pc_gb_second"),
    "fargate": ("fargate.vcpu_hour", "fargate.gb_hour", "alb.hour", "alb.lcu_hour"),
    "ec2": ("ec2.{}_hour", "ebs.gp3_gb_month", "alb.hour", "alb.lcu_hour"),
    IPV4: ("vpc.public_ipv4_hour",),
}


def component(product: str, usage_type: str, instance_type: str) -> str | None:
    """Item do snapshot que cobre a linha, ou None se o modelo nao inclui essa cobranca."""
    for prod, part, key in COMPONENTS:
        if product == prod and part in usage_type:
            if key.startswith("ec2."):
                return key.format(usage_type.split("BoxUsage:", 1)[1]) if usage_type.endswith(instance_type) else None
            return key
    return None


def hour_of(ms: int) -> int:
    return ms // HOUR_MS * HOUR_MS


def _epoch_ms(value) -> int:
    if isinstance(value, (int, float)):
        return int(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return int(value.timestamp() * 1000)


def normalize(raw: dict) -> dict | None:
    """Linha da CUR no formato da analise; so as de uso (credito e imposto ficam de fora)."""
    if raw.get("line_item_line_item_type") != "Usage":
        return None
    tags = raw.get("resource_tags") or {}
    if isinstance(tags, list):  # o pyarrow devolve o map como lista de pares
        tags = dict(tags)
    rate = raw.get("pricing_public_on_demand_rate")
    return {"hour": hour_of(_epoch_ms(raw["line_item_usage_start_date"])), "product": raw["line_item_product_code"],
            "usage_type": raw["line_item_usage_type"], "resource": raw.get("line_item_resource_id") or "",
            "amount": float(raw.get("line_item_usage_amount") or 0.0),
            "rate": float(rate) if rate not in (None, "") else None,
            "cost": float(raw.get("pricing_public_on_demand_cost") or 0.0), "unit": raw.get("pricing_unit"),
            "tag": tags.get("user_model")}


def read_cur(cloud, bucket: str, prefix: str) -> list[dict]:
    import pyarrow.parquet as pq  # so aqui: o Python do MSYS2 nao tem pyarrow, e os testes nao precisam

    rows = []
    for key in sorted(k for k in cloud.list_keys(bucket, prefix) if k.endswith(".parquet")):
        body = cloud.s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        for raw in pq.read_table(io.BytesIO(body)).to_pylist():
            row = normalize(raw)
            if row:
                rows.append(row)
    return rows


# Janelas e recursos da bateria
def window_hours(summary: dict) -> list[int]:
    first, last = hour_of(summary["started"]["epoch_ms"]), hour_of(summary["finished"]["epoch_ms"])
    return list(range(first, last + HOUR_MS, HOUR_MS))


def _host(url: str) -> str:
    return url.split("://", 1)[1].split("/", 1)[0]


class Resources:
    """Os recursos de cada modelo na bateria, pelos metadados: funcoes, APIs, grupos de log, cluster e ALB."""

    def __init__(self, summaries: list[dict], metas: list[dict], collects: list[dict]):
        self.functions: dict[str, str] = {}
        self.apis: dict[str, str] = {}
        self.log_groups: dict[str, str] = {}
        self.clusters: dict[str, str] = {}
        self.albs: dict[str, str] = {}
        for s in summaries:
            for key, f in (s.get("functions") or {}).items():
                model = "lambda-pc" if key.startswith("lambda-pc") else "lambda"
                self.functions[f["function_name"]] = model
                self.log_groups[f["log_group"]] = model
        for m in metas:
            model, ep = m["target"]["model"], m.get("endpoint") or {}
            if model in LAMBDA_MODELS:
                self.apis[_host(m["url"]).split(".", 1)[0]] = model
            elif ep.get("container"):
                c = ep["container"]
                self.clusters[c["cluster"]] = model
                # O DNS do ALB e <nome>-<numero>.<regiao>.elb.amazonaws.com; a CUR traz o nome.
                self.albs[_host(c["url"]).split(".", 1)[0].rsplit("-", 1)[0]] = model
        for c in collects:
            if c and c.get("access_log_group") and c.get("log_group") in self.log_groups:
                self.log_groups[c["access_log_group"]] = self.log_groups[c["log_group"]]

    def model_of(self, row: dict) -> str | None:
        rid = row["resource"]
        if ":function:" in rid:
            return self.functions.get(rid.rsplit(":function:", 1)[1].split(":", 1)[0])
        if "/apis/" in rid:
            return self.apis.get(rid.split("/apis/", 1)[1].split("/", 1)[0])
        if ":log-group:" in rid:
            return self.log_groups.get(rid.split(":log-group:", 1)[1].split(":", 1)[0])
        if ":task/" in rid:
            return self.clusters.get(rid.split(":task/", 1)[1].split("/", 1)[0])
        if "loadbalancer/app/" in rid:
            return self.albs.get(rid.split("loadbalancer/app/", 1)[1].split("/", 1)[0])
        if row["product"] == "AmazonVPC" and "PublicIPv4:InUseAddress" in row["usage_type"] and not row["tag"]:
            return IPV4
        # Instancias, discos e monitoramento do EC2: a bateria era a unica dona da tag nas horas das janelas.
        if row["tag"] in CONTAINER_MODELS:
            return row["tag"]
        return None


# Uso registrado pelo executor
def blocks(metas: list[dict], model: str) -> list[list[dict]]:
    """Testes seguidos do mesmo modelo, na ordem da janela: o executor prepara a capacidade no inicio do bloco e a
    libera no fim."""
    out: list[list[dict]] = []
    previous = None
    for m in sorted(metas, key=lambda m: (m["position"], m.get("attempt", 0))):
        current = m["target"]["model"]
        if current == model:
            if previous != model:
                out.append([])
            out[-1].append(m)
        previous = current
    return out


def _span(block: list[dict]) -> tuple[int, int]:
    return block[0]["capacity"]["prepared_at"]["epoch_ms"], block[-1]["measure"]["end"]["epoch_ms"]


def _spread(usage: dict, key: str, start: int, end: int, per_ms: float) -> None:
    """Reparte um uso continuo pelas horas: per_ms unidades por milissegundo entre start e end."""
    t = start
    while t < end:
        nxt = min(end, hour_of(t) + HOUR_MS)
        usage[(hour_of(t), key)] += (nxt - t) * per_ms
        t = nxt


def container_usage(metas: list[dict], model: str, setup: Setup, instances: int | None) -> dict:
    usage: dict = defaultdict(float)
    box = f"ec2.{setup.instance_type}_hour"
    for block in blocks(metas, model):
        start, end = _span(block)
        if model == "fargate":
            for i, m in enumerate(block):
                t0 = m["capacity"]["prepared_at"]["epoch_ms"]
                t1 = block[i + 1]["capacity"]["prepared_at"]["epoch_ms"] if i + 1 < len(block) else end
                tasks = m["capacity"].get("tasks") or 0
                _spread(usage, "fargate.vcpu_hour", t0, t1, tasks / HOUR_MS)
                _spread(usage, "fargate.gb_hour", t0, t1, tasks * setup.fargate_gb / HOUR_MS)
                _spread(usage, IPV4, t0, t1, tasks / HOUR_MS)
        else:
            n = instances or 0
            _spread(usage, box, start, end, n / HOUR_MS)
            _spread(usage, "ebs.gp3_gb_month", start, end, n * EBS_GB / HOURS_PER_MONTH / HOUR_MS)
            _spread(usage, IPV4, start, end, n / HOUR_MS)
    return usage


def pc_usage(metas: list[dict], setup: Setup) -> dict:
    usage: dict = defaultdict(float)
    for block in blocks(metas, "lambda-pc"):
        start, end = _span(block)
        n = block[0]["capacity"].get("provisioned_concurrency") or 0
        billed_end = start + math.ceil((end - start) / PC_BILLING_MS) * PC_BILLING_MS
        _spread(usage, "lambda.pc_gb_second", start, billed_end, n * setup.gb / 1000)
    return usage


def lambda_usage(meta: dict, reports: list[dict]) -> dict:
    """Requisicoes e GB-s de um teste: platform.report do trecho medido e do aquecimento, mais as checagens.
    A coleta do aquecimento avanca alguns segundos sobre o trecho medido, entao os reports repetidos saem pelo
    requestId."""
    usage: dict = defaultdict(float)
    duration = "lambda.pc_duration_gb_second" if meta["target"]["model"] == "lambda-pc" else "lambda.gb_second"
    for r in {r["requestId"]: r for r in reports}.values():
        h = hour_of(r["timestamp_ms"])
        usage[(h, "lambda.request")] += 1
        usage[(h, "apigw.http_request")] += 1
        usage[(h, duration)] += r["billedDurationMs"] / 1000 * r["memorySizeMB"] / 1024
    checks = len(meta.get("checks") or [])
    h = hour_of(meta["capacity"]["prepared_at"]["epoch_ms"])
    usage[(h, "lambda.request")] += checks
    usage[(h, "apigw.http_request")] += checks
    return usage


def lcu_usage(meta: dict, cw: dict | None) -> dict:
    usage: dict = defaultdict(float)
    for key, value in ((cw or {}).get("summary") or {}).items():
        if key.startswith("alb:ConsumedLCUs:Sum") and value:
            usage[(hour_of(meta["measure"]["end"]["epoch_ms"]), "alb.lcu_hour")] += value["sum"]
    return usage


# Comparacao
def observed(cur: list[dict], res: Resources, hours: set[int], instance_type: str) -> dict:
    """(modelo, hora, item) -> {'amount', 'cost', 'rates'}; item e a chave do snapshot ou 'fora:<produto> <uso>'."""
    out: dict = defaultdict(lambda: {"amount": 0.0, "cost": 0.0, "rates": set()})
    for row in cur:
        if row["hour"] not in hours:
            continue
        model = res.model_of(row)
        if model is None:
            continue
        key = component(row["product"], row["usage_type"], instance_type) or f"fora:{row['product']} {row['usage_type']}"
        cell = out[(model, row["hour"], key)]
        cell["amount"] += row["amount"]
        cell["cost"] += row["cost"]
        if row["rate"] is not None and row["amount"]:
            cell["rates"].add(row["rate"])
    return out


def price_check(obs: dict, snap: dict) -> list[dict]:
    rates: dict[str, set] = defaultdict(set)
    for (_, _, key), cell in obs.items():
        if not key.startswith("fora:"):
            rates[key] |= cell["rates"]
    out = []
    for key in sorted(rates):
        expected = price(snap, key)
        seen = sorted(rates[key])
        out.append({"item": key, "snapshot_usd": expected, "cur_rates": " ".join(f"{r:.10g}" for r in seen),
                    "equal": all(math.isclose(r, expected, rel_tol=1e-6) for r in seen)})
    return out


def compare(obs: dict, recorded: dict, windows: dict[str, list[int]], snap: dict, instance_type: str) -> list[dict]:
    """Uma linha por janela, modelo e item: CUR contra registrado, em uso e em custo a preco do snapshot."""
    out = []
    for run, hours in sorted(windows.items()):
        for model in (*MODELS, IPV4):
            keys = sorted({k for (m, h, k) in obs if m == model and h in hours}
                          | {k for (m, h, k) in recorded if m == model and h in hours})
            for key in keys:
                cur_amount = sum(obs[(model, h, key)]["amount"] for h in hours if (model, h, key) in obs)
                cur_cost = sum(obs[(model, h, key)]["cost"] for h in hours if (model, h, key) in obs)
                is_model = not key.startswith("fora:")
                rec = None
                if is_model and key in [k.format(instance_type) for k in RECORDED.get(model, ())]:
                    rec = sum(recorded.get((model, h, key), 0.0) for h in hours)
                out.append({"run_id": run, "model": model, "item": key, "in_model": is_model,
                            "cur_amount": cur_amount, "recorded_amount": rec,
                            "ratio": cur_amount / rec if rec else None, "cur_cost": cur_cost,
                            "recorded_cost": rec * price(snap, key) if rec is not None else None})
    return out


def hourly(obs: dict, recorded: dict, windows: dict[str, list[int]]) -> list[dict]:
    """Lambda e PC hora a hora: requisicoes e GB-s cobrados e registrados."""
    out = []
    for run, hours in sorted(windows.items()):
        for model, duration in (("lambda", "lambda.gb_second"), ("lambda-pc", "lambda.pc_duration_gb_second")):
            for h in hours:
                def cur(key):
                    return obs[(model, h, key)]["amount"] if (model, h, key) in obs else 0.0
                rec_req = recorded.get((model, h, "lambda.request"), 0.0)
                rec_gbs = recorded.get((model, h, duration), 0.0)
                if not (cur("lambda.request") or rec_req):
                    continue
                spill = cur("lambda.gb_second") if model == "lambda-pc" else 0.0
                out.append({"run_id": run, "model": model,
                            "hour": dt.datetime.fromtimestamp(h / 1000, dt.timezone.utc).strftime("%Y-%m-%dT%H:00Z"),
                            "cur_requests": cur("lambda.request"), "recorded_requests": rec_req,
                            "cur_gb_s": cur(duration) + spill, "recorded_gb_s": rec_gbs})
    return out


def totals(rows: list[dict]) -> list[dict]:
    """Soma das janelas por modelo e item."""
    acc: dict = {}
    for r in rows:
        key = (r["model"], r["item"])
        a = acc.setdefault(key, {"model": r["model"], "item": r["item"], "in_model": r["in_model"], "cur_amount": 0.0,
                                 "recorded_amount": None, "cur_cost": 0.0, "recorded_cost": None,
                                 "ratio_min": None, "ratio_max": None})
        a["cur_amount"] += r["cur_amount"]
        a["cur_cost"] += r["cur_cost"]
        if r["recorded_amount"] is not None:
            a["recorded_amount"] = (a["recorded_amount"] or 0.0) + r["recorded_amount"]
            a["recorded_cost"] = (a["recorded_cost"] or 0.0) + r["recorded_cost"]
        if r["ratio"] is not None:
            a["ratio_min"] = r["ratio"] if a["ratio_min"] is None else min(a["ratio_min"], r["ratio"])
            a["ratio_max"] = r["ratio"] if a["ratio_max"] is None else max(a["ratio_max"], r["ratio"])
    out = list(acc.values())
    for a in out:
        a["ratio"] = a["cur_amount"] / a["recorded_amount"] if a["recorded_amount"] else None
    order = {m: i for i, m in enumerate((*MODELS, IPV4))}
    return sorted(out, key=lambda a: (order[a["model"]], not a["in_model"], -a["cur_cost"]))


# Saidas
def _write_csv(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with open(path, "w", newline="", encoding="utf8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def _usd(x: float | None) -> str:
    return br(x, 2) if x is not None else "-"


def _pct(x: float | None) -> str:
    return f"{br(100 * x, 1)}%" if x is not None else "-"


def _ratio(x: float | None) -> str:
    return br(x, 3) if x is not None else "-"


def summary_lines(items: list[dict], prices: list[dict], hours: list[dict], n_windows: int, n_hours: int,
                  snapshot_name: str, warnings: list[str]) -> list[str]:
    lines = ["# Conferencia do custo com a CUR\n",
             f"{n_windows} janelas da bateria, {n_hours} horas UTC. Custo da CUR pela tarifa publica sob demanda "
             f"(sem creditos), contra o uso registrado a precos do snapshot {snapshot_name}.\n",
             "## Precos\n", "| Item | Snapshot (US$) | Tarifas na CUR | Iguais |", "|---|---|---|---|"]
    lines += [f"| {p['item']} | {p['snapshot_usd']:.10g} | {p['cur_rates']} | {'sim' if p['equal'] else 'NAO'} |"
              for p in prices]
    lines += ["\n## Por modelo (soma das janelas, US$)\n",
              "| Modelo | Cobrado | Itens do modelo | Reconstruido pelo registro | Fora do modelo | Fracao fora |",
              "|---|---|---|---|---|---|"]
    for model in MODELS:
        mine = [i for i in items if i["model"] == model]
        if not mine:
            continue
        charged = sum(i["cur_cost"] for i in mine)
        inside = sum(i["cur_cost"] for i in mine if i["in_model"])
        rebuilt = sum(i["recorded_cost"] or 0.0 for i in mine if i["in_model"])
        outside = charged - inside
        lines.append(f"| {model} | {_usd(charged)} | {_usd(inside)} | {_usd(rebuilt)} | {_usd(outside)} | "
                     f"{_pct(outside / charged if charged else None)} |")
    lines += ["\n## Uso por item (CUR / registrado)\n",
              "| Modelo | Item | CUR | Registrado | Razao | Menor e maior razao por janela | Cobrado (US$) |",
              "|---|---|---|---|---|---|---|"]
    for i in items:
        if not i["in_model"]:
            continue
        lines.append(f"| {i['model']} | {i['item']} | {br(i['cur_amount'], 2)} | "
                     f"{br(i['recorded_amount'], 2) if i['recorded_amount'] is not None else '-'} | {_ratio(i['ratio'])} | "
                     f"{_ratio(i['ratio_min'])} a {_ratio(i['ratio_max'])} | {_usd(i['cur_cost'])} |")
    by = {(i["model"], i["item"]): i for i in items}
    pc, spill = by.get(("lambda-pc", "lambda.pc_duration_gb_second")), by.get(("lambda-pc", "lambda.gb_second"))
    if pc and pc["recorded_amount"]:
        total = pc["cur_amount"] + (spill["cur_amount"] if spill else 0.0)
        lines.append(f"\nNo PC, os platform.report nao dizem que invocacao transbordou: a duracao a preco de PC mais a "
                     f"sob demanda soma {br(total, 2)} GB-s na CUR, contra {br(pc['recorded_amount'], 2)} registrados "
                     f"(razao {_ratio(total / pc['recorded_amount'])}).")
    lines.append("As LCUs registradas sao so as dos trechos medidos (ConsumedLCUs do CloudWatch); a CUR cobra tambem o "
                 "aquecimento e as checagens.")
    lines += ["\n## Fora do modelo (US$)\n", "| Modelo | Item | Uso | Cobrado |", "|---|---|---|---|"]
    lines += [f"| {i['model']} | {i['item'][5:]} | {br(i['cur_amount'], 3)} | {_usd(i['cur_cost'])} |"
              for i in items if not i["in_model"] and i["cur_cost"] >= 0.005]
    if hours:
        worst = max(hours, key=lambda h: abs(h["cur_requests"] - h["recorded_requests"]))
        diffs = [h["cur_requests"] - h["recorded_requests"] for h in hours]
        lines += ["\n## Lambda e PC hora a hora\n",
                  f"{len(hours)} horas com trafego. Diferenca de requisicoes (CUR menos registrado): de "
                  f"{br(min(diffs), 0)} a {br(max(diffs), 0)}; a maior em {worst['model']} as {worst['hour']}. "
                  "Detalhe em hours.csv.\n"]
    if warnings:
        lines.append("\nAvisos:\n" + "\n".join(f"- {w}" for w in warnings))
    return lines


# Execucao
def check(cloud, runs: list[str], raw: dict, snap: dict, snapshot_name: str, out_dir: Path, log=print) -> Path:
    from .cost_model import load_tests

    setup = Setup.from_config(raw)
    bucket = cloud.results_bucket
    summaries = [cloud.get_json(bucket, f"results/{run}/summary.json") for run in runs]
    tests = load_tests(cloud, runs)
    metas = [t[0] for t in tests if t[0].get("target", {}).get("model") in MODELS and "measure" in t[0]]
    res = Resources(summaries, metas, [t[1] for t in tests])
    windows = {s["run_id"]: window_hours(s) for s in summaries}
    all_hours = {h for hs in windows.values() for h in hs}
    warnings: list[str] = []

    recorded: dict = defaultdict(float)

    def add(model: str, usage: dict) -> None:
        for (h, key), v in usage.items():
            target = IPV4 if key == IPV4 else model
            recorded[(target, h, key if key != IPV4 else "vpc.public_ipv4_hour")] += v

    by_run: dict[str, list[dict]] = defaultdict(list)
    for m in metas:
        by_run[m["run_id"]].append(m)
    for s in summaries:
        run_metas = by_run[s["run_id"]]
        ec2 = (s.get("container_blocks") or {}).get("ec2") or {}
        for model in CONTAINER_MODELS:
            add(model, container_usage(run_metas, model, setup, ec2.get("instances")))
        add("lambda-pc", pc_usage(run_metas, setup))
        for h in windows[s["run_id"]]:
            for model in CONTAINER_MODELS:
                recorded[(model, h, "alb.hour")] += 1
                recorded[(IPV4, h, "vpc.public_ipv4_hour")] += ALB_IPV4
    for meta, _, cw in tests:
        if meta.get("target", {}).get("model") in CONTAINER_MODELS and "measure" in meta:
            add(meta["target"]["model"], lcu_usage(meta, cw))

    folders = {}
    for run in runs:
        for key in cloud.list_keys(bucket, f"results/{run}/"):
            if key.endswith("lambda-reports.jsonl.gz"):
                folders.setdefault(key.rsplit("/", 1)[0], []).append(key)
    lambda_metas = [m for m in metas if m["target"]["model"] in LAMBDA_MODELS]
    log(f"Lambda e PC: {len(lambda_metas)} testes; lendo os platform.report")

    def reports_of(meta):
        folder = f"results/{meta['run_id']}/{meta['test_id']}"
        keys = folders.get(folder, [])
        if not keys:
            return meta, None
        return meta, [r for k in keys for r in cloud.get_jsonl_gz(bucket, k)]

    _ = cloud.s3
    with ThreadPoolExecutor(8) as pool:
        for meta, reports in pool.map(reports_of, lambda_metas):
            if reports is None:
                warnings.append(f"{meta['run_id']}/{meta['test_id']}: sem platform.report; rode bench collect")
                continue
            add(meta["target"]["model"], lambda_usage(meta, reports))

    cost_bucket = cloud.output("base", "CostBucketName")
    cur = read_cur(cloud, cost_bucket, raw["cost_export"]["prefix"] + "/")
    log(f"CUR: {len(cur)} linhas de uso")
    covered = {r["hour"] for r in cur}
    missing = sorted(all_hours - covered)
    if missing:
        warnings.append(f"{len(missing)} horas das janelas sem nenhuma linha na CUR (exportacao atrasada?)")
    obs = observed(cur, res, all_hours, setup.instance_type)
    rows = compare(obs, recorded, windows, snap, setup.instance_type)
    items = totals(rows)
    prices = price_check(obs, snap)
    hours = hourly(obs, recorded, windows)

    out_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(out_dir / "prices.csv", prices)
    _write_csv(out_dir / "windows.csv", rows)
    _write_csv(out_dir / "items.csv", items)
    _write_csv(out_dir / "hours.csv", hours)
    (out_dir / "parameters.json").write_text(json.dumps({
        "runs": runs, "pricing": snapshot_name, "hours": len(all_hours),
        "windows": {r: [dt.datetime.fromtimestamp(h[0] / 1000, dt.timezone.utc).isoformat(),
                        dt.datetime.fromtimestamp(h[-1] / 1000, dt.timezone.utc).isoformat()] for r, h in windows.items()},
        "cur_rows": len(cur), "warnings": warnings,
    }, indent=2, ensure_ascii=False), encoding="utf8")
    path = out_dir / "summary.md"
    path.write_text("\n".join(summary_lines(items, prices, hours, len(windows), len(all_hours), snapshot_name,
                                            warnings)) + "\n", encoding="utf8")
    return path
