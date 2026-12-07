"""Analise de latencia: estatistica com valores conhecidos e o caminho inteiro com dados sinteticos."""

import csv
import math
import random

import pytest

from bench import latency as lat


def test_distribuicao_exata_de_u():
    counts = lat._u_counts(10, 10)
    assert sum(counts) == math.comb(20, 10)
    assert counts == counts[::-1]


@pytest.mark.parametrize("n,expected", [(5, 2 / 252), (10, 2 / 184756)])
def test_mann_whitney_exato_com_grupos_separados(n, expected):
    x, y = list(range(1, n + 1)), list(range(n + 1, 2 * n + 1))
    u, p, exact = lat.mann_whitney(x, y)
    assert u == 0 and exact and p == pytest.approx(expected)
    assert lat.mann_whitney(y, x)[1] == pytest.approx(expected)


def test_mann_whitney_com_empates_usa_a_aproximacao_normal():
    x, y = [1.0, 2.0, 2.0, 3.0, 4.0], [2.0, 3.0, 5.0, 6.0, 7.0]
    u, p, exact = lat.mann_whitney(x, y)
    assert not exact and 0 < p < 1
    assert lat.mann_whitney(y, x)[1] == pytest.approx(p)
    assert lat.mann_whitney([1.0] * 4, [1.0] * 4)[1] == 1.0


def test_delta_de_cliff_e_magnitude():
    assert lat.cliff_delta([1, 2], [3, 4]) == -1
    assert lat.cliff_delta([3, 4], [1, 2]) == 1
    assert lat.cliff_delta([1, 2], [1, 2]) == 0
    assert [lat.cliff_magnitude(d) for d in (0.1, -0.2, 0.4, -0.9)] == ["desprezivel", "pequeno", "medio", "grande"]


def test_holm():
    assert lat.holm([0.01, 0.04, 0.03, 0.005]) == pytest.approx([0.03, 0.06, 0.06, 0.02])


def test_kruskal_exato_com_periodos_separados():
    # Postos 1-3, 4-6 e 7-10: H = 12/110 x (36/3 + 225/3 + 1156/4) - 33. So as 6 ordens dos tres blocos
    # consecutivos alcancam a mesma estatistica, entre 10!/(3! 3! 4!) = 4200 reparticoes.
    h, p = lat.kruskal_exact([[1, 2, 3], [4, 5, 6], [7, 8, 9, 10]])
    assert h == pytest.approx(12 / 110 * (12 + 75 + 289) - 33)
    assert p == pytest.approx(6 / 4200)


def test_kruskal_sem_diferenca():
    assert lat.kruskal_exact([[5, 5], [5, 5], [5]]) == (0.0, 1.0)
    h, p = lat.kruskal_exact([[1, 6, 7], [2, 5, 8], [3, 4, 9, 10]])
    assert p > 0.5


def test_bootstrap_e_reproduzivel_e_fica_dentro_dos_dados():
    xs = [float(x) for x in (3, 9, 4, 7, 5, 6, 8, 2, 10, 1)]
    a = lat.bootstrap_median(xs, random.Random("s"), 2000)
    assert a == lat.bootstrap_median(xs, random.Random("s"), 2000)
    assert 1 <= a[0] < 5.5 < a[1] <= 10


def test_soma_dos_espectros_e_curva():
    a = [(1.0, 0.0, 1), (2.0, 0.5, 5), (4.0, 1.0, 10)]
    b = [(2.0, 0.0, 2), (8.0, 1.0, 10)]
    merged = lat.merge_spectra([a, b])
    assert merged == [(1.0, 1), (2.0, 6), (4.0, 5), (8.0, 8)]
    assert dict(lat.curve(merged, (0.0, 0.35, 0.6, 0.65, 1.0))) == {0.0: 1.0, 0.35: 2.0, 0.6: 4.0, 0.65: 8.0, 1.0: 8.0}


# ---------------------------------------------------------------- caminho inteiro

WINDOWS = ["manha"] * 3 + ["tarde"] * 3 + ["noite"] * 4
BASE = {"lambda": 40.0, "lambda-pc": 38.0, "fargate": 6.0, "ec2": 5.0}


def _wrk2_text(p50):
    return "\n".join([
        "  Detailed Percentile spectrum:",
        "       Value   Percentile   TotalCount 1/(1-Percentile)",
        "",
        f"  {p50 / 2:10.3f}     0.000000            1         1.00",
        f"  {p50:10.3f}     0.500000          450         2.00",
        f"  {p50 * 3:10.3f}     1.000000          900          inf",
        f"#[Mean    =   {p50:10.3f}, StdDeviation   =        1.000]",
        f"#[Max     =   {p50 * 3:10.3f}, Total count    =          900]",
        "----------------------------------------------------------",
        "  900 requests in 180.00s, 100.00KB read",
        "Requests/sec:      5.00",
    ])


def _test(i, window, model, load="ping", rate=5, attempt=0, valid=True, p50=None, ensaio=False):
    p50 = p50 if p50 is not None else BASE[model] + 0.1 * i
    meta = {"run_id": f"bateria/2026-11-{17 + i // 3:02d}-{window}-{i}", "window": window,
            "test_id": f"{model}-{load}-{rate}-{attempt}", "target": {"model": model}, "load": load, "rate": rate,
            "attempt": attempt, "valid": valid, "ensaio": ensaio, "measure": {}, "problems": [] if valid else ["x"],
            "wrk2": {"requests": 900, "errors": 0, "mean_ms": p50,
                     "percentiles_ms": {"p50": p50, "p90": p50 * 1.5, "p95": p50 * 2, "p99": p50 * 3,
                                        "p99.9": p50 * 3, "max": 600.0 if model == "lambda" and i == 0 else p50 * 3}}}
    coll = {"cold_starts": 1} if model.startswith("lambda") else None
    return meta, coll, None, _wrk2_text(p50)


def _battery():
    tests = [_test(i, w, m) for i, w in enumerate(WINDOWS) for m in BASE]
    tests.append(_test(0, "manha", "fargate", attempt=1, valid=False, p50=99.0))  # refeita e invalida: fica fora
    tests.append(_test(0, "manha", "ec2", ensaio=True))
    return tests


def test_linhas_usam_a_ultima_tentativa_valida():
    tests = _battery()
    tests.append(_test(1, "manha", "ec2", attempt=1, p50=7.5))
    rows, spectra, warnings, exclusions = lat.rows_from_tests(tests)
    assert len(rows) == 40 and not warnings
    ec2_w1 = next(r for r in rows if r.model == "ec2" and r.run_id.endswith("-1"))
    assert ec2_w1.p50 == 7.5 and ec2_w1.attempt == 1
    assert {(e["model"], e["valid"]) for e in exclusions} == {("fargate", False), ("ec2", True)}
    assert len(spectra[("lambda", "ping", 5)]) == 10


def test_falta_de_teste_valido_e_de_espectro_vira_aviso():
    meta, coll, cw, _ = _test(0, "manha", "ec2", valid=False)
    rows, _, warnings, _ = lat.rows_from_tests([(meta, coll, cw, None), (*_test(0, "manha", "fargate")[:3], None)])
    assert [r.model for r in rows] == ["fargate"]
    assert any("ec2 ping 5 req/s sem teste valido" in w for w in warnings)
    assert any("sem wrk2.txt" in w for w in warnings)


def test_analise_inteira(tmp_path):
    summary = lat.analyze(_battery(), [f"r{i}" for i in range(10)], tmp_path, resamples=200)
    text = summary.read_text(encoding="utf8")
    assert "10 janelas, 40 testes usados" in text and "2 tentativas fora" not in text
    with open(tmp_path / "comparisons.csv", encoding="utf8") as f:
        comp = list(csv.DictReader(f))
    assert len(comp) == 6 * 3
    pair = next(c for c in comp if c["model_a"] == "lambda" and c["model_b"] == "ec2" and c["percentile"] == "p99")
    assert pair["significant"] == "True" and pair["faster"] == "ec2" and pair["magnitude"] == "grande"
    with open(tmp_path / "scenarios.csv", encoding="utf8") as f:
        scen = {(s["model"], s["percentile"]): s for s in csv.DictReader(f)}
    s = scen[("ec2", "p50")]
    assert float(s["low_ms"]) <= float(s["median_ms"]) <= float(s["high_ms"]) and s["n"] == "10"
    assert scen[("lambda", "p50")]["cold_starts_total"] == "10"
    with open(tmp_path / "peaks.csv", encoding="utf8") as f:
        peak = {p["model"]: p for p in csv.DictReader(f)}
    assert peak["lambda"]["max_above"] == "1" and peak["ec2"]["max_above"] == "0"
    with open(tmp_path / "periods.csv", encoding="utf8") as f:
        per = list(csv.DictReader(f))
    assert len(per) == 4 * 2 and {p["n_noite"] for p in per} == {"4"}
    with open(tmp_path / "spectra.csv", encoding="utf8") as f:
        curve = [c for c in csv.DictReader(f) if c["model"] == "ec2"]
    assert curve[-1]["percentile"] == "1.0" and curve[0]["samples"] == "9000"
    for name in ("tests.csv", "exclusions.csv", "parameters.json"):
        assert (tmp_path / name).exists()
