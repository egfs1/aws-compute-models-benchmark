"""Analise do piloto de memoria: custo por milhao, p95 e a escolha da memoria das baterias.

Criterio fixado em 3/11/2026, antes de qualquer dado:
1. Para cada memoria e cenario, custo por milhao de requisicoes (duracao cobrada, requisicao e API
   Gateway) e p95, ambos pela mediana das repeticoes (uma por janela).
2. Vence a memoria de menor custo medio nos cenarios entre as que tem p95 abaixo do limite (100 ms)
   em todos eles.
3. Se nenhuma cumprir o limite em todos, vence a que cumprir em mais cenarios e, no empate, a mais barata.
4. A escolha e refeita com limites de 50 e 200 ms (sensibilidade).

Cenario sem nenhuma repeticao valida conta como fora do limite (conservador) e aparece no resumo.
So biblioteca padrao: as tabelas saem em CSV e a figura em SVG.
"""

from __future__ import annotations

import csv
import json
import math
import statistics
from dataclasses import asdict, dataclass
from pathlib import Path

from .pricing import price

CRITERION_MS = 100.0


def br(x: float, digits: int = 2) -> str:
    """Numero com virgula decimal, como no texto da monografia."""
    return f"{x:.{digits}f}".replace(".", ",")
SENSITIVITY_MS = (50.0, 100.0, 200.0)


def lambda_cost_per_million(snapshot: dict, billed_ms_mean: float, memory_mb: int) -> dict:
    """Custo de um milhao de requisicoes com a duracao cobrada media medida (preco da primeira faixa)."""
    gb = memory_mb / 1024
    compute = billed_ms_mean / 1000 * gb * price(snapshot, "lambda.gb_second") * 1e6
    request = price(snapshot, "lambda.request") * 1e6
    api = price(snapshot, "apigw.http_request") * 1e6
    return {"compute": compute, "request": request, "api": api, "total": compute + request + api}


@dataclass
class Row:
    """Uma repeticao de um cenario numa memoria (um teste valido de uma janela)."""

    run_id: str
    window: str
    test_id: str
    memory_mb: int
    load: str
    rate: int
    p50_ms: float
    p95_ms: float
    p99_ms: float
    requests: int
    billed_ms_mean: float | None
    cost_per_million: float | None
    cold_starts: int | None


def rows_from_tests(tests: list[tuple[dict, dict | None]], snapshot: dict) -> tuple[list[Row], list[str]]:
    """Uma linha por cenario e janela, usando a tentativa valida (o original ou a repeticao).

    Recebe pares (metadata.json, collect.json). Devolve as linhas e os avisos (cenario sem teste valido,
    teste sem coleta).
    """
    best: dict[tuple, tuple[dict, dict | None]] = {}
    seen: set[tuple] = set()
    for meta, coll in tests:
        if meta.get("target", {}).get("model") != "lambda" or "measure" not in meta:
            continue
        key = (meta["run_id"], meta["target"]["memory_mb"], meta["load"], meta["rate"])
        seen.add(key)
        if not meta.get("valid"):
            continue
        prev = best.get(key)
        if prev is None or meta.get("attempt", 0) > prev[0].get("attempt", 0):
            best[key] = (meta, coll)

    warnings = [f"{k[0]}: {k[1]} MB {k[2]} {k[3]} rps sem teste valido" for k in sorted(seen - set(best))]
    rows = []
    for key, (meta, coll) in sorted(best.items()):
        p = meta["wrk2"]["percentiles_ms"]
        billed = (coll or {}).get("billed_duration_ms_mean")
        if billed is None:
            warnings.append(f"{meta['test_id']} ({meta['run_id']}): sem coleta do platform.report; rode bench collect")
        cost = lambda_cost_per_million(snapshot, billed, key[1])["total"] if billed is not None else None
        rows.append(Row(
            run_id=meta["run_id"], window=meta["window"], test_id=meta["test_id"], memory_mb=key[1],
            load=key[2], rate=key[3], p50_ms=p["p50"], p95_ms=p["p95"], p99_ms=p["p99"],
            requests=meta["wrk2"]["requests"], billed_ms_mean=billed, cost_per_million=cost,
            cold_starts=(coll or {}).get("cold_starts"),
        ))
    return rows, warnings


@dataclass
class Scenario:
    memory_mb: int
    load: str
    rate: int
    repetitions: int
    p95_median_ms: float | None
    cost_median: float | None


def aggregate(rows: list[Row], memories: list[int], loads: list[str], rates: list[int]) -> list[Scenario]:
    """Mediana das repeticoes por memoria e cenario. Todo cenario esperado aparece, mesmo sem dados."""
    out = []
    for m in memories:
        for load in loads:
            for rate in rates:
                rs = [r for r in rows if (r.memory_mb, r.load, r.rate) == (m, load, rate)]
                costs = [r.cost_per_million for r in rs if r.cost_per_million is not None]
                out.append(Scenario(
                    m, load, rate, len(rs),
                    statistics.median(r.p95_ms for r in rs) if rs else None,
                    statistics.median(costs) if costs else None,
                ))
    return out


def choose(scenarios: list[Scenario], limit_ms: float) -> dict:
    """Aplica o criterio com um limite de p95. Devolve a memoria escolhida e a tabela por memoria."""
    table = []
    for m in sorted({s.memory_mb for s in scenarios}):
        ss = [s for s in scenarios if s.memory_mb == m]
        ok = sum(1 for s in ss if s.p95_median_ms is not None and s.p95_median_ms < limit_ms)
        costs = [s.cost_median for s in ss if s.cost_median is not None]
        table.append({
            "memory_mb": m,
            "scenarios": len(ss),
            "within_limit": ok,
            "all_within": ok == len(ss),
            "cost_mean": statistics.fmean(costs) if costs else None,
            "cost_complete": len(costs) == len(ss),
            "p95_worst_ms": max((s.p95_median_ms for s in ss if s.p95_median_ms is not None), default=None),
        })
    cost = lambda t: t["cost_mean"] if t["cost_mean"] is not None else math.inf
    passing = [t for t in table if t["all_within"]]
    if passing:
        winner, rule = min(passing, key=cost), "mais barata entre as que cumprem o limite em todos os cenarios"
    else:
        winner = min(table, key=lambda t: (-t["within_limit"], cost(t)))
        rule = "nenhuma cumpre em todos: a que cumpre em mais cenarios, e no empate a mais barata"
    return {"limit_ms": limit_ms, "memory_mb": winner["memory_mb"], "rule": rule, "table": table}


def pareto(points: list[tuple[float, float]]) -> list[bool]:
    """True para os pontos que nenhum outro bate nos dois eixos (menor custo e menor p95)."""
    return [
        not any((x2 <= x and y2 <= y) and (x2 < x or y2 < y) for j, (x2, y2) in enumerate(points) if j != i)
        for i, (x, y) in enumerate(points)
    ]


def svg_figure(scenarios: list[Scenario], loads: list[str], chosen: int, limit_ms: float = CRITERION_MS) -> str:
    """Custo por milhao (media das taxas) contra o pior p95 (mediana) por memoria, um painel por carga.

    Escala logaritmica no p95; linha tracejada no limite; ponto cheio = fronteira de Pareto; a memoria
    escolhida em destaque. SVG puro, sem dependencias.
    """
    W, H, PAD = 300, 260, 48
    panels = []
    for i, load in enumerate(loads):
        pts = []
        for m in sorted({s.memory_mb for s in scenarios}):
            ss = [s for s in scenarios if s.memory_mb == m and s.load == load]
            costs = [s.cost_median for s in ss if s.cost_median is not None]
            p95s = [s.p95_median_ms for s in ss if s.p95_median_ms is not None]
            if costs and p95s:
                pts.append((m, statistics.fmean(costs), max(p95s)))
        if not pts:
            continue
        xs = [p[1] for p in pts]
        ys = [p[2] for p in pts] + [limit_ms]
        x0, x1 = min(xs) * 0.95, max(xs) * 1.05 if max(xs) > min(xs) else min(xs) * 1.1
        y0, y1 = math.log10(min(ys) * 0.8), math.log10(max(ys) * 1.25)
        sx = lambda x: PAD + (x - x0) / (x1 - x0) * (W - PAD - 10)
        sy = lambda y: H - PAD - (math.log10(y) - y0) / (y1 - y0) * (H - PAD - 24)
        ox = i * (W + 10)
        g = [f'<g transform="translate({ox},0)">',
             f'<text x="{W / 2}" y="16" text-anchor="middle" font-weight="bold">{load}</text>',
             f'<line x1="{PAD}" y1="{H - PAD}" x2="{W - 10}" y2="{H - PAD}" stroke="#333"/>',
             f'<line x1="{PAD}" y1="24" x2="{PAD}" y2="{H - PAD}" stroke="#333"/>']
        for k in range(5):
            xv = x0 + (x1 - x0) * k / 4
            g.append(f'<text x="{sx(xv):.1f}" y="{H - PAD + 14}" text-anchor="middle" font-size="9">{br(xv)}</text>')
        for yv in (5, 10, 20, 50, 100, 200, 500, 1000, 2000):
            if 10 ** y0 <= yv <= 10 ** y1:
                g.append(f'<text x="{PAD - 4}" y="{sy(yv) + 3:.1f}" text-anchor="end" font-size="9">{yv}</text>')
                g.append(f'<line x1="{PAD}" y1="{sy(yv):.1f}" x2="{W - 10}" y2="{sy(yv):.1f}" stroke="#ddd"/>')
        g.append(f'<line x1="{PAD}" y1="{sy(limit_ms):.1f}" x2="{W - 10}" y2="{sy(limit_ms):.1f}" '
                 f'stroke="#c00" stroke-dasharray="4 3"/>')
        front = pareto([(p[1], p[2]) for p in pts])
        # Rotulos alternados acima e abaixo, na ordem do custo: pontos proximos nao se sobrepoem.
        order = {m: k for k, (m, _, _) in enumerate(sorted(pts, key=lambda p: p[1]))}
        for (m, x, y), on_front in zip(pts, front):
            fill = "#1f5fa8" if on_front else "white"
            stroke = "#c00" if m == chosen else "#1f5fa8"
            width = 3 if m == chosen else 1.5
            g.append(f'<circle cx="{sx(x):.1f}" cy="{sy(y):.1f}" r="5" fill="{fill}" stroke="{stroke}" '
                     f'stroke-width="{width}"/>')
            dy = -8 if order[m] % 2 == 0 else 16
            g.append(f'<text x="{sx(x):.1f}" y="{sy(y) + dy:.1f}" text-anchor="middle" font-size="10">{m} MB</text>')
        g.append(f'<text x="{(PAD + W - 10) / 2}" y="{H - 10}" text-anchor="middle" font-size="10">'
                 f'US$ por milhao de requisicoes</text>')
        g.append(f'<text transform="translate(12,{(24 + H - PAD) / 2}) rotate(-90)" text-anchor="middle" '
                 f'font-size="10">pior p95 (ms, log)</text>')
        g.append("</g>")
        panels.append("\n".join(g))
    width = len(panels) * (W + 10)
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{H}" '
            f'font-family="Arial, sans-serif" font-size="11">\n<rect width="100%" height="100%" fill="white"/>\n'
            + "\n".join(panels) + "\n</svg>\n")


def write_outputs(out_dir: Path, rows: list[Row], scenarios: list[Scenario], choices: list[dict],
                  warnings: list[str], snapshot_name: str, runs: list[str], loads: list[str]) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "rows.csv", "w", newline="", encoding="utf8") as f:
        w = csv.DictWriter(f, fieldnames=list(asdict(rows[0]).keys()) if rows else ["run_id"])
        w.writeheader()
        for r in rows:
            w.writerow(asdict(r))
    with open(out_dir / "scenarios.csv", "w", newline="", encoding="utf8") as f:
        w = csv.DictWriter(f, fieldnames=list(asdict(scenarios[0]).keys()))
        w.writeheader()
        for s in scenarios:
            w.writerow(asdict(s))
    main = next(c for c in choices if c["limit_ms"] == CRITERION_MS)
    (out_dir / "choice.json").write_text(json.dumps({
        "runs": runs, "pricing": snapshot_name, "criterion_ms": CRITERION_MS,
        "chosen_memory_mb": main["memory_mb"], "choices": choices, "warnings": warnings,
    }, indent=2, ensure_ascii=False), encoding="utf8")
    (out_dir / "memory-pilot.svg").write_text(svg_figure(scenarios, loads, main["memory_mb"]), encoding="utf8")

    lines = [f"# Piloto de memoria\n", f"Execucoes: {', '.join(runs)}. Precos: {snapshot_name}.\n",
             f"**Memoria escolhida (p95 < {CRITERION_MS:.0f} ms): {main['memory_mb']} MB** ({main['rule']}).\n",
             "| Memoria (MB) | Cenarios no limite | Custo medio (US$/milhao) | Pior p95 (ms) |", "|---|---|---|---|"]
    for t in main["table"]:
        cost = br(t["cost_mean"], 4) if t["cost_mean"] is not None else "-"
        worst = br(t["p95_worst_ms"], 1) if t["p95_worst_ms"] is not None else "-"
        lines.append(f"| {t['memory_mb']} | {t['within_limit']}/{t['scenarios']} | {cost} | {worst} |")
    lines.append("\nSensibilidade: " + "; ".join(f"{c['limit_ms']:.0f} ms -> {c['memory_mb']} MB" for c in choices) + ".")
    if warnings:
        lines.append("\nAvisos:\n" + "\n".join(f"- {w}" for w in warnings))
    path = out_dir / "summary.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf8")
    return path


def analyze(tests: list[tuple[dict, dict | None]], snapshot: dict, snapshot_name: str, runs: list[str],
            memories: list[int], loads: list[str], rates: list[int], out_dir: Path) -> dict:
    rows, warnings = rows_from_tests(tests, snapshot)
    scenarios = aggregate(rows, memories, loads, rates)
    choices = [choose(scenarios, limit) for limit in SENSITIVITY_MS]
    summary = write_outputs(out_dir, rows, scenarios, choices, warnings, snapshot_name, runs, loads)
    main = next(c for c in choices if c["limit_ms"] == CRITERION_MS)
    return {"chosen_memory_mb": main["memory_mb"], "choices": choices, "warnings": warnings, "summary": str(summary)}
