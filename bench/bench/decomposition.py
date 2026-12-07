"""Decomposicao da latencia da bateria (bench decompose): onde fica o tempo de cada requisicao.

Cada camada registra o seu tempo, e a diferenca entre
camadas vizinhas mostra onde a latencia esta:

| Trecho              | Lambda                                      | Fargate e EC2                               |
| Rede                | cliente (wrk2) menos responseLatency do API | cliente menos o tempo total no ALB          |
| Entrada gerenciada  | responseLatency menos integrationLatency    | request + response processing time do ALB   |
| Plataforma          | integrationLatency menos durationMs         | (dentro do tempo no alvo)                   |
| Codigo              | durationMs do platform.report               | (dentro do tempo no alvo)                   |
| Alvo                | integrationLatency                          | target_processing_time do ALB               |

Na Lambda, o access log do HTTP API e o platform.report sao ligados requisicao a requisicao pelo
integrationRequestId (arquivos da coleta no bucket). Nos conteineres, as linhas do log do ALB (alb-logs/<modelo>/
no bucket) entram no teste pelo request_creation_time dentro do trecho que o wrk2 grava. O app nao escreve log
por requisicao, entao o tempo de codigo dos conteineres nao aparece sob carga: o tempo no alvo junta plataforma e
codigo, e a CPU por requisicao do piloto de capacidade vai ao lado como referencia.

O wrk2 so guarda o histograma, entao a rede sai por diferenca de distribuicoes no mesmo teste: a media da rede e a
media do cliente menos a media no servidor, e o p50 e o p99 da rede sao a diferenca dos percentis (nao sao o
percentil de uma diferenca). A diferenca tambem carrega a correcao de omissao coordenada do wrk2: quando o servidor
para, o wrk2 conta a latencia desde o horario em que cada requisicao deveria ter saido, e o servidor so a ve quando
ela sai. Nas pausas do Fargate, a "rede" do p99 e quase toda essa espera no cliente, e nao rede. O ALB registra
com resolucao de 1 ms e o API Gateway em ms inteiros, entao trechos abaixo de 1 ms (o alvo no ping) ficam no
limite da medida. Por isso so as medias somam: cliente = rede + entrada + plataforma + codigo. As
barras empilhadas usam as medias, e o p50 e o p99 de cada trecho mostram a forma de cada um. Por cenario, vale a
mediana das 10 janelas.

Saidas em results/analysis/decomposicao/: tests.csv, scenarios.csv, parameters.json e summary.md. Nada e gravado
na AWS.
"""

from __future__ import annotations

import bisect
import csv
import datetime as dt
import gzip
import json
import re
import statistics as st
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .collect import access_time_ms
from .cost_model import CPU_MS, LOADS, MODELS
from .latency import latest_valid
from .memory_pilot import br

LAMBDA_MODELS = ("lambda", "lambda-pc")
CONTAINER_MODELS = ("fargate", "ec2")
ALB_PREFIX = "alb-logs"
PARTS = ("client", "edge", "network", "gateway", "backend", "platform", "code")
STATS = ("mean", "p50", "p99")
# O ALB entrega um arquivo a cada 5 minutos por no, com um horario no nome. Na bateria, o arquivo de 00:30 trazia
# requisicoes de 00:30:08 em diante, entao o horario nao e o fim do intervalo: a folga vale para os dois lados.
ALB_FILE_SLACK_MS = 10 * 60_000
# Cobertura: requisicoes ligadas no servidor sobre a contagem do histograma do wrk2.
COVERAGE_WARN = (0.98, 1.02)

_ALB_CREATED = re.compile(r'" (?:\d+|-) (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z) "')
_ALB_FILE_TIME = re.compile(r"_(\d{8}T\d{4})Z_")


class Dist:
    """Distribuicao de um trecho num teste, em contagens por valor (ms com 2 casas)."""

    def __init__(self):
        self.counts: Counter = Counter()
        self.n = 0
        self.total = 0.0

    def add(self, value: float) -> None:
        self.counts[round(value, 2)] += 1
        self.n += 1
        self.total += value

    def mean(self) -> float | None:
        return self.total / self.n if self.n else None

    def quantile(self, q: float) -> float | None:
        """O menor valor cuja fracao acumulada alcanca q (a mesma regra do wrk2)."""
        if not self.n:
            return None
        cumulative = 0
        for value in sorted(self.counts):
            cumulative += self.counts[value]
            if cumulative >= q * self.n - 1e-9:
                return value
        return None

    def stats(self) -> dict[str, float | None]:
        return {"mean": self.mean(), "p50": self.quantile(0.50), "p99": self.quantile(0.99)}


def _num(x) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def window_ms(meta: dict) -> tuple[int, int]:
    """O trecho que o wrk2 grava no histograma: depois da calibracao, ate o fim da medicao."""
    m = meta["measure"]
    return (m.get("recorded_start") or m["start"])["epoch_ms"], m["end"]["epoch_ms"]


def lambda_parts(meta: dict, access: list[dict], reports: list[dict]) -> dict[str, Dist]:
    start, end = window_ms(meta)
    durations = {r.get("requestId"): r.get("durationMs") for r in reports}
    parts = {k: Dist() for k in ("edge", "gateway", "backend", "platform", "code")}
    for a in access:
        t = access_time_ms(a)
        if t is None or not start <= t <= end:
            continue
        total, integration = _num(a.get("responseLatency")), _num(a.get("integrationLatency"))
        duration = durations.get(a.get("integrationRequestId"))
        if total is None or integration is None or duration is None:
            continue
        parts["edge"].add(total)
        parts["gateway"].add(total - integration)
        parts["backend"].add(integration)
        parts["platform"].add(integration - duration)
        parts["code"].add(duration)
    return parts


def parse_alb_line(line: str) -> tuple[int, float, float, float] | None:
    """(request_creation_time em ms, request, target e response processing time em ms) ou None."""
    fields = line.split(" ", 12)
    if len(fields) < 13:
        return None
    req, target, resp = _num(fields[5]), _num(fields[6]), _num(fields[7])
    if req is None or target is None or resp is None or min(req, target, resp) < 0:
        return None  # -1: sem resposta do alvo (erro ou conexao fechada)
    m = _ALB_CREATED.search(fields[12])
    if not m:
        return None
    created = dt.datetime.fromisoformat(m.group(1).replace("Z", "+00:00"))
    return int(created.timestamp() * 1000), req * 1000, target * 1000, resp * 1000


class AlbIndex:
    """Liga as linhas do log do ALB de um modelo aos testes pelo horario de chegada."""

    def __init__(self, metas: list[dict]):
        self.windows = sorted((*window_ms(m), m["test_id"], m["run_id"]) for m in metas)
        self.starts = [w[0] for w in self.windows]
        self.parts: dict[tuple, dict[str, Dist]] = {
            (w[3], w[2]): {k: Dist() for k in ("edge", "gateway", "backend")} for w in self.windows}
        self.outside = 0
        self.unparsed = 0

    def add_line(self, line: str) -> None:
        parsed = parse_alb_line(line)
        if parsed is None:
            self.unparsed += 1
            return
        created, req, target, resp = parsed
        i = bisect.bisect_right(self.starts, created) - 1
        if i < 0 or created > self.windows[i][1]:
            self.outside += 1
            return
        parts = self.parts[(self.windows[i][3], self.windows[i][2])]
        parts["edge"].add(req + target + resp)
        parts["gateway"].add(req + resp)
        parts["backend"].add(target)

    def files_needed(self, keys: list[str]) -> list[str]:
        """Arquivos cujo intervalo de 5 minutos pode ter requisicoes de algum teste."""
        out = []
        for key in keys:
            m = _ALB_FILE_TIME.search(key)
            if not m or not key.endswith(".log.gz"):
                continue
            named = int(dt.datetime.strptime(m.group(1), "%Y%m%dT%H%M").replace(tzinfo=dt.timezone.utc)
                        .timestamp() * 1000)
            # Serve se algum teste cruza [horario - folga, horario + folga].
            i = bisect.bisect_right(self.starts, named + ALB_FILE_SLACK_MS) - 1
            if i >= 0 and max(w[1] for w in self.windows[: i + 1]) >= named - ALB_FILE_SLACK_MS:
                out.append(key)
        return out


def test_row(meta: dict, parts: dict[str, Dist]) -> dict:
    w = meta["wrk2"]
    p = w["percentiles_ms"]
    model = meta["target"]["model"]
    row = {"run_id": meta["run_id"], "window": meta.get("window", ""), "test_id": meta["test_id"], "model": model,
           "load": meta["load"], "rate": meta["rate"], "histogram_count": w.get("histogram_count"),
           "server_requests": parts["edge"].n,
           "coverage": parts["edge"].n / w["histogram_count"] if w.get("histogram_count") else None,
           "client_mean": w.get("mean_ms"), "client_p50": p["p50"], "client_p99": p["p99"]}
    for name in ("edge", "gateway", "backend", "platform", "code"):
        s = parts[name].stats() if name in parts else {k: None for k in STATS}
        for k in STATS:
            row[f"{name}_{k}"] = s[k]
    for k in STATS:
        client, edge = row[f"client_{k}"], row[f"edge_{k}"]
        row[f"network_{k}"] = client - edge if client is not None and edge is not None else None
    row["code_cpu_ms_pilot"] = CPU_MS.get(model, {}).get(meta["load"])
    return row


def aggregate(rows: list[dict]) -> list[dict]:
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in rows:
        groups[(r["model"], r["load"], r["rate"])].append(r)
    out = []
    for model in MODELS:
        for load in LOADS:
            for rate in sorted({k[2] for k in groups if k[0] == model and k[1] == load}):
                g = groups[(model, load, rate)]
                row = {"model": model, "load": load, "rate": rate, "n": len(g),
                       "coverage_min": min((r["coverage"] for r in g if r["coverage"] is not None), default=None)}
                for name in PARTS:
                    for k in STATS:
                        xs = [r[f"{name}_{k}"] for r in g if r[f"{name}_{k}"] is not None]
                        row[f"{name}_{k}"] = st.median(xs) if xs else None
                row["code_cpu_ms_pilot"] = g[0]["code_cpu_ms_pilot"]
                out.append(row)
    return out


def _ms(x: float | None) -> str:
    if x is None:
        return "-"
    return br(x, 1) if abs(x) >= 10 else br(x, 2)


def summary_lines(scenarios: list[dict], rows: list[dict], warnings: list[str], runs: list[str]) -> list[str]:
    lines = ["# Decomposicao da latencia\n",
             f"{len(runs)} janelas, {len(rows)} testes. Mediana das janelas, em ms. Media por requisicao: cliente = "
             "rede + entrada + alvo; na Lambda, alvo = plataforma + codigo. Nos conteineres o alvo junta plataforma "
             "e codigo; a CPU por requisicao do piloto de capacidade vai ao lado. A rede e a diferenca entre o cliente "
             "e o servidor no mesmo teste e inclui a espera que o wrk2 conta por omissao coordenada (nas pausas do "
             "Fargate, quase toda a \"rede\" do p99). ALB com resolucao de 1 ms; API Gateway em ms inteiros.\n"]
    for load in LOADS:
        lines += [f"## {load}: medias\n",
                  "| Modelo | Taxa | Cliente | Rede | Entrada | Alvo | Plataforma | Codigo | CPU do piloto | Cobertura |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        for s in (s for s in scenarios if s["load"] == load):
            lines.append(f"| {s['model']} | {s['rate']} | {_ms(s['client_mean'])} | {_ms(s['network_mean'])} | "
                         f"{_ms(s['gateway_mean'])} | {_ms(s['backend_mean'])} | {_ms(s['platform_mean'])} | "
                         f"{_ms(s['code_mean'])} | {_ms(s['code_cpu_ms_pilot'])} | "
                         f"{'-' if s['coverage_min'] is None else br(100 * s['coverage_min'], 1) + '%'} |")
        lines.append("")
        lines += [f"## {load}: p50 / p99 de cada trecho\n",
                  "| Modelo | Taxa | Cliente | Rede | Entrada | Alvo | Plataforma | Codigo |", "|---|---|---|---|---|---|---|---|"]
        for s in (s for s in scenarios if s["load"] == load):
            cells = [f"{_ms(s[f'{n}_p50'])} / {_ms(s[f'{n}_p99'])}"
                     for n in ("client", "network", "gateway", "backend", "platform", "code")]
            lines.append(f"| {s['model']} | {s['rate']} | " + " | ".join(cells) + " |")
        lines.append("")
    if warnings:
        lines.append("Avisos:\n" + "\n".join(f"- {w}" for w in warnings))
    return lines


def _write_csv(path: Path, rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf8") as f:
        if rows:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader()
            w.writerows(rows)


def write_outputs(out_dir: Path, rows: list[dict], scenarios: list[dict], warnings: list[str], runs: list[str],
                  alb_stats: dict) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(out_dir / "tests.csv", rows)
    _write_csv(out_dir / "scenarios.csv", scenarios)
    (out_dir / "parameters.json").write_text(json.dumps({
        "runs": runs, "tests": len(rows), "alb": alb_stats, "coverage_warn": COVERAGE_WARN, "warnings": warnings,
    }, indent=2, ensure_ascii=False), encoding="utf8")
    path = out_dir / "summary.md"
    path.write_text("\n".join(summary_lines(scenarios, rows, warnings, runs)) + "\n", encoding="utf8")
    return path


def _coverage_warnings(rows: list[dict]) -> list[str]:
    low, high = COVERAGE_WARN
    return [f"{r['run_id']}/{r['test_id']}: {r['server_requests']} requisicoes no servidor para "
            f"{r['histogram_count']} no histograma ({br(100 * r['coverage'], 1)}%)"
            for r in rows if r["coverage"] is not None and not low <= r["coverage"] <= high]


def decompose(cloud, runs: list[str], out_dir: Path, log=print) -> Path:
    bucket = cloud.results_bucket
    _ = cloud.s3  # cria o cliente antes das threads
    metas_keys = []
    keys_by_run = {}
    for run in runs:
        keys = set(cloud.list_keys(bucket, f"results/{run}/"))
        keys_by_run[run] = keys
        metas_keys += sorted(k for k in keys if k.endswith("/metadata.json"))
    with ThreadPoolExecutor(16) as pool:
        metas = list(pool.map(lambda k: cloud.get_json(bucket, k), metas_keys))
    folder = {(m["run_id"], m["test_id"]): k.rsplit("/", 1)[0] for m, k in zip(metas, metas_keys)}
    best, _ = latest_valid([(m,) for m in metas])
    chosen = [best[k][0] for k in sorted(best)]
    if not chosen:
        raise SystemExit("nenhum teste valido para a decomposicao")
    warnings: list[str] = []
    rows: list[dict] = []

    def lambda_test(meta):
        base = folder[(meta["run_id"], meta["test_id"])]
        keys = keys_by_run[meta["run_id"]]
        if f"{base}/access-logs.jsonl.gz" not in keys or f"{base}/lambda-reports.jsonl.gz" not in keys:
            return meta, None
        return meta, lambda_parts(meta, cloud.get_jsonl_gz(bucket, f"{base}/access-logs.jsonl.gz"),
                                  cloud.get_jsonl_gz(bucket, f"{base}/lambda-reports.jsonl.gz"))

    lambdas = [m for m in chosen if m["target"]["model"] in LAMBDA_MODELS]
    log(f"Lambda: {len(lambdas)} testes")
    with ThreadPoolExecutor(8) as pool:
        for meta, parts in pool.map(lambda_test, lambdas):
            if parts is None:
                warnings.append(f"{meta['run_id']}/{meta['test_id']}: sem access log ou platform.report; rode bench collect")
                continue
            rows.append(test_row(meta, parts))

    alb_stats = {}
    for model in CONTAINER_MODELS:
        metas_m = [m for m in chosen if m["target"]["model"] == model]
        if not metas_m:
            continue
        index = AlbIndex(metas_m)
        files = index.files_needed(cloud.list_keys(bucket, f"{ALB_PREFIX}/{model}/"))
        log(f"{model}: {len(metas_m)} testes, {len(files)} arquivos do ALB")

        def fetch(key):
            body = cloud.s3.get_object(Bucket=bucket, Key=key)["Body"].read()
            return gzip.decompress(body).decode("utf8")

        with ThreadPoolExecutor(16) as pool:
            for text in pool.map(fetch, files):
                for line in text.splitlines():
                    if line:
                        index.add_line(line)
        alb_stats[model] = {"files": len(files), "outside_tests": index.outside, "unparsed_or_no_target": index.unparsed}
        for meta in metas_m:
            rows.append(test_row(meta, index.parts[(meta["run_id"], meta["test_id"])]))

    warnings += _coverage_warnings(rows)
    rows.sort(key=lambda r: (r["run_id"], r["test_id"]))
    return write_outputs(out_dir, rows, aggregate(rows), warnings, runs, alb_stats)
