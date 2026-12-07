"""Modelo de custo da bateria (bench cost): custo por milhao, custo mensal e ponto de equilibrio.

E o custo modelado: preco de tabela (snapshot congelado em pricing/) vezes o uso medido em cada teste.
- Lambda: requisicao, HTTP API e duracao cobrada (billedDurationMs) x memoria.
- Lambda com PC: o mesmo com o preco de duracao do PC, mais o PC configurado com o N que a taxa pede (taxa / 10,
  mais 10%). As medicoes usaram 22 ambientes em todas as taxas; o custo nao, porque um N fixo faria o PC parecer
  absurdo nas taxas baixas. O transbordo medido paga a duracao sob demanda.
- Fargate e EC2: tarefas ou instancias do cenario, ALB por hora, 2 IPv4 do ALB e as LCUs medidas (ConsumedLCUs).
  No EC2 entra tambem o disco EBS.

Ficam de fora: nivel gratuito, creditos, CloudWatch, gerador de carga, bucket, ECR, IPv4 das tarefas
e transferencia de dados. O custo por milhao usa a primeira faixa de preco, como nos testes; o custo mensal aplica
as faixas (o HTTP API fica mais barato acima de 300 milhoes de requisicoes no mes). O mes tem 720 horas.

Sensibilidade ao alvo de CPU: os conteineres foram dimensionados para cerca de 60% de CPU (piloto de capacidade).
O ponto de equilibrio e o limite do PC sao refeitos com alvo de 40% e de 80%, com o mesmo uso medido; so a escada de
tarefas muda. A latencia nesses alvos nao foi medida (limitacao).

Sensibilidade a picos: com pico de 2 e de 5 vezes a taxa media, a Lambda paga so o que roda (o mesmo volume do mes),
enquanto o PC e os conteineres ficam dimensionados para o pico o mes inteiro: N do PC e escada de tarefas calculados
na taxa de pico, sem escala automatica, que nao foi medida. As LCUs e a duracao cobrada seguem o volume medio. E o
limite pessimista para os conteineres; com escala automatica o custo ficaria entre este e o do trafego uniforme.

Sensibilidade ao IPv4 das tarefas: o experimento roda sem NAT, e cada tarefa ou instancia tem um IPv4 publico, que fica
fora do modelo porque depende do desenho da rede. O custo por milhao e o ponto de equilibrio sao refeitos com um IPv4
por tarefa.

Sensibilidade a porta de entrada: o ponto de equilibrio e refeito sem o preco por requisicao do API Gateway, so para
mostrar o peso dele. A latencia sem ele nao foi medida, e o ALB continua no custo dos conteineres.

Sensibilidade ao N do PC: os testes usaram 22 ambientes em todas as taxas, e o modelo cobra o N que cada taxa pede. O
custo por milhao e refeito com os 22 medidos.

Sensibilidade a memoria da Lambda: o ponto de equilibrio e refeito com a duracao cobrada de cada memoria no piloto
(results/analysis/piloto-memoria/rows.csv, quando existe), sem testes novos. Os conteineres nao mudam.

Saidas em results/analysis/custo/: tests.csv, scenarios.csv, monthly.csv, breakeven.csv, sensitivity.csv,
peaks.csv, peaks_monthly.csv, ipv4.csv, ipv4_breakeven.csv, apigw_breakeven.csv, min_tasks_breakeven.csv, pc_fixed.csv,
memory.csv, parameters.json e summary.md. Nada e gravado
na AWS. Com `bench cost --from-tests tests.csv`, as tabelas saem do tests.csv de uma analise anterior, sem a AWS.
"""

from __future__ import annotations

import csv
import json
import math
import statistics as st
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from .capacity_pilot import tasks_needed
from .memory_pilot import br
from .pricing import price, tiered_cost

HOURS_PER_MONTH = 720
MODELS = ("lambda", "lambda-pc", "fargate", "ec2")
LOADS = ("ping", "cpu-media", "cpu-pesada")
MONTHLY_RATES = (1, 5, 10, 25, 50, 100, 200)
TARGET_SENSITIVITY = (0.40, 0.80)
PEAK_FACTORS = (2, 5)
PC_RPS_PER_ENV = 10
PC_MARGIN = 1.10
ALB_IPV4 = 2
EBS_GB = 30
# CPU por requisicao numa tarefa de 1 vCPU, em ms (piloto-capacidade/2026-11-17-manual-115231).
CPU_MS = {"fargate": {"ping": 0.27, "cpu-media": 10.47, "cpu-pesada": 50.61},
          "ec2": {"ping": 0.07, "cpu-media": 5.77, "cpu-pesada": 28.69}}


@dataclass(frozen=True)
class Setup:
    memory_mb: int
    fargate_gb: float
    instance_type: str
    target_cpu: float
    task_ipv4: bool = False      # sensibilidade: um IPv4 publico por tarefa ou instancia
    api_gateway: bool = True     # sensibilidade: sem o preco por requisicao do API Gateway
    pc_fixed: int | None = None  # sensibilidade: N do PC igual em todas as taxas (o dos testes)
    min_tasks: int = 1           # sensibilidade: tarefas ou instancias minimas, para ter redundancia entre zonas

    @property
    def gb(self) -> float:
        return self.memory_mb / 1024

    @classmethod
    def from_config(cls, raw: dict) -> "Setup":
        c = raw["containers"]
        return cls(memory_mb=int(raw["lambda_pc"]["memories_mb"][0]), fargate_gb=c["fargate_memory_mib"] / 1024,
                   instance_type=c["ec2_instance_type"], target_cpu=float(c["target_cpu"]))


@dataclass
class Row:
    run_id: str
    window: str
    test_id: str
    model: str
    load: str
    rate: int
    billed_ms_mean: float | None
    pc_environments: int | None
    spillover_fraction: float | None
    tasks: int | None
    lcu_per_hour: float | None
    usd_per_hour: float | None
    usd_per_million: float | None


@dataclass
class Scenario:
    model: str
    load: str
    rate: int
    n: int
    usd_per_million_median: float
    usd_per_million_low: float
    usd_per_million_high: float
    interval_coverage: float
    usd_per_million_min: float
    usd_per_million_max: float
    billed_ms_median: float | None
    tasks: int | None
    lcu_per_hour_median: float | None
    spillover_fraction_max: float | None


@dataclass
class Params:
    """Uso medido que alimenta o custo mensal, por modelo e carga."""
    billed_ms: dict[tuple[str, str], float]
    lcu_per_rps: dict[tuple[str, str], float]


def pc_environments(rate: float) -> int:
    """N do custo: taxa / 10 req/s por ambiente, mais 10%. O round evita subir um degrau por erro de ponto flutuante."""
    return max(1, math.ceil(round(rate / PC_RPS_PER_ENV * PC_MARGIN, 9)))


def pc_n(setup: Setup, rate: float) -> int:
    return setup.pc_fixed or pc_environments(rate)


def container_tasks(model: str, load: str, rate: float, target_cpu: float) -> int:
    return max(1, math.ceil(round(tasks_needed(rate, CPU_MS[model][load], target_cpu), 9)))


def api_request(snap: dict, setup: Setup) -> float:
    return price(snap, "apigw.http_request") if setup.api_gateway else 0.0


def lambda_hour(snap: dict, setup: Setup, rate: float, billed_ms: float) -> float:
    per_req = price(snap, "lambda.request") + api_request(snap, setup) \
        + billed_ms / 1000 * setup.gb * price(snap, "lambda.gb_second")
    return rate * 3600 * per_req


def pc_hour(snap: dict, setup: Setup, rate: float, billed_ms: float, spillover: float = 0.0) -> float:
    duration = (1 - spillover) * price(snap, "lambda.pc_duration_gb_second") + spillover * price(snap, "lambda.gb_second")
    per_req = price(snap, "lambda.request") + api_request(snap, setup) + billed_ms / 1000 * setup.gb * duration
    return pc_n(setup, rate) * setup.gb * 3600 * price(snap, "lambda.pc_gb_second") + rate * 3600 * per_req


def container_hour(snap: dict, setup: Setup, model: str, tasks: int, lcu_per_hour: float) -> float:
    alb = price(snap, "alb.hour") + ALB_IPV4 * price(snap, "vpc.public_ipv4_hour") \
        + lcu_per_hour * price(snap, "alb.lcu_hour")
    if model == "fargate":
        unit = price(snap, "fargate.vcpu_hour") + setup.fargate_gb * price(snap, "fargate.gb_hour")
    else:
        unit = price(snap, f"ec2.{setup.instance_type}_hour") \
            + EBS_GB * price(snap, "ebs.gp3_gb_month") / HOURS_PER_MONTH
    if setup.task_ipv4:
        unit += price(snap, "vpc.public_ipv4_hour")
    return tasks * unit + alb


def monthly(snap: dict, setup: Setup, params: Params, model: str, load: str, rate: float,
            peak: float = 1.0) -> float:
    """Custo de um mes com taxa media `rate`, com as faixas de preco. Com `peak` acima de 1, o PC e os conteineres
    ficam dimensionados para a taxa de pico (rate x peak) o mes inteiro; o volume, e com ele a Lambda, nao muda."""
    capacity_rate = rate * peak
    requests = rate * 3600 * HOURS_PER_MONTH
    if model in ("lambda", "lambda-pc"):
        gb_seconds = requests * params.billed_ms[(model, load)] / 1000 * setup.gb
        base = requests * price(snap, "lambda.request")
        if setup.api_gateway:
            base += tiered_cost(snap, "apigw.http_request", requests)
        if model == "lambda":
            return base + tiered_cost(snap, "lambda.gb_second", gb_seconds)
        provisioned = pc_n(setup, capacity_rate) * setup.gb * 3600 * HOURS_PER_MONTH \
            * price(snap, "lambda.pc_gb_second")
        return base + gb_seconds * price(snap, "lambda.pc_duration_gb_second") + provisioned
    tasks = max(setup.min_tasks, container_tasks(model, load, capacity_rate, setup.target_cpu))
    return HOURS_PER_MONTH * container_hour(snap, setup, model, tasks, params.lcu_per_rps[(model, load)] * rate)


def median_interval(values: list[float], level: float = 0.95) -> tuple[float, float, float]:
    """Intervalo exato da mediana por estatistica de ordem: (inferior, superior, cobertura)."""
    xs = sorted(values)
    n = len(xs)
    k, coverage = 1, 1 - 2 / 2 ** n
    for candidate in range(2, (n + 1) // 2 + 1):
        c = 1 - 2 * sum(math.comb(n, i) for i in range(candidate)) / 2 ** n
        if c < level:
            break
        k, coverage = candidate, c
    return xs[k - 1], xs[n - k], coverage


def _metric(cw: dict | None, prefix: str) -> dict | None:
    for key, value in ((cw or {}).get("summary") or {}).items():
        if key.startswith(prefix):
            return value
    return None


def row_from_test(meta: dict, coll: dict | None, cw: dict | None, snap: dict, setup: Setup,
                  warnings: list[str]) -> Row:
    model, load, rate = meta["target"]["model"], meta["load"], meta["rate"]
    billed = spill = n_pc = tasks = lcu = hourly = None
    label = f"{meta['run_id']}/{meta['test_id']}"
    if model in ("lambda", "lambda-pc"):
        billed = (coll or {}).get("billed_duration_ms_mean")
        if billed is None:
            warnings.append(f"{label}: sem duracao cobrada; rode bench collect")
        elif model == "lambda":
            hourly = lambda_hour(snap, setup, rate, billed)
        else:
            spilled = _metric(cw, "lambda-alias:ProvisionedConcurrencySpilloverInvocations:Sum")
            served = _metric(cw, "lambda-alias:ProvisionedConcurrencyInvocations:Sum")
            if spilled is None or served is None:
                warnings.append(f"{label}: sem metricas de PC; transbordo tratado como zero")
                spill = 0.0
            else:
                total = spilled["sum"] + served["sum"]
                spill = spilled["sum"] / total if total else 0.0
            n_pc = pc_environments(rate)
            hourly = pc_hour(snap, setup, rate, billed, spill)
    else:
        tasks = (meta.get("capacity") or {}).get("tasks")
        consumed = _metric(cw, "alb:ConsumedLCUs:Sum")
        if tasks is None or not consumed or not consumed.get("points"):
            warnings.append(f"{label}: sem tarefas ou sem ConsumedLCUs")
        else:
            # Cada ponto de 1 minuto traz as LCU-hora consumidas naquele minuto.
            lcu = consumed["sum"] / consumed["points"] * 60
            hourly = container_hour(snap, setup, model, tasks, lcu)
    per_million = hourly / (rate * 3600) * 1e6 if hourly is not None else None
    return Row(run_id=meta["run_id"], window=meta["window"], test_id=meta["test_id"], model=model, load=load, rate=rate,
               billed_ms_mean=billed, pc_environments=n_pc, spillover_fraction=spill, tasks=tasks, lcu_per_hour=lcu,
               usd_per_hour=hourly, usd_per_million=per_million)


def rows_from_tests(tests: list[tuple[dict, dict | None, dict | None]], snap: dict,
                    setup: Setup) -> tuple[list[Row], list[str]]:
    """Uma linha por cenario e janela, usando a ultima tentativa valida."""
    best: dict[tuple, tuple] = {}
    seen: set[tuple] = set()
    for test in tests:
        meta = test[0]
        model = (meta.get("target") or {}).get("model")
        if model not in MODELS or "measure" not in meta:
            continue
        key = (meta["run_id"], model, meta["load"], meta["rate"])
        seen.add(key)
        if meta.get("valid") and (key not in best or meta.get("attempt", 0) > best[key][0].get("attempt", 0)):
            best[key] = test
    warnings = [f"{k[0]}: {k[1]} {k[2]} {k[3]} req/s sem teste valido" for k in sorted(seen - set(best))]
    rows = [row_from_test(*best[key], snap, setup, warnings) for key in sorted(best)]
    return rows, warnings


def aggregate(rows: list[Row]) -> list[Scenario]:
    groups: dict[tuple, list[Row]] = defaultdict(list)
    for r in rows:
        if r.usd_per_million is not None:
            groups[(r.model, r.load, r.rate)].append(r)
    out = []
    for model in MODELS:
        for load in LOADS:
            for rate in sorted({k[2] for k in groups if k[0] == model and k[1] == load}):
                g = groups[(model, load, rate)]
                costs = [r.usd_per_million for r in g]
                low, high, coverage = median_interval(costs)
                billed = [r.billed_ms_mean for r in g if r.billed_ms_mean is not None]
                lcu = [r.lcu_per_hour for r in g if r.lcu_per_hour is not None]
                spill = [r.spillover_fraction for r in g if r.spillover_fraction is not None]
                out.append(Scenario(model=model, load=load, rate=rate, n=len(g), usd_per_million_median=st.median(costs),
                                    usd_per_million_low=low, usd_per_million_high=high, interval_coverage=coverage,
                                    usd_per_million_min=min(costs), usd_per_million_max=max(costs),
                                    billed_ms_median=st.median(billed) if billed else None, tasks=g[0].tasks,
                                    lcu_per_hour_median=st.median(lcu) if lcu else None,
                                    spillover_fraction_max=max(spill) if spill else None))
    return out


def usage_params(rows: list[Row]) -> Params:
    """Duracao cobrada e LCU por req/s: mediana dos testes de cada modelo e carga."""
    billed, lcu = defaultdict(list), defaultdict(list)
    for r in rows:
        if r.billed_ms_mean is not None:
            billed[(r.model, r.load)].append(r.billed_ms_mean)
        if r.lcu_per_hour is not None:
            lcu[(r.model, r.load)].append(r.lcu_per_hour / r.rate)
    return Params(billed_ms={k: st.median(v) for k, v in billed.items()},
                  lcu_per_rps={k: st.median(v) for k, v in lcu.items()})


def monthly_table(snap: dict, setup: Setup, params: Params, peak: float = 1.0) -> list[dict]:
    out = []
    for load in LOADS:
        for rate in MONTHLY_RATES:
            row = {"load": load, "rate": rate, "requests_month_millions": rate * 3600 * HOURS_PER_MONTH / 1e6,
                   "pc_environments": pc_environments(rate * peak),
                   "fargate_tasks": container_tasks("fargate", load, rate * peak, setup.target_cpu),
                   "ec2_instances": container_tasks("ec2", load, rate * peak, setup.target_cpu)}
            if peak != 1:
                row = {"peak": peak, **row}
            for model in MODELS:
                row[f"{model}_usd_month"] = monthly(snap, setup, params, model, load, rate, peak)
            out.append(row)
    return out


def breakeven(snap: dict, setup: Setup, params: Params, max_rate: float = 400.0,
              step: float = 0.01, peak: float = 1.0) -> tuple[list[dict], dict[str, float | None]]:
    """Onde cada modelo passa a custar menos que a Lambda e ate onde o PC e o mais barato sem cold start.

    first_cheaper_rate e a primeira taxa em que o modelo custa menos; stays_cheaper_rate e a taxa a partir da qual
    ele continua mais barato ate max_rate (a escada dos conteineres pode cruzar a reta da Lambda mais de uma vez).
    As taxas sao medias; `peak` dimensiona o PC e os conteineres para o pico (ver monthly).
    """
    count = int(round(max_rate / step))
    rates = [round(i * step, 6) for i in range(1, count + 1)]
    out, limits = [], {}
    for load in LOADS:
        costs = {m: [monthly(snap, setup, params, m, load, r, peak) for r in rates] for m in MODELS}
        for model in ("lambda-pc", "fargate", "ec2"):
            first = stays = None
            previous = False
            for i, rate in enumerate(rates):
                cheaper = costs[model][i] < costs["lambda"][i]
                if cheaper and first is None:
                    first = rate
                if cheaper and not previous:
                    stays = rate
                if not cheaper:
                    stays = None
                previous = cheaper
            out.append({"load": load, "model": model, "first_cheaper_rate": first, "stays_cheaper_rate": stays,
                        "stays_requests_month_millions": stays * 3600 * HOURS_PER_MONTH / 1e6 if stays else None})
        limit = None
        for i, rate in enumerate(rates):
            if costs["lambda-pc"][i] >= min(costs["fargate"][i], costs["ec2"][i]):
                break
            limit = rate
        limits[load] = limit
    return out, limits


def target_sensitivity(snap: dict, setup: Setup, params: Params, targets: tuple[float, ...] = TARGET_SENSITIVITY,
                       **kwargs) -> list[dict]:
    """Ponto de equilibrio e limite do PC com outros alvos de CPU nos conteineres (o alvo da bateria vai junto)."""
    out = []
    for target in sorted({*targets, setup.target_cpu}):
        even, limits = breakeven(snap, replace(setup, target_cpu=target), params, **kwargs)
        out += [{"target_cpu": target, **e, "pc_limit_rate": limits[e["load"]]} for e in even]
    return out


def peak_sensitivity(snap: dict, setup: Setup, params: Params, peaks: tuple[float, ...] = PEAK_FACTORS,
                     **kwargs) -> list[dict]:
    """Ponto de equilibrio e limite do PC com pico de `peaks` vezes a media (o trafego uniforme, 1, vai junto)."""
    out = []
    for peak in sorted({1, *peaks}):
        even, limits = breakeven(snap, setup, params, peak=peak, **kwargs)
        out += [{"peak": peak, **e, "pc_limit_rate": limits[e["load"]]} for e in even]
    return out


def reprice(snap: dict, setup: Setup, row: Row) -> Row:
    """O mesmo uso medido, com outra configuracao do modelo (IPv4 por tarefa ou N fixo do PC)."""
    if row.model == "lambda-pc":
        hourly = pc_hour(snap, setup, row.rate, row.billed_ms_mean, row.spillover_fraction or 0.0)
        row = replace(row, pc_environments=pc_n(setup, row.rate))
    elif row.model in ("fargate", "ec2"):
        hourly = container_hour(snap, setup, row.model, row.tasks, row.lcu_per_hour)
    else:
        return row
    return replace(row, usd_per_hour=hourly, usd_per_million=hourly / (row.rate * 3600) * 1e6)


def _compare(snap: dict, base: Setup, other: Setup, rows: list[Row], models: tuple[str, ...], label: str) -> list[dict]:
    """Mediana do custo por milhao no modelo principal e na variante, por cenario."""
    used = [r for r in rows if r.model in models and r.usd_per_million is not None]
    main = {(s.model, s.load, s.rate): s for s in aggregate([reprice(snap, base, r) for r in used])}
    alt = {(s.model, s.load, s.rate): s for s in aggregate([reprice(snap, other, r) for r in used])}
    return [{"model": k[0], "load": k[1], "rate": k[2], "usd_per_million": s.usd_per_million_median,
             f"usd_per_million_{label}": alt[k].usd_per_million_median,
             "ratio": alt[k].usd_per_million_median / s.usd_per_million_median} for k, s in main.items()]


def ipv4_sensitivity(snap: dict, setup: Setup, params: Params, rows: list[Row], **kwargs) -> tuple[list[dict], list[dict]]:
    """Custo por milhao e ponto de equilibrio com um IPv4 publico por tarefa ou instancia."""
    other = replace(setup, task_ipv4=True)
    even = []
    for task_ipv4, s in ((False, setup), (True, other)):
        found, limits = breakeven(snap, s, params, **kwargs)
        even += [{"task_ipv4": task_ipv4, **e, "pc_limit_rate": limits[e["load"]]} for e in found]
    return _compare(snap, setup, other, rows, ("fargate", "ec2"), "com_ipv4"), even


def apigw_sensitivity(snap: dict, setup: Setup, params: Params, **kwargs) -> list[dict]:
    """Ponto de equilibrio sem o preco por requisicao do API Gateway: mostra o peso da porta de entrada."""
    out = []
    for api_gateway in (True, False):
        found, limits = breakeven(snap, replace(setup, api_gateway=api_gateway), params, **kwargs)
        out += [{"api_gateway": api_gateway, **e, "pc_limit_rate": limits[e["load"]]} for e in found]
    return out


def min_tasks_sensitivity(snap: dict, setup: Setup, params: Params, n: int = 2, **kwargs) -> list[dict]:
    """Ponto de equilibrio com pelo menos n tarefas ou instancias, como numa implantacao com redundancia entre zonas."""
    out = []
    for m in (1, n):
        found, limits = breakeven(snap, replace(setup, min_tasks=m), params, **kwargs)
        out += [{"min_tasks": m, **e, "pc_limit_rate": limits[e["load"]]} for e in found]
    return out


def pc_fixed_sensitivity(snap: dict, setup: Setup, rows: list[Row], n: int) -> list[dict]:
    """Custo por milhao do PC com o N dos testes em todas as taxas, ao lado do N que cada taxa pede."""
    out = _compare(snap, setup, replace(setup, pc_fixed=n), rows, ("lambda-pc",), f"com_{n}")
    return [{**r, "environments": pc_environments(r["rate"]), "fixed_environments": n} for r in out]


def memory_sensitivity(snap: dict, setup: Setup, params: Params, pilot: list[dict], **kwargs) -> list[dict]:
    """Ponto de equilibrio dos conteineres contra a Lambda de cada memoria do piloto."""
    out = []
    for memory in sorted({int(r["memory_mb"]) for r in pilot}):
        billed = {("lambda", load): st.median(float(r["billed_ms_mean"]) for r in pilot
                                              if int(r["memory_mb"]) == memory and r["load"] == load) for load in LOADS}
        # So a Lambda muda de memoria; o PC fica com a duracao da bateria e nao entra na saida.
        even, _ = breakeven(snap, replace(setup, memory_mb=memory),
                            replace(params, billed_ms={**params.billed_ms, **billed}), **kwargs)
        out += [{"memory_mb": memory, "billed_ms": billed[("lambda", e["load"])], **e} for e in even
                if e["model"] != "lambda-pc"]
    return out


def read_pilot(path: Path) -> list[dict] | None:
    if not path.exists():
        return None
    with open(path, encoding="utf8", newline="") as f:
        return list(csv.DictReader(f))


def rows_from_csv(path: Path) -> list[Row]:
    """As linhas do tests.csv de uma analise anterior."""
    ints, floats = ("pc_environments", "tasks"), ("billed_ms_mean", "spillover_fraction", "lcu_per_hour", "usd_per_hour",
                                                  "usd_per_million")
    with open(path, encoding="utf8", newline="") as f:
        return [Row(**{**r, "rate": int(r["rate"]), **{k: int(r[k]) if r[k] else None for k in ints},
                       **{k: float(r[k]) if r[k] else None for k in floats}}) for r in csv.DictReader(f)]


def _write_csv(path: Path, rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def _rate(x: float | None) -> str:
    return br(x, 2) if x is not None else "nao cruza"


def write_outputs(out_dir: Path, rows: list[Row], scenarios: list[Scenario], table: list[dict], even: list[dict],
                  limits: dict, params: Params, warnings: list[str], snapshot_name: str, runs: list[str],
                  sensitivity: list[dict] | None = None, peaks: list[dict] | None = None,
                  peak_tables: list[dict] | None = None, ipv4: list[dict] | None = None,
                  ipv4_even: list[dict] | None = None, pc_fixed: list[dict] | None = None,
                  memory: list[dict] | None = None, apigw: list[dict] | None = None,
                  min_tasks: list[dict] | None = None) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(out_dir / "tests.csv", [asdict(r) for r in rows])
    _write_csv(out_dir / "scenarios.csv", [asdict(s) for s in scenarios])
    _write_csv(out_dir / "monthly.csv", table)
    _write_csv(out_dir / "breakeven.csv", even)
    if sensitivity:
        _write_csv(out_dir / "sensitivity.csv", sensitivity)
    if peaks:
        _write_csv(out_dir / "peaks.csv", peaks)
    if peak_tables:
        _write_csv(out_dir / "peaks_monthly.csv", peak_tables)
    if ipv4:
        _write_csv(out_dir / "ipv4.csv", ipv4)
    if ipv4_even:
        _write_csv(out_dir / "ipv4_breakeven.csv", ipv4_even)
    if apigw:
        _write_csv(out_dir / "apigw_breakeven.csv", apigw)
    if min_tasks:
        _write_csv(out_dir / "min_tasks_breakeven.csv", min_tasks)
    if pc_fixed:
        _write_csv(out_dir / "pc_fixed.csv", pc_fixed)
    if memory:
        _write_csv(out_dir / "memory.csv", memory)
    (out_dir / "parameters.json").write_text(json.dumps({
        "runs": runs, "pricing": snapshot_name, "hours_per_month": HOURS_PER_MONTH,
        "billed_ms": {f"{m}/{l}": v for (m, l), v in sorted(params.billed_ms.items())},
        "lcu_per_rps": {f"{m}/{l}": v for (m, l), v in sorted(params.lcu_per_rps.items())},
        "pc_cheapest_without_cold_start_until_rps": limits, "warnings": warnings,
    }, indent=2, ensure_ascii=False), encoding="utf8")
    lines = ["# Modelo de custo\n", f"{len(runs)} janelas, {len(rows)} testes. Precos: {snapshot_name}. Mes de "
             f"{HOURS_PER_MONTH} horas, trafego uniforme.\n", "## Ponto de equilibrio contra a Lambda (req/s)\n",
             "| Carga | Modelo | Primeira taxa mais barata | Fica mais barato a partir de |", "|---|---|---|---|"]
    lines += [f"| {e['load']} | {e['model']} | {_rate(e['first_cheaper_rate'])} | {_rate(e['stays_cheaper_rate'])} |"
              for e in even]
    lines += ["\n## PC como opcao sem cold start mais barata\n", "| Carga | Ate (req/s) |", "|---|---|"]
    lines += [f"| {load} | {_rate(limit)} |" for load, limit in limits.items()]
    if sensitivity:
        targets = sorted({x["target_cpu"] for x in sensitivity})
        by = {(x["target_cpu"], x["load"], x["model"]): x for x in sensitivity}
        head = " | ".join(f"{br(100 * t, 0)}% de CPU" for t in targets)
        lines += ["\n## Sensibilidade ao alvo de CPU dos conteineres (req/s a partir da qual fica mais barato que a "
                  "Lambda)\n", f"| Carga | Modelo | {head} |", "|---|---|" + "---|" * len(targets)]
        for load in LOADS:
            for model in ("fargate", "ec2"):
                lines.append(f"| {load} | {model} | " + " | ".join(
                    _rate(by[(t, load, model)]["stays_cheaper_rate"]) for t in targets) + " |")
            lines.append(f"| {load} | PC mais barato sem cold start ate | " + " | ".join(
                _rate(by[(t, load, "fargate")]["pc_limit_rate"]) for t in targets) + " |")
    if peaks:
        factors = sorted({x["peak"] for x in peaks})
        by = {(x["peak"], x["load"], x["model"]): x for x in peaks}
        head = " | ".join("uniforme" if f == 1 else f"pico de {br(f, 0)}x" for f in factors)
        lines += ["\n## Sensibilidade a picos (taxa media, em req/s, a partir da qual fica mais barato que a Lambda)\n",
                  "O PC e os conteineres ficam dimensionados para o pico o mes inteiro; a Lambda paga o volume.\n",
                  f"| Carga | Modelo | {head} |", "|---|---|" + "---|" * len(factors)]
        for load in LOADS:
            for model in ("fargate", "ec2"):
                lines.append(f"| {load} | {model} | " + " | ".join(
                    _rate(by[(f, load, model)]["stays_cheaper_rate"]) for f in factors) + " |")
            lines.append(f"| {load} | PC mais barato sem cold start ate | " + " | ".join(
                _rate(by[(f, load, "fargate")]["pc_limit_rate"]) for f in factors) + " |")
    if ipv4_even:
        by = {(x["task_ipv4"], x["load"], x["model"]): x for x in ipv4_even}
        lines += ["\n## Sensibilidade ao IPv4 das tarefas (req/s a partir da qual fica mais barato que a Lambda)\n",
                  "| Carga | Modelo | Sem IPv4 | Com um IPv4 por tarefa |", "|---|---|---|---|"]
        lines += [f"| {load} | {m} | {_rate(by[(False, load, m)]['stays_cheaper_rate'])} | "
                  f"{_rate(by[(True, load, m)]['stays_cheaper_rate'])} |" for load in LOADS for m in ("fargate", "ec2")]
        lines += [f"| {load} | PC mais barato sem cold start ate | {_rate(by[(False, load, 'ec2')]['pc_limit_rate'])} | "
                  f"{_rate(by[(True, load, 'ec2')]['pc_limit_rate'])} |" for load in LOADS]
    if apigw:
        by = {(x["api_gateway"], x["load"], x["model"]): x["stays_cheaper_rate"] for x in apigw}
        lines += ["\n## Sensibilidade ao API Gateway (req/s a partir da qual fica mais barato que a Lambda)\n",
                  "| Carga | Modelo | Com API Gateway | Sem API Gateway |", "|---|---|---|---|"]
        lines += [f"| {load} | {m} | {_rate(by[(True, load, m)])} | {_rate(by[(False, load, m)])} |"
                  for load in LOADS for m in ("fargate", "ec2")]
    if min_tasks:
        n = max(x["min_tasks"] for x in min_tasks)
        by = {(x["min_tasks"], x["load"], x["model"]): x for x in min_tasks}
        lines += [f"\n## Sensibilidade a {n} tarefas ou instancias no minimo (req/s a partir da qual fica mais barato "
                  "que a Lambda)\n", f"| Carga | Modelo | 1 tarefa | {n} tarefas |", "|---|---|---|---|"]
        lines += [f"| {load} | {m} | {_rate(by[(1, load, m)]['stays_cheaper_rate'])} | "
                  f"{_rate(by[(n, load, m)]['stays_cheaper_rate'])} |" for load in LOADS for m in ("fargate", "ec2")]
        lines += [f"| {load} | PC mais barato sem cold start ate | {_rate(by[(1, load, 'ec2')]['pc_limit_rate'])} | "
                  f"{_rate(by[(n, load, 'ec2')]['pc_limit_rate'])} |" for load in LOADS]
    if pc_fixed:
        n = pc_fixed[0]["fixed_environments"]
        lines += ["\n## PC com o N dos testes em todas as taxas (US$ por milhao)\n",
                  f"| Carga | Taxa | N que a taxa pede | Custo | Custo com {n} | Razao |", "|---|---|---|---|---|---|"]
        lines += [f"| {x['load']} | {x['rate']} | {x['environments']} | {br(x['usd_per_million'])} | "
                  f"{br(x[f'usd_per_million_com_{n}'])} | {br(x['ratio'])} |" for x in pc_fixed]
    if memory:
        sizes = sorted({x["memory_mb"] for x in memory})
        by = {(x["memory_mb"], x["load"], x["model"]): x["stays_cheaper_rate"] for x in memory}
        lines += ["\n## Sensibilidade a memoria da Lambda, com a duracao cobrada do piloto (req/s a partir da qual fica "
                  "mais barato que a Lambda)\n", "| Carga | Modelo | " + " | ".join(f"{m} MB" for m in sizes) + " |",
                  "|---|---|" + "---|" * len(sizes)]
        lines += [f"| {load} | {m} | " + " | ".join(_rate(by[(x, load, m)]) for x in sizes) + " |"
                  for load in LOADS for m in ("fargate", "ec2")]
    lines += ["\n## Custo mensal (US$)\n", "| Carga | Taxa | Lambda | Lambda com PC | Fargate | EC2 |", "|---|---|---|---|---|---|"]
    lines += [f"| {t['load']} | {t['rate']} | " + " | ".join(br(t[f"{m}_usd_month"]) for m in MODELS) + " |" for t in table]
    if warnings:
        lines.append("\nAvisos:\n" + "\n".join(f"- {w}" for w in warnings))
    path = out_dir / "summary.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf8")
    return path


def runs_of(cloud, profile: str) -> list[str]:
    keys = cloud.list_keys(cloud.results_bucket, f"results/{profile}/")
    runs = sorted({k.split("/")[2] for k in keys if k.endswith("/plan.json")})
    if not runs:
        raise SystemExit(f"nenhuma execucao do perfil {profile}")
    return [f"{profile}/{r}" for r in runs]


def load_tests(cloud, runs: list[str]) -> list[tuple[dict, dict | None, dict | None]]:
    bucket = cloud.results_bucket
    _ = cloud.s3  # cria o cliente antes das threads
    items = []
    for run in runs:
        keys = set(cloud.list_keys(bucket, f"results/{run}/"))
        for key in sorted(k for k in keys if k.endswith("/metadata.json")):
            folder = key.rsplit("/", 1)[0]
            items.append((key, *(f"{folder}/{n}" if f"{folder}/{n}" in keys else None
                                 for n in ("collect.json", "cloudwatch-metrics.json"))))

    def fetch(item):
        return tuple(cloud.get_json(bucket, k) if k else None for k in item)

    with ThreadPoolExecutor(16) as pool:
        return list(pool.map(fetch, items))


def analyze(tests: list, snap: dict, snapshot_name: str, runs: list[str], raw: dict, out_dir: Path) -> Path:
    setup = Setup.from_config(raw)
    rows, warnings = rows_from_tests(tests, snap, setup)
    return analyze_rows(rows, warnings, snap, snapshot_name, runs, raw, out_dir)


def analyze_rows(rows: list[Row], warnings: list[str], snap: dict, snapshot_name: str, runs: list[str], raw: dict,
                 out_dir: Path) -> Path:
    setup = Setup.from_config(raw)
    if not rows:
        raise SystemExit("nenhum teste valido para o modelo de custo")
    params = usage_params(rows)
    table = monthly_table(snap, setup, params)
    even, limits = breakeven(snap, setup, params)
    peak_tables = [r for f in PEAK_FACTORS for r in monthly_table(snap, setup, params, f)]
    ipv4, ipv4_even = ipv4_sensitivity(snap, setup, params, rows)
    pilot = read_pilot(out_dir.parent / "piloto-memoria" / "rows.csv")
    memory = memory_sensitivity(snap, setup, params, pilot) if pilot else None
    pc_fixed = pc_fixed_sensitivity(snap, setup, rows, int(raw["lambda_pc"]["provisioned_concurrency"]))
    return write_outputs(out_dir, rows, aggregate(rows), table, even, limits, params, warnings, snapshot_name, runs,
                         target_sensitivity(snap, setup, params), peak_sensitivity(snap, setup, params), peak_tables,
                         ipv4, ipv4_even, pc_fixed, memory, apigw_sensitivity(snap, setup, params),
                         min_tasks_sensitivity(snap, setup, params))
