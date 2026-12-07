"""Figuras da monografia (bench figures): PDFs vetoriais para o LaTeX, a partir das tabelas das analises.

Le so o que as analises ja gravaram em results/analysis/ (make memory, latency, decompose, cost, cur, lowrate e
burst-analyze) e o snapshot de precos; nao toca na AWS. O custo mensal e redesenhado com as funcoes do modelo de
custo e os parametros do make cost, em passos finos, para a escada dos conteineres aparecer inteira.

Formato: 16 cm de largura (a area de texto do abnTeX2 em A4), fonte serifada de 9 pt, PDF com fontes embutidas.
Sem titulo dentro da figura: o titulo e a fonte ficam na legenda do LaTeX. Cada modelo tem cor, marcador e tipo
de linha proprios, para a figura continuar legivel impressa em preto e branco.

Roda pelo uv com matplotlib (o Python do MSYS2 nao instala): make figures. Saidas em results/figuras/.
"""

from __future__ import annotations

import csv
import json
import math
from collections import defaultdict
from pathlib import Path

from .cost_model import Params, Setup, monthly
from .memory_pilot import br, pareto

WIDTH_IN = 16 / 2.54
TICKS_125 = (0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000)
MODELS = ("lambda", "lambda-pc", "fargate", "ec2")
LOADS = ("ping", "cpu-media", "cpu-pesada")
RATES = (5, 10, 25, 50, 100, 200)
LOAD_LABEL = {"ping": "Ping", "cpu-media": "CPU média", "cpu-pesada": "CPU pesada"}
# Paleta categorica validada (ordem fixa) e codificacao secundaria por marcador e tipo de linha.
STYLE = {
    "lambda": {"color": "#2a78d6", "marker": "o", "ls": "-", "label": "Lambda"},
    "lambda-pc": {"color": "#eb6834", "marker": "s", "ls": "--", "label": "Lambda com PC"},
    "fargate": {"color": "#1baf7a", "marker": "^", "ls": "-.", "label": "Fargate"},
    "ec2": {"color": "#eda100", "marker": "D", "ls": ":", "label": "EC2"},
}
INK, MUTED, GRID, AXIS = "#0b0b0b", "#52514e", "#e1e0d9", "#c3c2b7"
HATCH = ("", "////", "....", "")  # distingue as partes em preto e branco
RAMP = ("#86b6ef", "#3987e5", "#1c5cab", "#0d366b")  # rampa ordinal azul, do passo 250 ao 700


def setup_matplotlib():
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({
        "font.family": "serif", "font.serif": ["STIXGeneral", "Times New Roman", "DejaVu Serif"],
        "mathtext.fontset": "stix", "font.size": 9, "axes.titlesize": 9, "axes.labelsize": 9,
        "legend.fontsize": 8, "xtick.labelsize": 8, "ytick.labelsize": 8, "pdf.fonttype": 42,
        "axes.spines.top": False, "axes.spines.right": False, "axes.edgecolor": AXIS, "axes.linewidth": 0.8,
        "axes.labelcolor": INK, "xtick.color": MUTED, "ytick.color": MUTED, "text.color": INK,
        "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.5, "axes.axisbelow": True,
        "lines.linewidth": 1.4, "lines.markersize": 4, "legend.frameon": False, "savefig.bbox": "tight",
        "savefig.pad_inches": 0.02, "axes.formatter.use_mathtext": False,
    })
    return plt


def num(x: float, digits: int | None = None) -> str:
    """Numero com virgula decimal; sem digitos fixos, sem zeros sobrando (0,5 e nao 0,50)."""
    if digits is not None:
        return br(x, digits)
    if abs(x) >= 1000 and float(x).is_integer():
        return f"{int(x):,}".replace(",", ".")
    text = br(x, 0 if abs(x) >= 10 or float(x).is_integer() else 2)
    return text.rstrip("0").rstrip(",") if "," in text else text


def _formatter(digits=None):
    from matplotlib.ticker import FuncFormatter

    return FuncFormatter(lambda x, _: num(x, digits))


def ticks_for(values: list[float]) -> list[float]:
    lo, hi = min(values), max(values)
    ticks = [t for t in TICKS_125 if lo / 2 <= t <= hi * 2]
    # Faixas de mais de duas ordens de grandeza: so as potencias de 10, para as marcas nao se amontoarem.
    return [t for t in ticks if math.log10(t).is_integer()] if hi / lo > 500 else ticks


def log_axis(ax, axis: str, ticks: list[float]):
    from matplotlib.ticker import FixedLocator, NullLocator

    getattr(ax, f"set_{axis}scale")("log")
    target = ax.xaxis if axis == "x" else ax.yaxis
    target.set_major_locator(FixedLocator(ticks))
    target.set_major_formatter(_formatter())
    target.set_minor_locator(NullLocator())


def model_handles():
    from matplotlib.lines import Line2D

    return [Line2D([], [], color=STYLE[m]["color"], marker=STYLE[m]["marker"], ls=STYLE[m]["ls"],
                   label=STYLE[m]["label"]) for m in MODELS]


def top_legend(fig, handles, ncol=4):
    fig.legend(handles=handles, loc="outside upper center", ncol=ncol, handlelength=2.6, columnspacing=1.4)


def read_csv(path: Path) -> list[dict]:
    with open(path, encoding="utf8") as f:
        return list(csv.DictReader(f))


def fnum(x: str | None) -> float | None:
    return float(x) if x not in (None, "") else None


# Figuras
# Modelo, ponto de entrada e descricao no diagrama. Sem a configuracao escolhida nos pilotos: a figura abre a
# metodologia (3.2), antes de eles serem explicados.
ARCHITECTURE = (
    ("lambda", "API Gateway", "ambientes sob demanda"),
    ("lambda-pc", "API Gateway", "ambientes provisionados"),
    ("fargate", "ALB", "tarefas do ECS no Fargate"),
    ("ec2", "ALB", "tarefas do ECS em instâncias EC2"),
)


def fig_arquitetura(plt, out: Path, region: str) -> Path:
    """Diagrama do experimento, em centimetros: caminho das requisicoes (linha cheia) e dos dados (tracejada)."""
    from matplotlib.patches import FancyBboxPatch, Rectangle

    w, h = 16.0, 10.0
    fig = plt.figure(figsize=(w / 2.54, h / 2.54))
    ax = fig.add_axes((0, 0, 1, 1))
    ax.set(xlim=(0, w), ylim=(0, h))
    ax.axis("off")

    def box(x, y, bw, title, sub=None, bh=1.15, face="white", edge=MUTED):
        ax.add_patch(FancyBboxPatch((x, y), bw, bh, boxstyle="round,pad=0,rounding_size=0.1", facecolor=face,
                                    edgecolor=edge, linewidth=0.9))
        ax.text(x + bw / 2, y + bh * (0.66 if sub else 0.5), title, ha="center", va="center", fontsize=9)
        if sub:
            ax.text(x + bw / 2, y + bh * 0.3, sub, ha="center", va="center", fontsize=7.5, color=MUTED)

    def arrow(points, ls="-"):
        xs, ys = zip(*points)
        ax.plot(xs[:-1], ys[:-1], color=MUTED, lw=0.9, ls=ls)
        ax.annotate("", xy=points[-1], xytext=points[-2],
                    arrowprops={"arrowstyle": "-|>", "color": MUTED, "lw": 0.9, "ls": ls, "shrinkA": 0, "shrinkB": 0,
                                "mutation_scale": 8})

    def frame(x, y, fw, fh, label, ls):
        ax.add_patch(Rectangle((x, y), fw, fh, facecolor="none", edgecolor=AXIS, linewidth=0.9, ls=ls))
        ax.text(x + 0.2, y + fh - 0.3, label, ha="left", va="center", fontsize=8, color=MUTED)

    frame(0.1, 0.1, 15.8, 9.8, f"AWS ({region})", "-")
    frame(5.0, 2.9, 10.6, 6.5, "Modelos avaliados", (0, (4, 3)))
    centers = [8.2, 6.8, 5.4, 4.0]
    middle = sum(centers) / len(centers)
    box(0.5, middle - 0.575, 3.3, "Gerador de carga", "wrk2", face="#f3f2ec")
    ax.plot([3.8, 4.4], [middle, middle], color=MUTED, lw=0.9)
    ax.plot([4.4, 4.4], [centers[0], centers[-1]], color=MUTED, lw=0.9)
    for (model, entry, text), y in zip(ARCHITECTURE, centers):
        arrow([(4.4, y), (5.4, y)])
        box(5.4, y - 0.4, 3.0, entry, bh=0.8)
        arrow([(8.4, y), (9.9, y)])
        box(9.9, y - 0.575, 5.3, STYLE[model]["label"], text, edge=STYLE[model]["color"])
    box(5.4, 0.6, 3.0, "Amazon S3", "dados brutos", face="#f3f2ec")
    box(9.9 + 1.15, 0.6, 3.0, "CloudWatch", "logs e métricas", face="#f3f2ec")
    data = (0, (3, 2))
    arrow([(2.15, middle - 0.575), (2.15, 1.175), (5.4, 1.175)], data)
    arrow([(6.9, 2.9), (6.9, 1.75)], data)
    arrow([(12.55, 2.9), (12.55, 1.75)], data)
    arrow([(11.05, 1.175), (8.4, 1.175)], data)
    for x, y, text, ha in ((2.3, 1.45, "resultados do wrk2", "left"), (7.05, 2.32, "logs de acesso do ALB", "left"),
                           (9.72, 1.45, "coleta", "center")):
        ax.text(x, y, text, ha=ha, va="center", fontsize=7.5, color=MUTED)
    return save(fig, out / "fig-arquitetura.pdf")


def fig_memoria(plt, analysis: Path, out: Path) -> Path:
    rows = read_csv(analysis / "piloto-memoria" / "scenarios.csv")
    choice = json.loads((analysis / "piloto-memoria" / "choice.json").read_text(encoding="utf8"))
    chosen, limit = choice["chosen_memory_mb"], choice["criterion_ms"]
    fig, axes = plt.subplots(1, 3, layout="constrained", figsize=(WIDTH_IN, 2.4), sharey=True)
    for ax, load in zip(axes, LOADS):
        pts = []
        for m in sorted({int(r["memory_mb"]) for r in rows}):
            rs = [r for r in rows if int(r["memory_mb"]) == m and r["load"] == load]
            costs = [fnum(r["cost_median"]) for r in rs if fnum(r["cost_median"]) is not None]
            p95 = [fnum(r["p95_median_ms"]) for r in rs if fnum(r["p95_median_ms"]) is not None]
            if costs and p95:
                pts.append((m, sum(costs) / len(costs), max(p95)))
        front = pareto([(p[1], p[2]) for p in pts])
        frontier = sorted((p for p, f in zip(pts, front) if f), key=lambda p: p[1])
        ax.plot([p[1] for p in frontier], [p[2] for p in frontier], color=STYLE["lambda"]["color"], lw=0.8, zorder=1)
        ax.axhline(limit, color=MUTED, ls="--", lw=0.8, zorder=0)
        order = {m: k for k, (m, _, _) in enumerate(sorted(pts, key=lambda p: p[1]))}
        cheapest = min(pts, key=lambda p: p[1])[0]
        for (m, x, y), f in zip(pts, front):
            sel = m == chosen
            ax.scatter([x], [y], s=34 if sel else 20, zorder=3, marker="o",
                       facecolor=STYLE["lambda-pc"]["color"] if sel else (STYLE["lambda"]["color"] if f else "white"),
                       edgecolor=STYLE["lambda-pc"]["color"] if sel else STYLE["lambda"]["color"], linewidth=1.0)
            # No ping os pontos ficam lado a lado: rotulos alternados acima e abaixo. Nas outras, um acima do outro:
            # a direita, menos a escolhida (sairia do painel) e, na CPU pesada, a mais barata (a linha a cortaria).
            if load == "ping":
                offset, ha = ((0, 5) if order[m] % 2 == 0 else (0, -11)), "center"
                if 0 < order[m] < len(pts) - 1 and order[m] % 2 == 0:
                    offset, ha = (-2, 5), "left"  # longe do rotulo da memoria mais barata
            elif sel or (load == "cpu-pesada" and m == cheapest):
                offset, ha = (0, -12), "center"
            else:
                offset, ha = (6, -3), "left"
            ax.annotate(f"{num(m)} MB", (x, y), xytext=offset, textcoords="offset points", ha=ha, fontsize=7, color=MUTED)
        ax.set_title(LOAD_LABEL[load])
        ax.xaxis.set_major_formatter(_formatter(2))
        ax.set_xlabel("US$ por milhão de requisições")
        ax.margins(x=0.25)
    log_axis(axes[0], "y", [30, 50, 100, 200, 500, 1000])
    axes[0].set_ylim(bottom=16)  # espaco para os rotulos abaixo dos pontos do ping
    axes[0].set_ylabel("Pior p95 entre as taxas (ms)")
    axes[0].annotate(f"limite de {num(limit)} ms", (0.02, limit), xycoords=("axes fraction", "data"),
                     xytext=(0, 3), textcoords="offset points", fontsize=7, color=MUTED)
    from matplotlib.lines import Line2D
    handles = [Line2D([], [], marker="o", ls="", markerfacecolor=STYLE["lambda"]["color"],
                      markeredgecolor=STYLE["lambda"]["color"], label="Fronteira de Pareto"),
               Line2D([], [], marker="o", ls="", markerfacecolor="white", markeredgecolor=STYLE["lambda"]["color"],
                      label="Dominada"),
               Line2D([], [], marker="o", ls="", markerfacecolor=STYLE["lambda-pc"]["color"],
                      markeredgecolor=STYLE["lambda-pc"]["color"], label=f"Escolhida ({num(chosen)} MB)")]
    top_legend(fig, handles, ncol=3)
    return save(fig, out / "fig-memoria.pdf")


def fig_percentis(plt, analysis: Path, out: Path) -> list[Path]:
    rows = read_csv(analysis / "latencia" / "spectra.csv")
    curves = defaultdict(list)
    for r in rows:
        if not r["one_over_one_minus_p"]:  # o maximo (percentil 100) nao tem posicao no eixo
            continue
        curves[(r["model"], r["load"], int(r["rate"]))].append((float(r["one_over_one_minus_p"]), float(r["value_ms"])))
    paths = []
    for load in LOADS:
        fig, axes = plt.subplots(2, 3, layout="constrained", figsize=(WIDTH_IN, 4.2), sharex=True, sharey=True)
        for ax, rate in zip(axes.flat, RATES):
            for m in MODELS:
                pts = sorted(curves.get((m, load, rate), []))
                if pts:
                    ax.plot([p[0] for p in pts], [p[1] for p in pts], color=STYLE[m]["color"], ls=STYLE[m]["ls"])
            ax.set_title(f"{num(rate)} req/s")
        log_axis(axes[0, 0], "x", [2, 10, 100, 1000, 10000])
        axes[0, 0].xaxis.set_major_formatter(_pct_formatter())
        for ax in axes[1]:
            ax.tick_params(axis="x", labelsize=7)
        ys = [v for (m, l, r), pts in curves.items() if l == load for _, v in pts]
        log_axis(axes[0, 0], "y", ticks_for(ys))
        for ax in axes[1]:
            ax.set_xlabel("Percentil")
        for ax in axes[:, 0]:
            ax.set_ylabel("Latência (ms)")
        from matplotlib.lines import Line2D
        top_legend(fig, [Line2D([], [], color=STYLE[m]["color"], ls=STYLE[m]["ls"], label=STYLE[m]["label"])
                         for m in MODELS])
        paths.append(save(fig, out / f"fig-percentis-{load}.pdf"))
    return paths


def _pct_formatter():
    from matplotlib.ticker import FuncFormatter

    def f(x, _):
        p = 100 * (1 - 1 / x)
        return f"{br(p, max(0, round(math.log10(x)) - 2))}%"
    return FuncFormatter(f)


def _dodge(rate: float, i: int, n: int, spread: float = 0.06) -> float:
    return rate * 10 ** ((i - (n - 1) / 2) * spread / 2)


def fig_percentis_medianos(plt, analysis: Path, out: Path) -> Path:
    rows = read_csv(analysis / "latencia" / "scenarios.csv")
    by = {(r["model"], r["load"], int(r["rate"]), r["percentile"]): r for r in rows}
    fig, axes = plt.subplots(2, 3, layout="constrained", figsize=(WIDTH_IN, 4.4), sharex=True)
    for i, pct in enumerate(("p95", "p99")):
        for j, load in enumerate(LOADS):
            ax = axes[i, j]
            vals = []
            for k, m in enumerate(MODELS):
                pts = [(rate, by[(m, load, rate, pct)]) for rate in RATES if (m, load, rate, pct) in by]
                xs = [_dodge(rate, k, len(MODELS)) for rate, _ in pts]
                ys = [float(r["median_ms"]) for _, r in pts]
                lo = [y - float(r["low_ms"]) for y, (_, r) in zip(ys, pts)]
                hi = [float(r["high_ms"]) - y for y, (_, r) in zip(ys, pts)]
                vals += [float(r["low_ms"]) for _, r in pts] + [float(r["high_ms"]) for _, r in pts]
                ax.errorbar(xs, ys, yerr=[lo, hi], color=STYLE[m]["color"], marker=STYLE[m]["marker"],
                            ls=STYLE[m]["ls"], lw=1.0, elinewidth=0.8, capsize=0, markersize=3.5)
            log_axis(ax, "x", list(RATES))
            ax.set_xlim(4, 250)
            log_axis(ax, "y", ticks_for(vals))
            if i == 0:
                ax.set_title(LOAD_LABEL[load])
            if i == 1:
                ax.set_xlabel("Taxa (req/s)")
        axes[i, 0].set_ylabel(f"Mediana do {pct} (ms)")
    top_legend(fig, model_handles())
    return save(fig, out / "fig-percentis-medianos.pdf")


PART_LABEL = {"network": "Rede até a entrada", "gateway": "Entrada gerenciada (API Gateway ou ALB)",
              "platform": "Plataforma do Lambda", "code": "Código (Lambda) ou tempo no alvo (contêiner)"}
SHORT = {"lambda": "L", "lambda-pc": "PC", "fargate": "F", "ec2": "E"}


def fig_decomposicao(plt, analysis: Path, out: Path) -> Path:
    rows = {(r["model"], r["load"], int(r["rate"])): r for r in read_csv(analysis / "decomposicao" / "scenarios.csv")}
    fig, axes = plt.subplots(3, 1, layout="constrained", figsize=(WIDTH_IN, 6.6))
    width, group = 0.8, len(MODELS) + 1.2
    for ax, load in zip(axes, LOADS):
        ticks, labels = [], []
        for g, rate in enumerate(RATES):
            for k, m in enumerate(MODELS):
                r = rows.get((m, load, rate))
                if not r:
                    continue
                x = g * group + k
                parts = (("network", r["network_mean"]), ("gateway", r["gateway_mean"]),
                         ("platform", r["platform_mean"] if m in ("lambda", "lambda-pc") else None),
                         ("code", r["code_mean"] if m in ("lambda", "lambda-pc") else r["backend_mean"]))
                bottom = 0.0
                for c, (part, v) in enumerate(parts):
                    v = fnum(v)
                    if v is None:
                        continue
                    ax.bar(x, max(v, 0.0), width, bottom=bottom, color=RAMP[c], edgecolor="white", linewidth=0.6,
                           hatch=HATCH[c])
                    bottom += max(v, 0.0)
                ticks.append(x)
                labels.append(SHORT[m])
        ax.set_xticks(ticks, labels, minor=True, fontsize=7)
        ax.set_xticks([g * group + 1.5 for g in range(len(RATES))], [f"{num(r)} req/s" for r in RATES])
        ax.tick_params(axis="x", which="both", length=0)
        ax.tick_params(axis="x", which="major", pad=12, labelcolor=INK)
        ax.grid(axis="x", visible=False)
        ax.yaxis.set_major_formatter(_formatter())
        ax.set_ylabel("Média (ms)")
        ax.set_title(LOAD_LABEL[load], loc="left")
    from matplotlib.patches import Patch
    top_legend(fig, [Patch(facecolor=RAMP[c], edgecolor="white", hatch=HATCH[c], label=PART_LABEL[p])
                     for c, p in enumerate(PART_LABEL)], ncol=2)
    fig.supxlabel("L: Lambda; PC: Lambda com PC; F: Fargate; E: EC2", fontsize=7, color=MUTED)
    return save(fig, out / "fig-decomposicao.pdf")


def fig_coldstart_memoria(plt, analysis: Path, out: Path, burst_run: str) -> Path:
    rows = read_csv(analysis / "rajadas" / burst_run / "summary.csv")
    by = {(r["setup"], r["load"], r["kind"]): r for r in rows}
    setups = sorted({r["setup"] for r in rows if r["setup"].startswith("lambda-") and not r["setup"].startswith("lambda-pc")},
                    key=lambda s: int(s.split("-")[1]))
    cats = [(s, "apos-reinicio", "em-seguida", num(int(s.split("-")[1]))) for s in setups]
    cats.append(("lambda-pc-1769", "pc", "pc-em-seguida", "PC"))
    fig, axes = plt.subplots(1, 3, layout="constrained", figsize=(WIDTH_IN, 2.6), sharey=True)
    series = (("first", "Primeira rajada (após o reinício)", STYLE["lambda"]), ("second", "Segunda rajada (2 s depois)",
                                                                                STYLE["lambda-pc"]))
    for ax, load in zip(axes, LOADS):
        for s_i, (_, label, st) in enumerate(series):
            xs, ys, p90 = [], [], []
            for c_i, (setup, first, second, _) in enumerate(cats):
                r = by.get((setup, load, first if s_i == 0 else second))
                if r:
                    xs.append(c_i + (s_i - 0.5) * 0.28)
                    ys.append(float(r["server_ms_median"]))
                    p90.append(float(r["server_ms_p90"]) - float(r["server_ms_median"]))
            ax.errorbar(xs, ys, yerr=[[0] * len(ys), p90], color=st["color"], marker=st["marker"], ls="",
                        elinewidth=0.8, capsize=0, markersize=4)
        ax.set_xticks(range(len(cats)), [c[3] for c in cats], fontsize=7)
        ax.grid(axis="x", visible=False)
        ax.set_title(LOAD_LABEL[load])
        ax.axvline(len(cats) - 1.5, color=AXIS, lw=0.6)
        ax.set_xlabel("Memória (MB)")
    log_axis(axes[0], "y", [20, 50, 100, 200, 500, 1000, 2000])
    axes[0].set_ylabel("Tempo sem a conexão (ms)")
    from matplotlib.lines import Line2D
    top_legend(fig, [Line2D([], [], color=st["color"], marker=st["marker"], ls="", label=label)
                     for _, label, st in series], ncol=2)
    return save(fig, out / "fig-coldstart-memoria.pdf")


def fig_coldstart_ociosidade(plt, analysis: Path, out: Path) -> Path:
    rows = read_csv(analysis / "lowrate" / "summary.csv")
    fig, ax = plt.subplots(layout="constrained", figsize=(WIDTH_IN * 0.6, 2.4))
    lam = sorted((r for r in rows if r["target"].startswith("I")), key=lambda r: int(r["interval_min"]))
    pc = [r for r in rows if r["target"].startswith("Pc")]

    def plot(rs, st, dx, label):
        xs = [float(r["interval_min"]) * dx for r in rs]
        ys = [100 * float(r["cold_in_path_frac"]) for r in rs]
        lo = [max(0.0, y - 100 * float(r["cold_in_path_ci_low"])) for y, r in zip(ys, rs)]
        hi = [max(0.0, 100 * float(r["cold_in_path_ci_high"]) - y) for y, r in zip(ys, rs)]
        ax.errorbar(xs, ys, yerr=[lo, hi], color=st["color"], marker=st["marker"], ls=st["ls"], lw=1.0,
                    elinewidth=0.8, capsize=2, label=label)
        for x, y, r in zip(xs, ys, rs):
            ax.annotate(f"{br(y, 1)}%", (x, y), xytext=(-6, 5) if y > 50 else (6, 4),
                        textcoords="offset points", ha="right" if y > 50 else "left", fontsize=7, color=MUTED)

    plot(lam, STYLE["lambda"], 1.0, "Lambda (1769 MB)")
    plot(pc, STYLE["lambda-pc"], 1.08, "Lambda com PC = 1")
    log_axis(ax, "x", [1, 5, 10, 20])
    ax.set_xlim(0.8, 28)
    ax.set_ylim(-5, 108)
    ax.yaxis.set_major_formatter(_formatter())
    ax.set_xlabel("Intervalo entre requisições (min)")
    ax.set_ylabel("Requisições com cold start (%)")
    ax.legend(loc="upper left")
    return save(fig, out / "fig-coldstart-ociosidade.pdf")


def fig_custo_milhao(plt, analysis: Path, out: Path) -> Path:
    rows = read_csv(analysis / "custo" / "scenarios.csv")
    by = {(r["model"], r["load"], int(r["rate"])): r for r in rows}
    fig, axes = plt.subplots(1, 3, layout="constrained", figsize=(WIDTH_IN, 2.5), sharey=True)
    for ax, load in zip(axes, LOADS):
        for k, m in enumerate(MODELS):
            pts = [by[(m, load, r)] for r in RATES if (m, load, r) in by]
            ys = [float(p["usd_per_million_median"]) for p in pts]
            lo = [y - float(p["usd_per_million_low"]) for y, p in zip(ys, pts)]
            hi = [float(p["usd_per_million_high"]) - y for y, p in zip(ys, pts)]
            ax.errorbar([int(p["rate"]) for p in pts], ys, yerr=[lo, hi], color=STYLE[m]["color"],
                        marker=STYLE[m]["marker"], ls=STYLE[m]["ls"], lw=1.0, elinewidth=0.8, capsize=0, markersize=3.5)
        log_axis(ax, "x", list(RATES))
        ax.set_title(LOAD_LABEL[load])
        ax.set_xlabel("Taxa (req/s)")
    log_axis(axes[0], "y", [0.1, 0.2, 0.5, 1, 2, 5])
    axes[0].set_ylabel("US$ por milhão de requisições")
    top_legend(fig, model_handles())
    return save(fig, out / "fig-custo-milhao.pdf")


def fig_custo_latencia(plt, analysis: Path, out: Path) -> Path:
    """Custo por milhao contra a latencia: uma linha por modelo, da menor taxa (marcador vazado) a maior."""
    cost = {(r["model"], r["load"], int(r["rate"])): float(r["usd_per_million_median"])
            for r in read_csv(analysis / "custo" / "scenarios.csv")}
    lat = {(r["model"], r["load"], int(r["rate"]), r["percentile"]): float(r["median_ms"])
           for r in read_csv(analysis / "latencia" / "scenarios.csv")}
    fig, axes = plt.subplots(2, 3, layout="constrained", figsize=(WIDTH_IN, 4.6), sharex=True)
    for i, pct in enumerate(("p50", "p99")):
        for j, load in enumerate(LOADS):
            ax = axes[i, j]
            vals = []
            for m in MODELS:
                xs = [cost[(m, load, r)] for r in RATES]
                ys = [lat[(m, load, r, pct)] for r in RATES]
                vals += ys
                st = STYLE[m]
                ax.plot(xs, ys, color=st["color"], ls=st["ls"], lw=1.0, marker=st["marker"], markersize=3.5,
                        markevery=range(1, len(RATES)))
                ax.plot(xs[:1], ys[:1], color=st["color"], ls="none", marker=st["marker"], markersize=4.5,
                        markerfacecolor="white", markeredgewidth=1.0, zorder=3)
                if m in ("fargate", "ec2") and not (load == "ping" and m == "ec2"):
                    for k in (0, len(RATES) - 1):
                        ax.annotate(num(RATES[k]), (xs[k], ys[k]), xytext=(0, 5), textcoords="offset points",
                                    ha="center", fontsize=6.5, color=MUTED)
            log_axis(ax, "y", ticks_for(vals))
            ax.set_ylim(min(vals) / 1.6, max(vals) * 1.6)
            log_axis(ax, "x", [0.1, 0.2, 0.5, 1, 2, 5])
            ax.set_xlim(0.09, 7)
            if i == 0:
                ax.set_title(LOAD_LABEL[load])
            if i == 1:
                ax.set_xlabel("US$ por milhão")
        axes[i, 0].set_ylabel(f"Mediana do {pct} (ms)")
    top_legend(fig, model_handles())
    return save(fig, out / "fig-custo-latencia.pdf")


def cost_inputs(analysis: Path, pricing_dir: Path, raw: dict):
    from .pricing import load

    p = json.loads((analysis / "custo" / "parameters.json").read_text(encoding="utf8"))
    params = Params(billed_ms={tuple(k.split("/")): v for k, v in p["billed_ms"].items()},
                    lcu_per_rps={tuple(k.split("/")): v for k, v in p["lcu_per_rps"].items()})
    return load(pricing_dir / p["pricing"]), Setup.from_config(raw), params


def _monthly_panel(ax, snap, setup, params, load, peak, max_rate, even: dict):
    rates = [i * max_rate / 2000 for i in range(1, 2001)]
    for m in MODELS:
        ys = [monthly(snap, setup, params, m, load, r, peak) for r in rates]
        ax.plot(rates, ys, color=STYLE[m]["color"], ls=STYLE[m]["ls"], lw=1.2)
    for m in ("fargate", "ec2"):
        x = even.get((load, m))
        if x is not None and x <= max_rate:
            y = monthly(snap, setup, params, "lambda", load, x, peak)
            ax.plot([x], [y], marker=STYLE[m]["marker"], color=STYLE[m]["color"], markersize=5,
                    markeredgecolor="white", markeredgewidth=0.6, zorder=4)
            below = m == "fargate"
            ax.annotate(num(x, 1), (x, y), xytext=(5, -10) if below else (-5, 5), textcoords="offset points",
                        ha="left" if below else "right", fontsize=7, color=INK)
    if all(even.get((load, m)) is None or even[(load, m)] > max_rate for m in ("fargate", "ec2")):
        ax.text(0.03, 0.97, "Contêineres sem equilíbrio\nnesta faixa", transform=ax.transAxes, va="top",
                fontsize=7, color=MUTED)
    ax.set_xlim(0, max_rate)
    ax.set_ylim(bottom=0)
    ax.xaxis.set_major_formatter(_formatter())
    ax.yaxis.set_major_formatter(_formatter())


def fig_custo_mensal(plt, analysis: Path, out: Path, pricing_dir: Path, raw: dict) -> Path:
    snap, setup, params = cost_inputs(analysis, pricing_dir, raw)
    even = {(r["load"], r["model"]): fnum(r["stays_cheaper_rate"]) for r in read_csv(analysis / "custo" / "breakeven.csv")}
    fig, axes = plt.subplots(1, 3, layout="constrained", figsize=(WIDTH_IN, 2.6))
    for ax, load in zip(axes, LOADS):
        _monthly_panel(ax, snap, setup, params, load, 1.0, 40, even)
        ax.set_title(LOAD_LABEL[load])
        ax.set_xlabel("Taxa média (req/s)")
    axes[0].set_ylabel("US$ por mês")
    top_legend(fig, model_handles())
    return save(fig, out / "fig-custo-mensal.pdf")


def fig_custo_picos(plt, analysis: Path, out: Path, pricing_dir: Path, raw: dict) -> Path:
    snap, setup, params = cost_inputs(analysis, pricing_dir, raw)
    rows = read_csv(analysis / "custo" / "peaks.csv")
    factors = sorted({float(r["peak"]) for r in rows})
    fig, axes = plt.subplots(len(factors), 3, layout="constrained", figsize=(WIDTH_IN, 2.1 * len(factors)), sharex=True)
    for i, peak in enumerate(factors):
        even = {(r["load"], r["model"]): fnum(r["stays_cheaper_rate"]) for r in rows if float(r["peak"]) == peak}
        for j, load in enumerate(LOADS):
            ax = axes[i, j]
            _monthly_panel(ax, snap, setup, params, load, peak, 80, even)
            if i == 0:
                ax.set_title(LOAD_LABEL[load])
            if i == len(factors) - 1:
                ax.set_xlabel("Taxa média (req/s)")
        axes[i, 0].set_ylabel("Tráfego uniforme\nUS$ por mês" if peak == 1 else f"Pico de {num(peak)}×\nUS$ por mês")
    top_legend(fig, model_handles())
    return save(fig, out / "fig-custo-picos.pdf")


def fig_custo_cur(plt, analysis: Path, out: Path) -> Path:
    items = read_csv(analysis / "cur" / "items.csv")
    fig, ax = plt.subplots(layout="constrained", figsize=(WIDTH_IN * 0.75, 3.0))
    width = 0.36
    colors = {"rebuilt": RAMP[1], "inside": RAMP[3], "outside": "#c3c2b7"}
    for k, m in enumerate(MODELS):
        mine = [i for i in items if i["model"] == m]
        inside = sum(float(i["cur_cost"]) for i in mine if i["in_model"] == "True")
        outside = sum(float(i["cur_cost"]) for i in mine if i["in_model"] == "False")
        rebuilt = sum(fnum(i["recorded_cost"]) or 0.0 for i in mine if i["in_model"] == "True")
        ax.bar(k - width / 2 - 0.02, rebuilt, width, color=colors["rebuilt"])
        ax.bar(k + width / 2 + 0.02, inside, width, color=colors["inside"])
        ax.bar(k + width / 2 + 0.02, outside, width, bottom=inside, color=colors["outside"], edgecolor="white",
               linewidth=0.6, hatch="////")
        ax.annotate(num(rebuilt, 2), (k - width / 2 - 0.02, rebuilt), xytext=(0, 2), textcoords="offset points",
                    ha="center", fontsize=7, color=MUTED)
        ax.annotate(num(inside + outside, 2), (k + width / 2 + 0.02, inside + outside), xytext=(0, 2),
                    textcoords="offset points", ha="center", fontsize=7, color=MUTED)
    ax.set_xticks(range(len(MODELS)), [STYLE[m]["label"] for m in MODELS])
    ax.tick_params(axis="x", length=0)
    ax.grid(axis="x", visible=False)
    ax.yaxis.set_major_formatter(_formatter())
    ax.set_ylabel("US$ nas horas da bateria")
    from matplotlib.patches import Patch
    top_legend(fig, [Patch(color=colors["rebuilt"], label="Reconstruído pelo uso registrado"),
                     Patch(color=colors["inside"], label="Cobrado (CUR): itens do modelo"),
                     Patch(facecolor=colors["outside"], edgecolor="white", hatch="////",
                           label="Cobrado (CUR): fora do modelo")], ncol=1)
    return save(fig, out / "fig-custo-cur.pdf")


def save(fig, path: Path) -> Path:
    import matplotlib.pyplot as plt

    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path)
    fig.savefig(path.with_suffix(".png"), dpi=200)
    plt.close(fig)
    return path


def build(analysis: Path, out: Path, pricing_dir: Path, raw: dict, burst_run: str, log=print) -> list[Path]:
    plt = setup_matplotlib()
    paths = [fig_arquitetura(plt, out, raw["region"]), fig_memoria(plt, analysis, out), *fig_percentis(plt, analysis, out),
             fig_percentis_medianos(plt, analysis, out), fig_decomposicao(plt, analysis, out),
             fig_coldstart_memoria(plt, analysis, out, burst_run), fig_coldstart_ociosidade(plt, analysis, out),
             fig_custo_milhao(plt, analysis, out), fig_custo_latencia(plt, analysis, out),
             fig_custo_mensal(plt, analysis, out, pricing_dir, raw),
             fig_custo_picos(plt, analysis, out, pricing_dir, raw), fig_custo_cur(plt, analysis, out)]
    for p in paths:
        log(p)
    return paths
