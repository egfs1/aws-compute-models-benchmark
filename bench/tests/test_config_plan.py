from collections import Counter
from pathlib import Path

import pytest

from bench.config import load_raw, resolve_profile
from bench.plan import Target, build_plan, targets_of

CONFIG = Path(__file__).resolve().parents[2] / "config" / "experiment.yaml"


@pytest.fixture(scope="module")
def raw():
    return load_raw(CONFIG)


def test_ensaio_reduz_tudo(raw):
    p = resolve_profile(raw, "ensaio-lambda")
    assert p.models == ("lambda",)
    assert p.memories_mb == (128, 1769)
    assert set(p.loads) == {"ping", "cpu-media"}
    assert p.rates == (5, 50)
    assert (p.warmup_s, p.duration_s, p.pause_s) == (5, 60, 2)
    assert (p.wrk2.calibration_s, p.wrk2.timeout_s) == (10, 30)
    assert p.is_ensaio


def test_piloto_usa_todas_as_memorias_e_os_18_cenarios(raw):
    p = resolve_profile(raw, "piloto-memoria")
    assert p.memories_mb == tuple(raw["lambda"]["memories_mb"])
    assert len(p.loads) * len(p.rates) == 18
    assert (p.warmup_s, p.duration_s, p.pause_s) == (30, 180, 10)
    assert not p.is_ensaio


def test_perfil_inexistente(raw):
    with pytest.raises(ValueError, match="nao existe"):
        resolve_profile(raw, "nada")


def test_memoria_fora_da_stack_e_recusada(raw):
    raw = {**raw, "bench": {**raw["bench"], "profiles": {"x": {"models": ["lambda"], "memories_mb": [3008]}}}}
    with pytest.raises(ValueError, match="fora de lambda.memories_mb"):
        resolve_profile(raw, "x")


def test_ensaio_tem_8_testes(raw):
    plan = build_plan(resolve_profile(raw, "ensaio-lambda"), "2026-11-16", "manual")
    assert len(plan) == 8
    assert [t.position for t in plan] == list(range(1, 9))
    assert len({t.test_id for t in plan}) == 8


def test_piloto_tem_90_testes_por_janela(raw):
    plan = build_plan(resolve_profile(raw, "piloto-memoria"), "2026-11-19", "manha")
    assert len(plan) == 5 * 18
    assert Counter(t.target.memory_mb for t in plan) == {m: 18 for m in raw["lambda"]["memories_mb"]}


def test_mesma_semente_mesma_ordem(raw):
    p = resolve_profile(raw, "piloto-memoria")
    a = [t.test_id for t in build_plan(p, "2026-11-19", "manha")]
    b = [t.test_id for t in build_plan(p, "2026-11-19", "manha")]
    assert a == b


def test_janelas_diferentes_sorteiam_ordens_diferentes(raw):
    p = resolve_profile(raw, "piloto-memoria")
    manha = [t.test_id.split("-", 1)[1] for t in build_plan(p, "2026-11-19", "manha")]
    tarde = [t.test_id.split("-", 1)[1] for t in build_plan(p, "2026-11-19", "tarde")]
    assert manha != tarde
    assert sorted(manha) == sorted(tarde)


def test_blocos_nao_se_misturam(raw):
    """Cada alvo roda num bloco continuo: o PC fica ligado so no trecho dele."""
    plan = build_plan(resolve_profile(raw, "piloto-memoria"), "2026-11-19", "noite")
    keys = [t.target.key for t in plan]
    changes = sum(1 for a, b in zip(keys, keys[1:]) if a != b)
    assert changes == len(set(keys)) - 1


def test_conteineres_agrupados_pela_capacidade(raw):
    raw = {**raw, "lambda_pc": {**raw["lambda_pc"], "memories_mb": [1024]}}
    p = resolve_profile(raw, "bateria")
    capacity = {"fargate": {"ping": {200: 2}, "cpu-media": {100: 2, 200: 3}, "cpu-pesada": {50: 2, 100: 4, 200: 7}}}
    plan = build_plan(p, "2026-11-21", "manha", capacity)
    fargate = [t.capacity for t in plan if t.target.model == "fargate"]
    # grupos continuos: cada capacidade aparece num trecho so
    changes = sum(1 for a, b in zip(fargate, fargate[1:]) if a != b)
    assert changes == len(set(fargate)) - 1
    assert all(t.capacity is None for t in plan if t.target.model.startswith("lambda"))


def test_lambda_pc_exige_memoria_escolhida(raw):
    raw = {**raw, "lambda_pc": {**raw["lambda_pc"], "memories_mb": []}}
    with pytest.raises(ValueError, match="lambda_pc.memories_mb"):
        targets_of(resolve_profile(raw, "bateria"))


def test_bateria_usa_so_a_memoria_escolhida(raw):
    keys = [t.key for t in targets_of(resolve_profile(raw, "bateria"))]
    assert sorted(keys) == ["ec2", "fargate", "lambda-1769", "lambda-pc-1769"]


def test_ec2_intel_vai_aos_pares(raw):
    from bench.plan import Target, capacity_for
    t = Target("ec2-intel")
    assert capacity_for(t, "ping", 5, {}, per_instance=2) == 2, "sem valor, uma instancia cheia"
    assert capacity_for(t, "cpu-pesada", 200, {"ec2-intel": {"cpu-pesada": {200: 12}}}, per_instance=2) == 12
    with pytest.raises(ValueError, match="multiplo"):
        capacity_for(t, "cpu-pesada", 200, {"ec2-intel": {"cpu-pesada": {200: 11}}}, per_instance=2)
    plan = build_plan(resolve_profile(raw, "piloto-capacidade-intel"), "2026-11-17", "manual")
    assert {t.capacity for t in plan} == {2}


def test_alvo_key():
    assert Target("lambda", 512).key == "lambda-512"
    assert Target("fargate").key == "fargate"
