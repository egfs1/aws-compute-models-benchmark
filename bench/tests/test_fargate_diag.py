import json

import pytest

from bench import fargate_diag as fd
from bench.config import find_config, load_raw

RAW = {
    "bench": {"loads": {"cpu-media": "/cpu?n=1"}},
    "fargate_diag": {"measure_min": 8, "variants": {"v1": {}, "v2m": {"monitor": True}},
                     "steps": [{"load": "cpu-media", "rate": 200, "variants": ["v1", "v2m"]},
                               {"load": "cpu-media", "rate": 200, "variants": ["v2m", "v1"]}]},
}
MIN = 60_000


def test_plano_numera_as_etapas_na_ordem():
    assert [s.name for s in fd.plan(RAW)] == ["00-v1-cpu-media-200rps", "01-v2m-cpu-media-200rps",
                                             "02-v2m-cpu-media-200rps", "03-v1-cpu-media-200rps"]
    bad = {**RAW, "fargate_diag": {**RAW["fargate_diag"], "steps": [{"load": "cpu-media", "rate": 1, "variants": ["x"]}]}}
    with pytest.raises(ValueError):
        fd.plan(bad)


def test_plano_do_experimento_cabe_em_duas_horas():
    raw = load_raw(find_config())
    assert len(fd.plan(raw)) == 8
    assert fd.total_minutes(raw) < 120
    # Os nomes viram saidas da stack (ServiceName<variante>), que so aceitam letras e numeros.
    assert all(v.isalnum() for v in raw["fargate_diag"]["variants"])


def test_virada_do_minuto():
    assert fd.in_boundary(MIN - 500) and fd.in_boundary(MIN + 4000)
    assert not fd.in_boundary(MIN + 6000) and not fd.in_boundary(MIN - 1500)


def test_viradas_com_pausa_por_tarefa():
    recs = [(MIN + s * 1000.0, 12.0, ip) for s in range(0, 120) for ip in ("a", "b")]
    recs += [(MIN * 2 + 500.0, 800.0, "a"), (MIN * 2 + 900.0, 400.0, "a"), (MIN * 2 + 30_000.0, 150.0, "b")]
    s = fd.boundary_stats(recs, MIN + 2000, MIN * 3 + 10_000, 100.0)
    # Viradas completas na janela: minutos 2 e 3, nas duas tarefas; so a tarefa a parou, e uma vez.
    assert (s["boundaries"], s["boundaries_with_pause"]) == (4, 1)
    assert s["slow"] == 3 and s["slow_in_boundary_pct"] == pytest.approx(200 / 3)
    assert s["max_ms"] == 800.0


def test_monitor_ignora_o_que_nao_e_dele():
    start, rows = fd.parse_monitor([
        ("app/1", "servidor no ar"), ("app/1", json.dumps({"diag": "start", "vcpus_seen": 2})),
        ("app/1", '{"diag": quebrado'), ("app/1", json.dumps({"diag": "s", "t": 1}))])
    assert start["app/1"]["vcpus_seen"] == 2 and len(rows["app/1"]) == 1


def test_contadores_separam_pausa_de_normal():
    base = dict(diag="s", t=MIN + 30_000, drift=1, main_lag=30, user=55, sys=5, irq=0, idle=40, iowait=0, steal=0, self=50,
                throttled_us=0, main_delay_us=1000, mon_delay_us=10, psi_cpu_us=0, psi_mem_us=0, psi_io_us=0)
    rows = [base, {**base, "t": MIN * 2 + 1000, "main_lag": 800, "drift": 700, "steal": 60, "throttled_us": 5000}]
    c = fd.counter_stats(rows, 2)
    assert c["paused_seconds"] == 1 and c["paused_in_boundary"] == 1
    assert c["paused"]["steal_j"] == 60 and c["normal"]["steal_j"] == 0
    assert c["paused"]["throttled_ms"] == 5 and c["normal"]["others_j"] == 10


def test_steal_na_virada_e_fora():
    secs = [{"t": MIN + 2000, "steal": 60}, {"t": MIN + 3000, "steal": 20}, {"t": MIN + 30_000, "steal": 1}]
    assert fd.steal_stats(secs) == {"steal_boundary_ms": 400, "steal_boundary_max_ms": 600,
                                    "steal_outside_ms": 10, "steal_outside_max_ms": 10}
    assert fd.steal_stats([])["steal_boundary_ms"] == ""


def test_saida_da_medicao_nao_e_a_do_aquecimento(monkeypatch):
    # O nome da medicao e prefixo do nome do aquecimento, e a listagem do S3 traz o aquecimento antes.
    files = {"ssm/fargate-diag/r/etapa-aquecimento/x/stdout": "T0=1\nT1=2\naquecimento",
             "ssm/fargate-diag/r/etapa/x/stdout": "T0=3\nT1=4\nmedicao"}

    class Ssm:
        class exceptions:
            InvocationDoesNotExist = KeyError

        def send_command(self, **k):
            return {"Command": {"CommandId": "c"}}

        def get_command_invocation(self, **k):
            return {"Status": "Success"}

    class Cloud:
        ssm, results_bucket = Ssm(), "b"

        def output(self, *a):
            return "i"

        def list_keys(self, bucket, prefix):
            return sorted(k for k in files if k.startswith(prefix))

        def get_text(self, bucket, key):
            return files[key]

    monkeypatch.setattr(fd.time, "sleep", lambda s: None)
    run = fd.DiagRun.__new__(fd.DiagRun)
    run.cloud, run.run_id = Cloud(), "r"
    run.wrk2 = fd.Wrk2Settings(1, 1.0, 1, 10, 100.0, 10, 30)
    text, t0, t1 = run.wrk("http://x/", 1, 1, 1, "etapa")
    assert "medicao" in text and (t0, t1) == (3, 4)
