"""Analise de latencia da bateria (bench latency): percentis por cenario, comparacao entre modelos e horario.

A unidade de analise e o teste: cada combinacao de modelo, carga e taxa tem
um valor por janela (a ultima tentativa valida da janela).
- Resumo: mediana entre as janelas de cada percentil do wrk2 (p50, p90, p95 e p99), com o intervalo exato por
  estatistica de ordem (do 2o ao 9o valor com 10 janelas, 97,9%) e o intervalo bootstrap de 95% (10.000
  reamostras, semente fixa). O p99,9 e o maximo so descrevem: nas taxas baixas ha poucas amostras acima deles.
- Comparacao entre modelos: Mann-Whitney bilateral nos valores de p50, p95 e p99 de cada par de modelos em cada
  cenario, exato quando nao ha empates (com empates, aproximacao normal com correcao de empates e de continuidade),
  com o delta de Cliff ao lado e a correcao de Holm na familia inteira (cenarios x pares x percentis).
- Horario: Kruskal-Wallis entre manha, tarde e noite no p50 e no p99, com p-valor exato por permutacao (todas as
  formas de repartir as janelas nos periodos com os mesmos tamanhos) e Holm na familia. Com 3 ou 4 valores por
  periodo, e indicacao, nao prova.
- Distribuicao completa: os espectros do HdrHistogram de todas as janelas somados, lidos em pontos fixos de
  percentil, para a curva de percentis em escala logaritmica.
- Picos: testes com p99 ou maximo acima de 500 ms, que ficam nos dados.

So biblioteca padrao. Saidas em results/analysis/latencia/: tests.csv, scenarios.csv, comparisons.csv,
periods.csv, spectra.csv, peaks.csv, exclusions.csv, parameters.json e summary.md. Nada e gravado na AWS.
"""

from __future__ import annotations

import csv
import itertools
import json
import math
import random
import statistics as st
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path

from .cost_model import LOADS, MODELS, median_interval
from .memory_pilot import br
from .wrk2 import parse as parse_wrk2

PERCENTILES = ("p50", "p90", "p95", "p99")
DESCRIPTIVE = ("p99.9", "max")
COMPARED = ("p50", "p95", "p99")
PERIOD_PERCENTILES = ("p50", "p99")
PERIODS = ("manha", "tarde", "noite")
PEAK_MS = 500.0
ALPHA = 0.05
BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_LEVEL = 0.95
SEED = 20261115
# Pontos da curva de percentis; os da cauda so valem quando a soma dos espectros tem amostras para eles.
CURVE_POINTS = (0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.97, 0.98, 0.99, 0.995, 0.997, 0.998,
                0.999, 0.9995, 0.9999, 0.99999, 1.0)
# Limites do delta de Cliff de Romano et al. (2006): desprezivel, pequeno, medio, grande.
CLIFF_LIMITS = ((0.147, "desprezivel"), (0.33, "pequeno"), (0.474, "medio"))


@dataclass
class Row:
    """Um teste usado: o valor de uma janela num cenario."""

    run_id: str
    window: str
    test_id: str
    model: str
    load: str
    rate: int
    attempt: int
    requests: int | None
    errors: int | None
    p50: float
    p90: float
    p95: float
    p99: float
    p999: float | None
    max_ms: float | None
    mean_ms: float | None
    cold_starts: int | None
    spillover: float | None

    def value(self, percentile: str) -> float | None:
        return {"p99.9": self.p999, "max": self.max_ms}.get(percentile, getattr(self, percentile, None))


# ---------------------------------------------------------------- estatistica


def bootstrap_median(values: list[float], rng: random.Random, resamples: int = BOOTSTRAP_RESAMPLES,
                     level: float = BOOTSTRAP_LEVEL) -> tuple[float, float]:
    """Intervalo bootstrap da mediana pelo metodo dos percentis."""
    n = len(values)
    medians = sorted(st.median(rng.choices(values, k=n)) for _ in range(resamples))
    return _quantile(medians, (1 - level) / 2), _quantile(medians, (1 + level) / 2)


def _quantile(xs: list[float], q: float) -> float:
    pos = q * (len(xs) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def _ranks(values: list[float]) -> tuple[list[float], list[int]]:
    """Postos medios (empates recebem a media) e o tamanho de cada grupo de empates."""
    order = sorted(range(len(values)), key=values.__getitem__)
    ranks = [0.0] * len(values)
    ties = []
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        ties.append(j - i + 1)
        i = j + 1
    return ranks, ties


@lru_cache(maxsize=None)
def _u_counts(m: int, n: int) -> tuple[int, ...]:
    """Quantas ordenacoes de m + n valores distintos dao cada U (pares em que o primeiro grupo e maior)."""
    if m == 0 or n == 0:
        return (1,)
    out = [0] * (m * n + 1)
    for u, c in enumerate(_u_counts(m - 1, n)):  # o maior valor e do primeiro grupo: vence os n do segundo
        out[u + n] += c
    for u, c in enumerate(_u_counts(m, n - 1)):
        out[u] += c
    return tuple(out)


def mann_whitney(x: list[float], y: list[float]) -> tuple[float, float, bool]:
    """(U de x, p-valor bilateral, exato?)."""
    m, n = len(x), len(y)
    ranks, ties = _ranks(list(x) + list(y))
    u1 = sum(ranks[:m]) - m * (m + 1) / 2
    if all(t == 1 for t in ties):
        counts = _u_counts(m, n)
        tail = sum(counts[: int(round(min(u1, m * n - u1))) + 1])
        return u1, min(1.0, 2 * tail / math.comb(m + n, m)), True
    total = m + n
    tie_term = sum(t ** 3 - t for t in ties)
    var = m * n / 12 * ((total + 1) - tie_term / (total * (total - 1)))
    if var <= 0:
        return u1, 1.0, False
    z = max(0.0, abs(u1 - m * n / 2) - 0.5) / math.sqrt(var)
    return u1, math.erfc(z / math.sqrt(2)), False


def cliff_delta(x: list[float], y: list[float]) -> float:
    """P(x > y) - P(x < y): positivo quando x tende a ser maior (mais lento)."""
    gt = sum(1 for a in x for b in y if a > b)
    lt = sum(1 for a in x for b in y if a < b)
    return (gt - lt) / (len(x) * len(y))


def cliff_magnitude(d: float) -> str:
    for limit, label in CLIFF_LIMITS:
        if abs(d) < limit:
            return label
    return "grande"


def holm(pvalues: list[float]) -> list[float]:
    """p-valores ajustados por Holm, na ordem de entrada."""
    m = len(pvalues)
    order = sorted(range(m), key=pvalues.__getitem__)
    adjusted = [0.0] * m
    running = 0.0
    for i, idx in enumerate(order):
        running = max(running, min(1.0, (m - i) * pvalues[idx]))
        adjusted[idx] = running
    return adjusted


def kruskal_exact(groups: list[list[float]]) -> tuple[float, float]:
    """(H com correcao de empates, p-valor exato por permutacao sobre todas as reparticoes com os mesmos tamanhos)."""
    groups = [g for g in groups if g]
    values = [v for g in groups for v in g]
    sizes = [len(g) for g in groups]
    n = len(values)
    ranks, ties = _ranks(values)
    correction = 1 - sum(t ** 3 - t for t in ties) / (n ** 3 - n) if n > 1 else 0.0
    if len(groups) < 2 or correction <= 0:
        return 0.0, 1.0

    def stat(parts: list[list[int]]) -> float:
        return sum(sum(ranks[i] for i in p) ** 2 / len(p) for p in parts)

    bounds = list(itertools.accumulate(sizes))
    observed = stat([list(range(b - s, b)) for b, s in zip(bounds, sizes)])
    h = (12 / (n * (n + 1)) * observed - 3 * (n + 1)) / correction
    hits = total = 0
    for parts in _partitions(list(range(n)), sizes):
        total += 1
        if stat(parts) >= observed - 1e-9:
            hits += 1
    return h, hits / total


def _partitions(items: list[int], sizes: list[int]):
    if len(sizes) == 1:
        yield [items]
        return
    for first in itertools.combinations(items, sizes[0]):
        chosen = set(first)
        rest = [i for i in items if i not in chosen]
        for tail in _partitions(rest, sizes[1:]):
            yield [list(first), *tail]


def merge_spectra(spectra: list[list[tuple[float, float, int]]]) -> list[tuple[float, int]]:
    """Soma espectros do wrk2: cada linha (valor, percentil, contagem acumulada) vira as amostras ate aquele valor."""
    counts: Counter = Counter()
    for spectrum in spectra:
        previous = 0
        for value, _, total in spectrum:
            if total > previous:
                counts[value] += total - previous
                previous = total
    return sorted(counts.items())


def curve(merged: list[tuple[float, int]], points: tuple[float, ...] = CURVE_POINTS) -> list[tuple[float, float]]:
    """Valor em cada ponto de percentil: o menor valor cuja fracao acumulada alcanca o ponto."""
    total = sum(c for _, c in merged)
    out = []
    for q in points:
        cumulative = 0
        for value, c in merged:
            cumulative += c
            if cumulative >= q * total - 1e-9:
                out.append((q, value))
                break
    return out


# ---------------------------------------------------------------- dados


def _metric(cw: dict | None, prefix: str) -> dict | None:
    for key, value in ((cw or {}).get("summary") or {}).items():
        if key.startswith(prefix):
            return value
    return None


def _period(window: str) -> str | None:
    return next((p for p in PERIODS if p in (window or "")), None)


def latest_valid(tests: list[tuple]) -> tuple[dict[tuple, tuple], dict[tuple, list]]:
    """Por (execucao, modelo, carga, taxa): a ultima tentativa valida e todas as tentativas vistas.

    Cada item de tests comeca pelos metadados do teste; o resto vai junto sem ser lido.
    """
    best: dict[tuple, tuple] = {}
    seen: dict[tuple, list] = defaultdict(list)
    for test in tests:
        meta = test[0]
        model = (meta.get("target") or {}).get("model")
        if model not in MODELS or "measure" not in meta or meta.get("ensaio"):
            continue
        key = (meta["run_id"], model, meta["load"], meta["rate"])
        seen[key].append(test)
        if meta.get("valid") and "wrk2" in meta and (key not in best or meta.get("attempt", 0) >
                                                      best[key][0].get("attempt", 0)):
            best[key] = test
    return best, seen


def rows_from_tests(tests: list[tuple[dict, dict | None, dict | None, str | None]]):
    """Uma linha por cenario e janela (ultima tentativa valida), os espectros, os avisos e as tentativas fora."""
    best, seen = latest_valid(tests)
    warnings = [f"{k[0]}: {k[1]} {k[2]} {k[3]} req/s sem teste valido" for k in sorted(set(seen) - set(best))]
    exclusions = []
    for key in sorted(seen):
        for meta, *_ in seen[key]:
            if key in best and meta is best[key][0]:
                continue
            exclusions.append({"run_id": meta["run_id"], "test_id": meta["test_id"], "model": key[1], "load": key[2],
                               "rate": key[3], "attempt": meta.get("attempt", 0), "valid": bool(meta.get("valid")),
                               "reason": "; ".join(meta.get("problems") or []) or "substituida por outra tentativa"})
    rows, spectra = [], defaultdict(list)
    for key in sorted(best):
        meta, coll, cw, text = best[key]
        w = meta["wrk2"]
        p = w["percentiles_ms"]
        spill = None
        if key[1] == "lambda-pc":
            s = _metric(cw, "lambda-alias:ProvisionedConcurrencySpilloverInvocations:Sum")
            spill = s.get("sum") if s else None
        rows.append(Row(run_id=meta["run_id"], window=meta.get("window", ""), test_id=meta["test_id"], model=key[1],
                        load=key[2], rate=key[3], attempt=meta.get("attempt", 0), requests=w.get("requests"),
                        errors=w.get("errors"), p50=p["p50"], p90=p["p90"], p95=p["p95"], p99=p["p99"],
                        p999=p.get("p99.9"), max_ms=p.get("max"), mean_ms=w.get("mean_ms"),
                        cold_starts=(coll or {}).get("cold_starts") if key[1].startswith("lambda") else None,
                        spillover=spill))
        if text is None:
            warnings.append(f"{meta['run_id']}/{meta['test_id']}: sem wrk2.txt; fica fora da curva de percentis")
            continue
        try:
            spectra[key[1:]].append(parse_wrk2(text).spectrum)
        except ValueError as e:
            warnings.append(f"{meta['run_id']}/{meta['test_id']}: espectro ilegivel ({e})")
    return rows, dict(spectra), warnings, exclusions


def _groups(rows: list[Row]) -> dict[tuple, list[Row]]:
    groups: dict[tuple, list[Row]] = defaultdict(list)
    for r in rows:
        groups[(r.model, r.load, r.rate)].append(r)
    return groups


def _scenario_keys(groups: dict) -> list[tuple]:
    return [(m, l, r) for m in MODELS for l in LOADS for r in sorted({k[2] for k in groups if k[1] == l})
            if (m, l, r) in groups]


def aggregate(rows: list[Row], resamples: int = BOOTSTRAP_RESAMPLES, seed: int = SEED) -> list[dict]:
    """Uma linha por cenario e percentil."""
    groups = _groups(rows)
    out = []
    for model, load, rate in _scenario_keys(groups):
        g = groups[(model, load, rate)]
        colds = [r.cold_starts for r in g if r.cold_starts is not None]
        spills = [r.spillover for r in g if r.spillover is not None]
        for pct in PERCENTILES + DESCRIPTIVE:
            xs = [v for v in (r.value(pct) for r in g) if v is not None]
            if not xs:
                continue
            row = {"model": model, "load": load, "rate": rate, "percentile": pct, "n": len(xs),
                   "median_ms": st.median(xs), "low_ms": None, "high_ms": None, "coverage": None,
                   "boot_low_ms": None, "boot_high_ms": None, "min_ms": min(xs), "max_ms": max(xs),
                   "cv": st.stdev(xs) / st.mean(xs) if len(xs) > 1 and st.mean(xs) else None,
                   "cold_starts_total": sum(colds) if colds else None,
                   "spillover_total": sum(spills) if spills else None}
            if pct in PERCENTILES and len(xs) > 1:
                row["low_ms"], row["high_ms"], row["coverage"] = median_interval(xs)
                rng = random.Random(f"{seed}/{model}/{load}/{rate}/{pct}")
                row["boot_low_ms"], row["boot_high_ms"] = bootstrap_median(xs, rng, resamples)
            out.append(row)
    return out


def compare(rows: list[Row]) -> list[dict]:
    """Mann-Whitney e delta de Cliff entre cada par de modelos, por cenario e percentil, com Holm na familia."""
    groups = _groups(rows)
    out = []
    for load in LOADS:
        for rate in sorted({k[2] for k in groups if k[1] == load}):
            for pct in COMPARED:
                for a, b in itertools.combinations(MODELS, 2):
                    if (a, load, rate) not in groups or (b, load, rate) not in groups:
                        continue
                    x = [r.value(pct) for r in groups[(a, load, rate)]]
                    y = [r.value(pct) for r in groups[(b, load, rate)]]
                    u, p, exact = mann_whitney(x, y)
                    d = cliff_delta(x, y)
                    out.append({"load": load, "rate": rate, "percentile": pct, "model_a": a, "model_b": b,
                                "n_a": len(x), "n_b": len(y), "median_a_ms": st.median(x), "median_b_ms": st.median(y),
                                "ratio_a_b": st.median(x) / st.median(y) if st.median(y) else None, "u": u, "p": p,
                                "exact": exact, "p_holm": None, "cliff_delta": d, "magnitude": cliff_magnitude(d)})
    for row, adj in zip(out, holm([r["p"] for r in out])):
        row["p_holm"] = adj
        row["significant"] = adj < ALPHA
        row["faster"] = (row["model_a"] if row["median_a_ms"] < row["median_b_ms"] else row["model_b"]) \
            if row["significant"] else ""
    return out


def periods(rows: list[Row]) -> list[dict]:
    """Kruskal-Wallis exato entre manha, tarde e noite, por cenario, no p50 e no p99, com Holm na familia."""
    groups = _groups(rows)
    out = []
    for model, load, rate in _scenario_keys(groups):
        g = groups[(model, load, rate)]
        for pct in PERIOD_PERCENTILES:
            by = {p: [r.value(pct) for r in g if _period(r.window) == p] for p in PERIODS}
            if sum(1 for v in by.values() if v) < 2:
                continue
            h, p = kruskal_exact([by[k] for k in PERIODS])
            row = {"model": model, "load": load, "rate": rate, "percentile": pct}
            for k in PERIODS:
                row[f"n_{k}"] = len(by[k])
                row[f"median_{k}_ms"] = st.median(by[k]) if by[k] else None
            row.update({"h": h, "p": p, "p_holm": None})
            out.append(row)
    for row, adj in zip(out, holm([r["p"] for r in out])):
        row["p_holm"] = adj
        row["significant"] = adj < ALPHA
    return out


def spectra_table(spectra: dict[tuple, list]) -> list[dict]:
    out = []
    for model in MODELS:
        for key in sorted(k for k in spectra if k[0] == model):
            merged = merge_spectra(spectra[key])
            total = sum(c for _, c in merged)
            for q, value in curve(merged):
                out.append({"model": key[0], "load": key[1], "rate": key[2], "percentile": q,
                            "one_over_one_minus_p": None if q >= 1 else 1 / (1 - q), "value_ms": value,
                            "samples": total, "tests": len(spectra[key]),
                            "samples_above": round(total * (1 - q), 1)})
    return out


def peaks(rows: list[Row], limit_ms: float = PEAK_MS) -> list[dict]:
    out = []
    for model in MODELS:
        for load in LOADS:
            g = [r for r in rows if r.model == model and r.load == load]
            if not g:
                continue
            p99 = [r for r in g if r.p99 > limit_ms]
            mx = [r for r in g if (r.max_ms or 0) > limit_ms]
            out.append({"model": model, "load": load, "tests": len(g), "p99_above": len(p99), "max_above": len(mx),
                        "p99_above_tests": " ".join(f"{r.run_id.split('/')[-1]}/{r.rate}" for r in p99)})
    return out


# ---------------------------------------------------------------- saidas


def _write_csv(path: Path, rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf8") as f:
        if not rows:
            return
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def _ms(x: float | None) -> str:
    if x is None:
        return "-"
    return br(x, 1) if x >= 10 else br(x, 2)


def summary_lines(rows, scenarios, comparisons, period_rows, peak_rows, exclusions, warnings, runs) -> list[str]:
    med = {(s["model"], s["load"], s["rate"], s["percentile"]): s for s in scenarios}
    rates = sorted({r.rate for r in rows})
    lines = ["# Latencia da bateria\n",
             f"{len(runs)} janelas, {len(rows)} testes usados (ultima tentativa valida de cada cenario em cada "
             f"janela), {len(exclusions)} tentativas fora. Latencia do cliente (wrk2), em ms.\n"]
    for load in LOADS:
        lines += [f"## {load}: mediana entre janelas, p50 / p99 [intervalo exato do p99]\n",
                  "| Taxa | " + " | ".join(MODELS) + " |", "|---" * (len(MODELS) + 1) + "|"]
        for rate in rates:
            cells = []
            for m in MODELS:
                a, b = med.get((m, load, rate, "p50")), med.get((m, load, rate, "p99"))
                cells.append("-" if not a or not b else
                             f"{_ms(a['median_ms'])} / {_ms(b['median_ms'])} [{_ms(b['low_ms'])}-{_ms(b['high_ms'])}]")
            lines.append(f"| {rate} | " + " | ".join(cells) + " |")
        lines.append("")
    lines += ["## Comparacoes entre modelos (Mann-Whitney, Holm, 5%)\n",
              f"{sum(c['significant'] for c in comparisons)} de {len(comparisons)} comparacoes com diferenca. "
              "Cenarios em que cada modelo do par foi mais rapido:\n",
              "| Par | Percentil | Primeiro mais rapido | Segundo mais rapido | Sem diferenca | Delta de Cliff grande |",
              "|---|---|---|---|---|---|"]
    for a, b in itertools.combinations(MODELS, 2):
        for pct in COMPARED:
            g = [c for c in comparisons if c["model_a"] == a and c["model_b"] == b and c["percentile"] == pct]
            if g:
                lines.append(f"| {a} x {b} | {pct} | {sum(c['faster'] == a for c in g)} | "
                             f"{sum(c['faster'] == b for c in g)} | {sum(not c['significant'] for c in g)} | "
                             f"{sum(c['magnitude'] == 'grande' for c in g)} |")
    lines += ["", "## Horario (Kruskal-Wallis exato entre manha, tarde e noite)\n",
              f"{sum(p['p'] < ALPHA for p in period_rows)} de {len(period_rows)} testes com p < 0,05 sem correcao; "
              f"{sum(p['significant'] for p in period_rows)} depois de Holm. Indicacao, nao prova.\n"]
    sig = sorted((p for p in period_rows if p["p"] < ALPHA), key=lambda p: p["p"])
    if sig:
        lines += ["| Modelo | Carga | Taxa | Percentil | Manha | Tarde | Noite | p | p (Holm) |",
                  "|---|---|---|---|---|---|---|---|---|"]
        lines += [f"| {p['model']} | {p['load']} | {p['rate']} | {p['percentile']} | {_ms(p['median_manha_ms'])} | "
                  f"{_ms(p['median_tarde_ms'])} | {_ms(p['median_noite_ms'])} | {br(p['p'], 4)} | "
                  f"{br(p['p_holm'], 3)} |" for p in sig]
        lines.append("")
    lines += [f"## Picos (testes acima de {br(PEAK_MS, 0)} ms)\n", "| Modelo | Carga | Testes | p99 acima | Maximo acima |",
              "|---|---|---|---|---|"]
    lines += [f"| {p['model']} | {p['load']} | {p['tests']} | {p['p99_above']} | {p['max_above']} |" for p in peak_rows]
    lines += ["", "## Variacao entre janelas (coeficiente de variacao)\n",
              "| Modelo | Percentil | Mediana | Maximo | Cenario do maximo |", "|---|---|---|---|---|"]
    for m in MODELS:
        for pct in ("p50", "p99"):
            g = [s for s in scenarios if s["model"] == m and s["percentile"] == pct and s["cv"] is not None]
            if g:
                top = max(g, key=lambda s: s["cv"])
                lines.append(f"| {m} | {pct} | {br(st.median(s['cv'] for s in g), 3)} | {br(top['cv'], 3)} | "
                             f"{top['load']} {top['rate']} |")
    if warnings:
        lines.append("\nAvisos:\n" + "\n".join(f"- {w}" for w in warnings))
    return lines


def write_outputs(out_dir: Path, rows, scenarios, comparisons, period_rows, spectra_rows, peak_rows, exclusions,
                  warnings, runs, resamples) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(out_dir / "tests.csv", [asdict(r) for r in rows])
    _write_csv(out_dir / "scenarios.csv", scenarios)
    _write_csv(out_dir / "comparisons.csv", comparisons)
    _write_csv(out_dir / "periods.csv", period_rows)
    _write_csv(out_dir / "spectra.csv", spectra_rows)
    _write_csv(out_dir / "peaks.csv", peak_rows)
    _write_csv(out_dir / "exclusions.csv", exclusions)
    (out_dir / "parameters.json").write_text(json.dumps({
        "runs": runs, "tests": len(rows), "excluded_attempts": len(exclusions), "percentiles": PERCENTILES,
        "compared": COMPARED, "period_percentiles": PERIOD_PERCENTILES, "alpha": ALPHA,
        "bootstrap": {"resamples": resamples, "level": BOOTSTRAP_LEVEL, "seed": SEED}, "peak_ms": PEAK_MS,
        "cliff_limits": CLIFF_LIMITS, "warnings": warnings,
    }, indent=2, ensure_ascii=False), encoding="utf8")
    path = out_dir / "summary.md"
    path.write_text("\n".join(summary_lines(rows, scenarios, comparisons, period_rows, peak_rows, exclusions,
                                            warnings, runs)) + "\n", encoding="utf8")
    return path


def load_tests(cloud, runs: list[str]) -> list[tuple[dict, dict | None, dict | None, str | None]]:
    bucket = cloud.results_bucket
    _ = cloud.s3  # cria o cliente antes das threads
    items = []
    for run in runs:
        keys = set(cloud.list_keys(bucket, f"results/{run}/"))
        for key in sorted(k for k in keys if k.endswith("/metadata.json")):
            folder = key.rsplit("/", 1)[0]
            items.append((key, *(f"{folder}/{n}" if f"{folder}/{n}" in keys else None
                                 for n in ("collect.json", "cloudwatch-metrics.json", "wrk2.txt"))))

    def fetch(item):
        meta, coll, cw, text = item
        return (cloud.get_json(bucket, meta), cloud.get_json(bucket, coll) if coll else None,
                cloud.get_json(bucket, cw) if cw else None, cloud.get_text(bucket, text) if text else None)

    with ThreadPoolExecutor(16) as pool:
        return list(pool.map(fetch, items))


def analyze(tests: list, runs: list[str], out_dir: Path, resamples: int = BOOTSTRAP_RESAMPLES) -> Path:
    rows, spectra, warnings, exclusions = rows_from_tests(tests)
    if not rows:
        raise SystemExit("nenhum teste valido para a analise de latencia")
    return write_outputs(out_dir, rows, aggregate(rows, resamples), compare(rows), periods(rows),
                         spectra_table(spectra), peaks(rows), exclusions, warnings, runs, resamples)
