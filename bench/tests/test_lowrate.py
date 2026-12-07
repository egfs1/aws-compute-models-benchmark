"""Analise do cenario de baixa taxa."""

import json

import pytest

from bench import lowrate


def _probe(sent, cold, status=200, total=300.0, target="I20"):
    return {"kind": "lowrate-probe", "target": target, "interval_min": 20, "sent": sent, "status": status,
            "total_ms": total, "server_ms": total - 100, "headers": {"x-cold-start": "true" if cold else "false"}}


def _report(ts_ms, rid, init=None):
    return {"timestamp_ms": ts_ms, "requestId": rid, "durationMs": 2, "billedDurationMs": 3, "initDurationMs": init}


T0 = 1_795_000_000_000  # ms


def _iso(ms):
    import datetime as dt
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def test_classifica_fria_ambiente_novo_e_quente():
    probes = [_probe(_iso(T0), True), _probe(_iso(T0 + 1_200_000), True), _probe(_iso(T0 + 2_400_000), False),
              _probe(_iso(T0 + 3_600_000), False, status=503)]
    reports = [_report(T0 + 250, "a", init=170.0), _report(T0 + 1_200_040, "b"), _report(T0 + 2_400_020, "c")]
    rows = lowrate.link(probes, reports)
    assert [r["class"] for r in rows] == ["fria", "ambiente novo sem init no caminho", "quente", "erro"]
    assert rows[0]["report_request_id"] == "a" and rows[0]["init_duration_ms"] == 170.0
    s = lowrate.summarize("I20", 20, rows)
    assert s["probes"] == 4 and s["errors"] == 1
    assert s["cold_in_path"] == 1 and s["new_env"] == 2 and s["warm"] == 1
    assert s["cold_in_path_frac"] == pytest.approx(1 / 3)
    assert s["init_ms_median"] == 170.0


def test_init_maior_que_o_tempo_no_servidor_nao_conta_como_fria():
    # Report com inicializacao de 170 ms numa resposta de 40 ms no servidor: o ambiente ja estava pronto.
    rows = lowrate.link([_probe(_iso(T0), True, total=140.0)], [_report(T0 + 30, "a", init=170.0)])
    assert rows[0]["class"] == "ambiente novo sem init no caminho"
    assert rows[0]["init_duration_ms"] == 170.0
    s = lowrate.summarize("I1", 1, rows)
    assert s["cold_in_path"] == 0 and s["new_env"] == 1 and s["init_ms_median"] is None


def test_reclassifica_dados_salvos_sem_mudar_os_outros_campos():
    salvo = {**_probe(_iso(T0), True, total=140.0), "init_duration_ms": 170.0, "billed_ms": 174, "class": "fria"}
    fria = {**_probe(_iso(T0), True, total=400.0), "init_duration_ms": 170.0, "billed_ms": 174, "class": "fria"}
    novo, mantida = lowrate.reclassify([salvo, fria])
    assert novo["class"] == "ambiente novo sem init no caminho" and mantida["class"] == "fria"
    assert {k: v for k, v in novo.items() if k != "class"} == {k: v for k, v in salvo.items() if k != "class"}
    assert salvo["class"] == "fria"


def test_report_fora_da_janela_nao_e_ligado():
    rows = lowrate.link([_probe(_iso(T0), False, total=200)], [_report(T0 + 60_000, "x", init=150.0)])
    assert rows[0]["report_request_id"] is None and rows[0]["class"] == "quente"


def test_wilson():
    lo, hi = lowrate.wilson(0, 144)
    assert lo == 0 and 0.02 < hi < 0.03
    lo, hi = lowrate.wilson(72, 144)
    assert lo == pytest.approx(0.419, abs=0.002) and hi == pytest.approx(0.581, abs=0.002)
    assert lowrate.wilson(0, 0) == (None, None)


def test_le_a_linha_do_log_da_sonda():
    rec = {"kind": "lowrate-probe", "target": "I1"}
    line = "2026-11-18T09:00:00.123Z\tabc-123\tINFO\t" + json.dumps(rec)
    assert lowrate.parse_probe(line) == rec
    assert lowrate.parse_probe("START RequestId: abc") is None
    assert lowrate.parse_probe('2026\tx\tINFO\t{"kind": "outro"}') is None
