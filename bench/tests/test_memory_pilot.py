"""Criterio do piloto de memoria, com dados sinteticos."""

import json
from pathlib import Path

import pytest

from bench import memory_pilot as mp
from bench import pricing

OFFERS = json.loads((Path(__file__).parent / "data" / "offers-2026-11.json").read_text(encoding="utf8"))
SNAP = pricing.build_snapshot(OFFERS, today="2026-11-15")


def test_custo_por_milhao():
    # 1769 MB, 10 ms cobrados: 0,01 s x 1,7275 GB x 0,0000166667 x 1e6 = 0,2879; + 0,20 + 1,00
    c = mp.lambda_cost_per_million(SNAP, 10.0, 1769)
    assert c["compute"] == pytest.approx(0.01 * 1769 / 1024 * 0.0000166667 * 1e6)
    assert c["request"] == pytest.approx(0.20)
    assert c["api"] == pytest.approx(1.00)
    assert c["total"] == pytest.approx(c["compute"] + 1.20)


def _test(run, mem, load, rate, p95, billed, valid=True, attempt=0):
    meta = {
        "run_id": run, "window": run.split("-")[-1], "test_id": f"{mem}-{load}-{rate}-{attempt}",
        "target": {"model": "lambda", "memory_mb": mem}, "load": load, "rate": rate, "valid": valid,
        "attempt": attempt, "measure": {},
        "wrk2": {"requests": rate * 180, "percentiles_ms": {"p50": p95 / 2, "p95": p95, "p99": p95 * 1.5}},
    }
    return meta, {"billed_duration_ms_mean": billed, "cold_starts": 0}


def test_usa_a_repeticao_valida_e_avisa_o_que_falta():
    tests = [
        _test("r-manha", 128, "ping", 5, 300, 10, valid=False),
        _test("r-manha", 128, "ping", 5, 40, 10, attempt=1),  # refeito e valido
        _test("r-manha", 128, "ping", 50, 999, 10, valid=False),  # nunca valido
    ]
    rows, warnings = mp.rows_from_tests(tests, SNAP)
    assert [(r.rate, r.p95_ms) for r in rows] == [(5, 40)]
    assert any("50 rps sem teste valido" in w for w in warnings)


def _scen(m, p95s, cost):
    return [mp.Scenario(m, "ping", rate, 3, p, cost) for rate, p in zip((5, 50), p95s)]


def test_vence_a_mais_barata_que_cumpre_em_todos():
    s = _scen(128, [80, 150], 1.3) + _scen(512, [40, 90], 1.4) + _scen(1769, [20, 30], 1.6)
    c = mp.choose(s, 100)
    assert c["memory_mb"] == 512
    assert "mais barata" in c["rule"]


def test_sensibilidade_muda_com_o_limite():
    s = _scen(128, [80, 150], 1.3) + _scen(512, [40, 90], 1.4) + _scen(1769, [20, 30], 1.6)
    assert mp.choose(s, 200)["memory_mb"] == 128
    assert mp.choose(s, 50)["memory_mb"] == 1769


def test_nenhuma_cumpre_vence_a_que_cumpre_em_mais_e_empate_pela_mais_barata():
    s = _scen(128, [120, 150], 1.3) + _scen(512, [90, 150], 1.5) + _scen(1024, [80, 130], 1.4)
    c = mp.choose(s, 100)
    assert c["memory_mb"] == 1024
    assert "nenhuma cumpre" in c["rule"]


def test_cenario_sem_dados_conta_como_fora_do_limite():
    s = _scen(512, [40, None], 1.4) + _scen(1769, [20, 30], 1.6)
    assert mp.choose(s, 100)["memory_mb"] == 1769


def test_mediana_das_tres_janelas():
    tests = [_test(f"r-{w}", 512, "ping", 5, p95, b) for w, p95, b in (("manha", 30, 8), ("tarde", 90, 9), ("noite", 50, 30))]
    rows, _ = mp.rows_from_tests(tests, SNAP)
    [scen] = mp.aggregate(rows, [512], ["ping"], [5])
    assert scen.repetitions == 3
    assert scen.p95_median_ms == 50
    assert scen.cost_median == pytest.approx(mp.lambda_cost_per_million(SNAP, 9, 512)["total"])


def test_pareto():
    assert mp.pareto([(1.0, 100), (1.2, 50), (1.5, 60), (2.0, 20)]) == [True, True, False, True]


def test_analise_completa_grava_tabelas_e_figura(tmp_path):
    tests = []
    for w in ("manha", "tarde", "noite"):
        for mem, p95, billed in ((128, 120, 40), (1769, 25, 6)):
            for load in ("ping", "cpu-media"):
                for rate in (5, 50):
                    tests.append(_test(f"r-{w}", mem, load, rate, p95, billed))
    res = mp.analyze(tests, SNAP, "snapshot-2026-11-15.json", ["r-manha", "r-tarde", "r-noite"],
                     [128, 1769], ["ping", "cpu-media"], [5, 50], tmp_path)
    assert res["chosen_memory_mb"] == 1769
    for name in ("rows.csv", "scenarios.csv", "choice.json", "memory-pilot.svg", "summary.md"):
        assert (tmp_path / name).exists(), name
    svg = (tmp_path / "memory-pilot.svg").read_text(encoding="utf8")
    assert svg.startswith("<svg") and "1769 MB" in svg and "stroke-dasharray" in svg
    assert "1769 MB" in (tmp_path / "summary.md").read_text(encoding="utf8")
