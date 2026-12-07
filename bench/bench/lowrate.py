"""Analise do cenario de baixa taxa (bench lowrate): chance de cold start em funcao do tempo parado.

A sonda (stack lowrate) grava um JSON por requisicao no proprio log. Cada alvo so recebe as requisicoes da
sonda, entao o platform.report da funcao alvo e ligado a cada requisicao pelo horario (o unico report entre o
envio e o fim da resposta). Cada requisicao vira uma de tres classes:

- fria: o report tem initDurationMs e o tempo no servidor e pelo menos essa inicializacao, ou seja, ela ficou no
  caminho da requisicao;
- ambiente novo sem init no caminho: primeira requisicao do ambiente (x-cold-start) cujo report nao tem
  inicializacao, ou tem uma maior que o tempo no servidor. Nos dois casos o ambiente ja estava pronto quando a
  requisicao chegou, e ela nao esperou pela inicializacao;
- quente: ambiente que ja tinha atendido.

Por alvo: as tres contagens, as proporcoes com intervalo de Wilson de 95%, e as medianas de latencia da fria e
da quente. O conjunto ligado vai para results/lowrate/<rotulo>/probes.jsonl.gz no bucket de resultados. Com a
stack ja apagada, `--saved <rotulo>` refaz a classificacao a partir desse arquivo, sem altera-lo, e grava o
resultado ao lado, em probes-reclassificadas.jsonl.gz.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import math
import statistics
from pathlib import Path

from .collect import REPORT_PATTERN, parse_reports

STACK = "lowrate"
TAIL_MS = 10_000


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float | None, float | None]:
    """Intervalo de Wilson para k sucessos em n (o indicado para proporcoes, inclusive perto de 0 e 1)."""
    if n == 0:
        return None, None
    p = k / n
    den = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, centre - half), min(1.0, centre + half)


def parse_probe(message: str) -> dict | None:
    """Linha do log da sonda (formato texto da Lambda: data, requestId, nivel e o JSON)."""
    i = message.find("{")
    if i < 0:
        return None
    try:
        rec = json.loads(message[i:])
    except json.JSONDecodeError:
        return None
    return rec if rec.get("kind") == "lowrate-probe" else None


def _ms(iso: str) -> int:
    return int(dt.datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp() * 1000)


def classify(probe: dict, init: float | None) -> str:
    """Classe da requisicao, dada a inicializacao do report ligado a ela."""
    if probe.get("status") != 200:
        return "erro"
    server = probe.get("server_ms")
    if init and (server is None or server >= init):
        return "fria"
    if init or (probe.get("headers") or {}).get("x-cold-start") == "true":
        return "ambiente novo sem init no caminho"
    return "quente"


def link(probes: list[dict], reports: list[dict]) -> list[dict]:
    """Liga cada requisicao ao report da funcao alvo que comeca depois do envio e cai ate o fim da resposta."""
    reports = sorted(reports, key=lambda r: r["timestamp_ms"] or 0)
    used: set[str] = set()
    out = []
    for p in sorted(probes, key=lambda p: p["sent"]):
        start = _ms(p["sent"])
        end = start + int(p.get("total_ms") or 0) + TAIL_MS
        match = next((r for r in reports if r["requestId"] not in used and start <= (r["timestamp_ms"] or 0) <= end), None)
        if match:
            used.add(match["requestId"])
        init = match.get("initDurationMs") if match else None
        out.append({**p, "report_request_id": match["requestId"] if match else None, "init_duration_ms": init,
                    "billed_ms": match.get("billedDurationMs") if match else None, "class": classify(p, init)})
    return out


def summarize(target: str, interval: int, rows: list[dict]) -> dict:
    ok = [r for r in rows if r["class"] != "erro"]
    n = len(ok)
    cold = [r for r in ok if r["class"] == "fria"]
    new_env = [r for r in ok if r["class"] != "quente"]
    warm = [r for r in ok if r["class"] == "quente"]
    med = lambda xs: statistics.median(xs) if xs else None
    lo, hi = wilson(len(cold), n)
    lo2, hi2 = wilson(len(new_env), n)
    return {
        "target": target, "interval_min": interval, "probes": len(rows), "errors": len(rows) - n,
        "cold_in_path": len(cold), "cold_in_path_frac": len(cold) / n if n else None,
        "cold_in_path_ci_low": lo, "cold_in_path_ci_high": hi,
        "new_env": len(new_env), "new_env_frac": len(new_env) / n if n else None,
        "new_env_ci_low": lo2, "new_env_ci_high": hi2,
        "warm": len(warm),
        "init_ms_median": med([r["init_duration_ms"] for r in cold]),
        "total_ms_median_cold": med([r["total_ms"] for r in cold]),
        "total_ms_median_warm": med([r["total_ms"] for r in warm]),
        "server_ms_median_cold": med([r["server_ms"] for r in cold if r.get("server_ms") is not None]),
        "server_ms_median_warm": med([r["server_ms"] for r in warm if r.get("server_ms") is not None]),
    }


def _pct(x):
    return "-" if x is None else f"{100 * x:.1f}%".replace(".", ",")


def _num(x, d=0):
    return "-" if x is None else f"{x:.{d}f}".replace(".", ",")


def analyze(cloud, out_dir: Path, label: str | None = None, log=print) -> str:
    out = cloud.outputs(STACK)
    start, end = _ms(out["StartDate"]), _ms(out["EndDate"])
    now = int(dt.datetime.now(dt.timezone.utc).timestamp() * 1000)
    end = min(end, now)
    probes = [p for e in cloud.filter_logs(out["ProberLogGroup"], start - 60_000, end + TAIL_MS)
              if (p := parse_probe(e.get("message", "")))]
    log(f"{len(probes)} requisicoes da sonda entre {out['StartDate']} e o fim")
    targets = [(t.split(":")[0], int(t.split(":")[1])) for t in out["Targets"].split(",")]
    linked, rows = [], []
    for name, interval in targets:
        fn = out[f"Function{name}"]
        group = cloud.function_info(fn)["log_group"]
        reports = parse_reports(cloud.filter_logs(group, start - 60_000, end + TAIL_MS, REPORT_PATTERN))
        mine = link([p for p in probes if p.get("target") == name], reports)
        linked += mine
        s = summarize(name, interval, mine)
        rows.append(s)
        log(f"{name}: {s['probes']} requisicoes, {s['cold_in_path']} frias, {s['new_env']} em ambiente novo")

    label = label or dt.datetime.fromtimestamp(start / 1000, dt.timezone.utc).strftime("%Y-%m-%d-%H%M")
    cloud.put_jsonl_gz(cloud.results_bucket, f"results/lowrate/{label}/probes.jsonl.gz", linked)
    return _write_summary(out_dir, rows, out["StartDate"], out["EndDate"], label)


def reclassify(rows: list[dict]) -> list[dict]:
    """Aplica a classificacao aos dados ja ligados, sem mudar nenhum outro campo."""
    return [{**r, "class": classify(r, r.get("init_duration_ms"))} for r in rows]


def reanalyze(cloud, out_dir: Path, label: str, log=print) -> str:
    """Refaz o resumo a partir de results/lowrate/<rotulo>/probes.jsonl.gz, que continua como estava."""
    bucket = cloud.results_bucket
    linked = reclassify(cloud.get_jsonl_gz(bucket, f"results/lowrate/{label}/probes.jsonl.gz"))
    rows = []
    for name in dict.fromkeys(r["target"] for r in linked):
        mine = [r for r in linked if r["target"] == name]
        s = summarize(name, mine[0]["interval_min"], mine)
        rows.append(s)
        log(f"{name}: {s['probes']} requisicoes, {s['cold_in_path']} frias, {s['new_env']} em ambiente novo")
    cloud.put_jsonl_gz(bucket, f"results/lowrate/{label}/probes-reclassificadas.jsonl.gz", linked)
    sent = [r["sent"] for r in linked]
    return _write_summary(out_dir, rows, min(sent), max(sent), label)


def _write_summary(out_dir: Path, rows: list[dict], first: str, last: str, label: str) -> str:
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "summary.csv", "w", newline="", encoding="utf8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    md = ["# Baixa taxa", "", f"Sonda de {first} a {last}; dados em results/lowrate/{label}/.", "",
          "| Alvo | Intervalo | Requisicoes | Fria (init no caminho) | IC 95% | Ambiente novo | Init (ms) | Total fria / quente (ms) |",
          "|---|---|---|---|---|---|---|---|"]
    for s in rows:
        md.append(f"| {s['target']} | {s['interval_min']} min | {s['probes']} | {_pct(s['cold_in_path_frac'])} | "
                  f"{_pct(s['cold_in_path_ci_low'])} a {_pct(s['cold_in_path_ci_high'])} | {_pct(s['new_env_frac'])} | "
                  f"{_num(s['init_ms_median'])} | {_num(s['total_ms_median_cold'])} / {_num(s['total_ms_median_warm'])} |")
    text = "\n".join(md) + "\n"
    (out_dir / "summary.md").write_text(text, encoding="utf8")
    return text
