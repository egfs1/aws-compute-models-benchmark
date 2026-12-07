"""Modelo de custo, com o snapshot de precos real e testes sinteticos."""

from pathlib import Path

import pytest

from bench import cost_model as cm
from bench import pricing
from bench.config import load_raw

ROOT = Path(__file__).resolve().parents[2]
RAW = load_raw(ROOT / "config" / "experiment.yaml")
SNAP = pricing.load(ROOT / "pricing" / "snapshot-2026-11-15.json")
SETUP = cm.Setup.from_config(RAW)
# Uso da aba de custo-beneficio do PC, para conferir as contas com valores ja revisados.
PARAMS = cm.Params(
    billed_ms={(m, l): v for m in ("lambda", "lambda-pc") for l, v in
               (("ping", 2.02), ("cpu-media", 11.96), ("cpu-pesada", 52.06))},
    lcu_per_rps={(m, l): 0.001 for m in ("fargate", "ec2") for l in cm.LOADS},
)


@pytest.mark.parametrize("rate,n", [(1, 1), (5, 1), (9.09, 1), (9.1, 2), (10, 2), (25, 3), (50, 6), (100, 11), (200, 22)])
def test_ambientes_de_pc(rate, n):
    assert cm.pc_environments(rate) == n


@pytest.mark.parametrize("model", ["fargate", "ec2"])
def test_escada_reproduz_o_bloco_capacity(model):
    for load, by_rate in RAW["capacity"][model].items():
        for rate, tasks in by_rate.items():
            assert cm.container_tasks(model, load, rate, SETUP.target_cpu) == tasks, (model, load, rate)


@pytest.mark.parametrize("model,load,rate,expected", [
    ("lambda", "ping", 5, 16.31), ("lambda-pc", "ping", 5, 34.65), ("fargate", "ping", 5, 58.98), ("ec2", "ping", 5, 62.78),
    ("lambda", "cpu-pesada", 50, 349.76), ("lambda-pc", "cpu-pesada", 50, 380.77),
    ("fargate", "cpu-pesada", 50, 201.42), ("ec2", "cpu-pesada", 50, 141.74),
])
def test_custo_mensal_bate_com_a_planilha(model, load, rate, expected):
    # A duracao aqui tem 2 casas, e a da planilha nao: a 50 req/s, 0,005 ms de arredondamento valem US$ 0,02 no mes.
    assert cm.monthly(SNAP, SETUP, PARAMS, model, load, rate) == pytest.approx(expected, abs=0.03)


def test_custo_mensal_aplica_a_faixa_do_http_api():
    # 518,4 milhoes de requisicoes: 218,4 milhoes a US$ 0,90 em vez de US$ 1,00 por milhao.
    assert cm.monthly(SNAP, SETUP, PARAMS, "lambda", "ping", 200) == pytest.approx(652.23 - 21.84, abs=0.02)


def test_intervalo_da_mediana_com_10_valores():
    low, high, coverage = cm.median_interval([float(x) for x in range(10, 0, -1)])
    assert (low, high) == (2.0, 9.0) and coverage == pytest.approx(0.9785, abs=0.0001)


def _meta(model, load="ping", rate=10, run="bateria/j1", attempt=0, valid=True, **capacity):
    return {"run_id": run, "window": "manha", "test_id": f"{model}-{attempt}", "target": {"model": model}, "load": load,
            "rate": rate, "attempt": attempt, "valid": valid, "measure": {}, "capacity": capacity}


def test_usa_a_ultima_tentativa_valida_e_avisa_o_que_falta():
    tests = [(_meta("lambda", attempt=0), {"billed_duration_ms_mean": 9.0}, None),
             (_meta("lambda", attempt=1), {"billed_duration_ms_mean": 3.0}, None),
             (_meta("lambda", attempt=2, valid=False), {"billed_duration_ms_mean": 7.0}, None),
             (_meta("fargate", valid=False, tasks=1), None, None),
             (_meta("ec2", tasks=1), None, None)]
    rows, warnings = cm.rows_from_tests(tests, SNAP, SETUP)
    by_model = {r.model: r for r in rows}
    assert by_model["lambda"].billed_ms_mean == 3.0 and "fargate" not in by_model
    assert by_model["ec2"].usd_per_million is None
    assert any("fargate" in w for w in warnings) and any("ConsumedLCUs" in w for w in warnings)


def test_lcu_medida_e_transbordo():
    cw = {"summary": {"alb:ConsumedLCUs:Sum": {"points": 2, "sum": 0.004}}}
    rows, _ = cm.rows_from_tests([(_meta("fargate", tasks=2), None, cw)], SNAP, SETUP)
    assert rows[0].lcu_per_hour == pytest.approx(0.12)
    assert rows[0].usd_per_hour == pytest.approx(cm.container_hour(SNAP, SETUP, "fargate", 2, 0.12))
    cw = {"summary": {"lambda-alias:ProvisionedConcurrencySpilloverInvocations:Sum[x]": {"sum": 10.0},
                      "lambda-alias:ProvisionedConcurrencyInvocations:Sum[x]": {"sum": 90.0}}}
    rows, _ = cm.rows_from_tests([(_meta("lambda-pc"), {"billed_duration_ms_mean": 10.0}, cw)], SNAP, SETUP)
    assert rows[0].spillover_fraction == pytest.approx(0.1) and rows[0].pc_environments == 2
    assert rows[0].usd_per_hour > cm.pc_hour(SNAP, SETUP, 10, 10.0, 0.0)


def test_ponto_de_equilibrio_e_limite_do_pc():
    even, limits = cm.breakeven(SNAP, SETUP, PARAMS, max_rate=60, step=0.05)
    by = {(e["load"], e["model"]): e for e in even}
    ec2 = by[("ping", "ec2")]
    assert ec2["stays_cheaper_rate"] == pytest.approx(19.25, abs=0.1)
    assert by[("ping", "lambda-pc")]["first_cheaper_rate"] is None
    assert limits["ping"] == pytest.approx(9.05, abs=0.05)
    assert limits["cpu-pesada"] == pytest.approx(7.5, abs=0.06)


def test_sensibilidade_ao_alvo_de_cpu():
    rows = cm.target_sensitivity(SNAP, SETUP, PARAMS, max_rate=60, step=0.05)
    assert sorted({r["target_cpu"] for r in rows}) == [0.4, 0.6, 0.8]
    by = {(r["target_cpu"], r["load"], r["model"]): r for r in rows}
    # Alvo maior: menos tarefas, o conteiner fica mais barato que a Lambda mais cedo; alvo menor, mais tarde.
    fargate = [by[(t, "cpu-pesada", "fargate")]["stays_cheaper_rate"] for t in (0.4, 0.6, 0.8)]
    assert fargate[0] > fargate[1] > fargate[2]
    # No EC2 uma instancia ja cruza a Lambda em 9 req/s com 60% ou 80%; com 40% a segunda instancia entra antes.
    ec2 = [by[(t, "cpu-pesada", "ec2")]["stays_cheaper_rate"] for t in (0.4, 0.6, 0.8)]
    assert ec2[0] > ec2[1] == ec2[2]
    assert by[(0.6, "ping", "ec2")]["stays_cheaper_rate"] == pytest.approx(19.25, abs=0.1)
    # No ping uma tarefa da conta de tudo: o alvo nao muda nada.
    assert len({by[(t, "ping", "ec2")]["stays_cheaper_rate"] for t in (0.4, 0.6, 0.8)}) == 1
    pc = [by[(t, "cpu-pesada", "ec2")]["pc_limit_rate"] for t in (0.4, 0.6, 0.8)]
    assert pc[0] >= pc[1] >= pc[2]


def test_pico_dimensiona_pc_e_conteineres_e_nao_muda_a_lambda():
    for load in cm.LOADS:
        for model in cm.MODELS:
            assert cm.monthly(SNAP, SETUP, PARAMS, model, load, 7, peak=1) == cm.monthly(SNAP, SETUP, PARAMS, model, load, 7)
        assert cm.monthly(SNAP, SETUP, PARAMS, "lambda", load, 7, peak=5) == cm.monthly(SNAP, SETUP, PARAMS, "lambda", load, 7)
    # Media de 10 req/s com pico de 5x: o PC precisa de 55 ambientes, como em 50 req/s uniforme; o volume e o de 10.
    pc = cm.monthly(SNAP, SETUP, PARAMS, "lambda-pc", "ping", 10, peak=5)
    assert pc - cm.monthly(SNAP, SETUP, PARAMS, "lambda-pc", "ping", 10) == pytest.approx(
        (cm.pc_environments(50) - cm.pc_environments(10)) * SETUP.gb * 3600 * cm.HOURS_PER_MONTH
        * pricing.price(SNAP, "lambda.pc_gb_second"))
    # Conteiner: as tarefas do pico, com as LCUs do volume medio.
    tasks = cm.container_tasks("ec2", "cpu-pesada", 50, SETUP.target_cpu)
    assert cm.monthly(SNAP, SETUP, PARAMS, "ec2", "cpu-pesada", 10, peak=5) == pytest.approx(
        cm.HOURS_PER_MONTH * cm.container_hour(SNAP, SETUP, "ec2", tasks, 0.001 * 10))


def test_sensibilidade_a_picos():
    rows = cm.peak_sensitivity(SNAP, SETUP, PARAMS, max_rate=60, step=0.05)
    assert sorted({r["peak"] for r in rows}) == [1, 2, 5]
    by = {(r["peak"], r["load"], r["model"]): r for r in rows}
    assert by[(1, "ping", "ec2")]["stays_cheaper_rate"] == pytest.approx(19.25, abs=0.1)
    # No ping uma tarefa aguenta o pico: o ponto de equilibrio dos conteineres nao muda; o limite do PC cai.
    assert len({by[(p, "ping", "ec2")]["stays_cheaper_rate"] for p in (1, 2, 5)}) == 1
    pc = [by[(p, "ping", "ec2")]["pc_limit_rate"] for p in (1, 2, 5)]
    assert pc[0] > pc[1] > pc[2]
    # Na CPU pesada, o pico de 2x empurra o equilibrio para cima; com 5x uma instancia atende tao pouco em media que
    # a Lambda fica mais barata em toda a faixa.
    ec2 = [by[(p, "cpu-pesada", "ec2")]["stays_cheaper_rate"] for p in (1, 2)]
    assert ec2[0] < ec2[1]
    assert by[(5, "cpu-pesada", "ec2")]["first_cheaper_rate"] is None
    assert by[(5, "cpu-pesada", "fargate")]["first_cheaper_rate"] is None


def _rows():
    rows = []
    for load in cm.LOADS:
        for rate in (5, 200):
            for i in range(3):
                for model in cm.MODELS:
                    tasks = cm.container_tasks(model, load, rate, SETUP.target_cpu) if model in ("fargate", "ec2") else None
                    billed = PARAMS.billed_ms.get((model, load))
                    lcu = 0.0015 * rate if tasks else None
                    spill = 0.0 if model == "lambda-pc" else None
                    hourly = {"lambda": lambda: cm.lambda_hour(SNAP, SETUP, rate, billed),
                              "lambda-pc": lambda: cm.pc_hour(SNAP, SETUP, rate, billed),
                              "fargate": lambda: cm.container_hour(SNAP, SETUP, model, tasks, lcu),
                              "ec2": lambda: cm.container_hour(SNAP, SETUP, model, tasks, lcu)}[model]()
                    rows.append(cm.Row(f"bateria/j{i}", "manha", f"{model}-{load}-{rate}", model, load, rate, billed,
                                       cm.pc_environments(rate) if model == "lambda-pc" else None, spill, tasks, lcu,
                                       hourly, hourly / (rate * 3600) * 1e6))
    return rows


def test_ipv4_por_tarefa_soma_meio_centavo_por_hora():
    with_ip = cm.replace(SETUP, task_ipv4=True)
    diff = cm.container_hour(SNAP, with_ip, "fargate", 17, 0.3) - cm.container_hour(SNAP, SETUP, "fargate", 17, 0.3)
    assert diff == pytest.approx(17 * 0.005)
    by_scenario, even = cm.ipv4_sensitivity(SNAP, SETUP, PARAMS, _rows(), max_rate=40, step=0.05)
    assert {r["model"] for r in by_scenario} == {"fargate", "ec2"} and all(r["ratio"] > 1 for r in by_scenario)
    stays = {(e["task_ipv4"], e["load"], e["model"]): e["stays_cheaper_rate"] for e in even}
    assert stays[(True, "ping", "ec2")] > stays[(False, "ping", "ec2")]


def test_sem_api_gateway_a_lambda_fica_mais_barata_e_o_equilibrio_sobe():
    without = cm.replace(SETUP, api_gateway=False)
    diff = cm.lambda_hour(SNAP, SETUP, 10, 2.0) - cm.lambda_hour(SNAP, without, 10, 2.0)
    assert diff == pytest.approx(36000 * cm.price(SNAP, "apigw.http_request"))
    stays = {(e["api_gateway"], e["load"], e["model"]): e["stays_cheaper_rate"]
             for e in cm.apigw_sensitivity(SNAP, SETUP, PARAMS, max_rate=200, step=0.1)}
    assert stays[(False, "ping", "fargate")] > stays[(True, "ping", "fargate")]


def test_duas_tarefas_no_minimo_dobram_o_custo_fixo_e_sobem_o_equilibrio():
    two = cm.replace(SETUP, min_tasks=2)
    one_task = cm.monthly(SNAP, SETUP, PARAMS, "fargate", "ping", 5)
    assert cm.monthly(SNAP, two, PARAMS, "fargate", "ping", 5) > one_task
    # com muitas tarefas o minimo nao pesa
    assert cm.monthly(SNAP, two, PARAMS, "fargate", "cpu-pesada", 200) ==         pytest.approx(cm.monthly(SNAP, SETUP, PARAMS, "fargate", "cpu-pesada", 200))
    stays = {(e["min_tasks"], e["load"], e["model"]): e["stays_cheaper_rate"]
             for e in cm.min_tasks_sensitivity(SNAP, SETUP, PARAMS, max_rate=200, step=0.1)}
    assert stays[(2, "ping", "fargate")] > stays[(1, "ping", "fargate")]


def test_pc_com_o_n_dos_testes_so_muda_as_taxas_baixas():
    out = {(r["load"], r["rate"]): r for r in cm.pc_fixed_sensitivity(SNAP, SETUP, _rows(), 22)}
    assert out[("ping", 200)]["ratio"] == pytest.approx(1)
    assert out[("ping", 5)]["environments"] == 1 and out[("ping", 5)]["ratio"] > 10


def test_le_o_tests_csv_de_volta(tmp_path):
    rows = _rows()
    cm._write_csv(tmp_path / "tests.csv", [cm.asdict(r) for r in rows])
    assert cm.rows_from_csv(tmp_path / "tests.csv") == rows


def test_memoria_do_piloto_move_o_ponto_de_equilibrio():
    pilot = [{"memory_mb": m, "load": l, "billed_ms_mean": v} for m, ds in
             (("1024", (2.02, 12.04, 80.76)), ("1769", (2.02, 11.96, 52.06))) for l, v in zip(cm.LOADS, ds)]
    out = {(r["memory_mb"], r["load"], r["model"]): r for r in
           cm.memory_sensitivity(SNAP, SETUP, PARAMS, pilot, max_rate=40, step=0.05)}
    assert all(m != "lambda-pc" for _, _, m in out)
    base, _ = cm.breakeven(SNAP, SETUP, PARAMS, max_rate=40, step=0.05)
    same = {(e["load"], e["model"]): e["stays_cheaper_rate"] for e in base}
    assert out[(1769, "ping", "ec2")]["stays_cheaper_rate"] == same[("ping", "ec2")]
    # A Lambda de 1024 MB e mais barata, entao o conteiner so compensa em taxas maiores.
    assert out[(1024, "cpu-media", "ec2")]["stays_cheaper_rate"] > same[("cpu-media", "ec2")]
