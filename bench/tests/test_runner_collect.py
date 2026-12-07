"""Protocolo do executor e coleta, com AWS e wrk2 falsos."""

import json
from pathlib import Path

import pytest

from bench import collect, probe, runner
from bench.config import load_raw, resolve_profile
from bench.plan import Target, TestSpec

CONFIG = Path(__file__).resolve().parents[2] / "config" / "experiment.yaml"
OK = (Path(__file__).parent / "data" / "wrk2-ok.txt").read_text(encoding="utf8")
CLEAN = "\n".join(l for l in OK.splitlines() if "Socket errors" not in l and "Non-2xx" not in l)


class FakeCloud:
    results_bucket = "bucket"

    def __init__(self):
        self.puts = {}
        self.resets = []

    def put_json(self, bucket, key, data):
        self.puts[key] = data

    def put_text(self, bucket, key, text):
        self.puts[key] = text

    def reset_lambda(self, name, value):
        self.resets.append((name, value))
        return {"bench_reset": value, "reset_s": 1.0}


@pytest.fixture
def profile():
    return resolve_profile(load_raw(CONFIG), "ensaio-lambda")


def make_runner(profile, tmp_path, monkeypatch, wrk2_out=CLEAN, cold="true", env_id="env-1"):
    cloud = FakeCloud()
    r = runner.Runner(profile, "manual", cloud=cloud, date="2026-11-16", out_dir=tmp_path, log=lambda *_: None)
    monkeypatch.setattr(r, "_wrk2", lambda url, rate, d, c: (["wrk2", url], wrk2_out, 0))
    monkeypatch.setattr(runner.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        probe, "get",
        lambda url, timeout_s=30: {"url": url, "status": 200, "headers": {"x-cold-start": cold, "x-env-id": env_id}},
    )
    return r, cloud


TEST = TestSpec(1, "001-lambda-128-ping-50rps", Target("lambda", 128), "ping", "/ping", 50, None)
EP = runner.Endpoint("lambda", "https://api", function="lambda-Fn128")


def test_teste_valido_grava_metadados_e_saida_no_s3(profile, tmp_path, monkeypatch):
    r, cloud = make_runner(profile, tmp_path, monkeypatch)
    meta = r.run_test(TEST, EP)
    assert meta["valid"], meta["problems"]
    assert meta["reset_ok"] is True
    assert cloud.resets == [("lambda-Fn128", f"{r.run_id}/001-lambda-128-ping-50rps")]
    base = f"results/{r.run_id}/001-lambda-128-ping-50rps"
    assert set(cloud.puts) == {f"{base}/metadata.json", f"{base}/wrk2.txt", f"{base}/wrk2-warmup.txt"}
    # O C da medicao vem do p99 do aquecimento: 50 rps x 29,871 ms x 4 = 6
    assert meta["measure"]["connections"] == 6
    assert meta["measure"]["start"]["epoch_ms"] <= meta["measure"]["end"]["epoch_ms"]
    # o wrk2 roda a medicao mais a calibracao, e so o trecho depois dela e o gravado
    assert meta["measure"]["calibration_s"] == 10
    assert meta["measure"]["recorded_start"]["epoch_ms"] - meta["measure"]["start"]["epoch_ms"] == 10_000
    assert (tmp_path / r.run_id / "001-lambda-128-ping-50rps" / "metadata.json").exists()


def test_erros_do_wrk2_invalidam(profile, tmp_path, monkeypatch):
    r, _ = make_runner(profile, tmp_path, monkeypatch, wrk2_out=OK)
    meta = r.run_test(TEST, EP)
    assert not meta["valid"]
    assert any("erros" in p for p in meta["problems"])


def test_erro_raro_dentro_da_fracao_tolerada_nao_invalida(profile, tmp_path, monkeypatch):
    """1 resposta 503 em 1001 requisicoes: abaixo de 0,1% arredondado para cima (2), fica valido e registrado."""
    one = CLEAN.replace("1001 requests in 20.00s, 412.30KB read",
                        "1001 requests in 20.00s, 412.30KB read\n  Non-2xx or 3xx responses: 1")
    r, _ = make_runner(profile, tmp_path, monkeypatch, wrk2_out=one)
    meta = r.run_test(TEST, EP)
    assert meta["valid"], meta["problems"]
    assert meta["errors"] == {"count": 1, "allowed": 2, "fraction": 0.001, "rate": pytest.approx(1 / 1001, abs=1e-6)}


def test_erros_acima_da_fracao_dizem_quantos_eram_tolerados(profile, tmp_path, monkeypatch):
    r, _ = make_runner(profile, tmp_path, monkeypatch, wrk2_out=OK)  # 6 erros em 1001
    meta = r.run_test(TEST, EP)
    assert meta["errors"]["count"] == 6 and meta["errors"]["allowed"] == 2
    assert any("6 erros, acima dos 2 tolerados" in p for p in meta["problems"])


def test_taxa_abaixo_de_99_por_cento_invalida(profile, tmp_path, monkeypatch):
    slow = CLEAN.replace("Requests/sec:     50.05", "Requests/sec:     45.00")
    r, _ = make_runner(profile, tmp_path, monkeypatch, wrk2_out=slow)
    meta = r.run_test(TEST, EP)
    assert any("taxa" in p for p in meta["problems"])


def test_reinicio_que_nao_esfria_invalida(profile, tmp_path, monkeypatch):
    r, _ = make_runner(profile, tmp_path, monkeypatch, cold="false")
    meta = r.run_test(TEST, EP)
    assert meta["reset_ok"] is False
    assert any("reinicio" in p for p in meta["problems"])


def test_ambiente_repetido_entre_testes_invalida(profile, tmp_path, monkeypatch):
    r, _ = make_runner(profile, tmp_path, monkeypatch)
    assert r.run_test(TEST, EP)["valid"]
    second = r.run_test(TEST, EP)  # mesmo x-env-id depois de outro reinicio: o reinicio falhou
    assert second["reset_ok"] is False


def test_saida_ilegivel_invalida(profile, tmp_path, monkeypatch):
    r, _ = make_runner(profile, tmp_path, monkeypatch, wrk2_out="Segmentation fault")
    meta = r.run_test(TEST, EP)
    assert any("ilegivel" in p for p in meta["problems"])
    # sem medida do aquecimento, o C cai na latencia suposta: 50 x 0,5 s x 4
    assert meta["measure"]["connections"] == 100


def _event(ts, msg):
    return {"timestamp": ts, "message": json.dumps(msg)}


def test_coleta_liga_access_log_ao_platform_report():
    meta = {"measure": {"start": {"epoch_ms": 1000}, "end": {"epoch_ms": 2000}}}
    access = collect.parse_access([
        _event(1100, {"requestTimeEpoch": "1100", "integrationRequestId": "a", "status": "200",
                      "responseLatency": "20", "integrationLatency": "15"}),
        _event(1500, {"requestTimeEpoch": "1500", "integrationRequestId": "b", "status": "200",
                      "responseLatency": "30", "integrationLatency": "25"}),
        _event(900, {"requestTimeEpoch": "900", "integrationRequestId": "w", "status": "200"}),  # aquecimento
    ])
    reports = collect.parse_reports([
        _event(1120, {"type": "platform.report", "record": {"requestId": "a", "metrics": {
            "durationMs": 10.5, "billedDurationMs": 11, "memorySizeMB": 128, "maxMemoryUsedMB": 60,
            "initDurationMs": 150.0}}}),
        _event(1530, {"type": "platform.report", "record": {"requestId": "b", "metrics": {
            "durationMs": 4.2, "billedDurationMs": 5, "memorySizeMB": 128, "maxMemoryUsedMB": 61}}}),
        _event(950, {"type": "platform.report", "record": {"requestId": "w", "metrics": {"durationMs": 1}}}),
        _event(1600, {"type": "platform.start"}),
    ])
    s = collect.summarize(meta, access, reports)
    assert s["requests_api"] == 2
    assert s["reports_matched"] == 2
    assert s["billed_duration_ms_mean"] == pytest.approx(8.0)
    assert s["cold_starts"] == 1
    assert s["status_counts"] == {"200": 2}
    assert s["api_integration_latency_ms_median"] == pytest.approx(20.0)


def _warmup_meta():
    return {"capacity": {"prepared_at": {"epoch_ms": 100}}, "warmup": {"start": {"epoch_ms": 200}},
            "measure": {"start": {"epoch_ms": 1000}, "recorded_start": {"epoch_ms": 1500}, "end": {"epoch_ms": 2000}}}


def test_trecho_antes_da_medicao_separa_frias_e_quentes():
    meta = _warmup_meta()
    assert collect.warmup_window(meta) == (100, 1500)
    access = collect.parse_access([
        _event(150, {"integrationRequestId": "chk", "status": "200", "responseLatency": "320"}),   # checagem
        _event(300, {"integrationRequestId": "f1", "status": "200", "responseLatency": "400"}),
        _event(400, {"integrationRequestId": "f2", "status": "200", "responseLatency": "600"}),
        _event(1200, {"integrationRequestId": "q1", "status": "200", "responseLatency": "20"}),   # calibracao
        _event(1300, {"integrationRequestId": "x", "status": "503"}),                             # sem report
        _event(1600, {"integrationRequestId": "m", "status": "200", "responseLatency": "18"}),    # medicao
    ])
    reports = collect.parse_reports([
        _event(460, {"type": "platform.report", "record": {"requestId": "chk", "metrics": {"initDurationMs": 150.0}}}),
        _event(700, {"type": "platform.report", "record": {"requestId": "f1", "metrics": {"initDurationMs": 170.0}}}),
        _event(1000, {"type": "platform.report", "record": {"requestId": "f2", "metrics": {"initDurationMs": 190.0}}}),
        _event(1220, {"type": "platform.report", "record": {"requestId": "q1", "metrics": {"durationMs": 2}}}),
        _event(1620, {"type": "platform.report", "record": {"requestId": "m", "metrics": {"initDurationMs": 999.0}}}),
    ])
    w = collect.summarize_warmup(meta, access, reports)
    assert w["requests_api"] == 5 and w["reports_matched"] == 4
    assert w["status_counts"] == {"200": 4, "503": 1}
    assert w["cold_starts"] == 3, "o frio da medicao fica so na medicao"
    assert w["init_duration_ms_median"] == pytest.approx(170.0)
    assert w["api_response_latency_ms_median_cold"] == pytest.approx(400.0)
    assert w["api_response_latency_ms_median_warm"] == pytest.approx(20.0)


class CollectCloud:
    results_bucket = "b"

    def __init__(self, stored):
        self.stored = dict(stored)
        self.queries = []

    def list_keys(self, bucket, prefix):
        return list(self.stored)

    def get_json(self, bucket, key):
        return self.stored[key]

    def function_info(self, fn):
        return {"log_group": "fn-logs"}

    def output(self, stack, key):
        return "access-logs"

    def filter_logs(self, group, start, end, pattern=None):
        self.queries.append((group, start, end))
        return []

    def put_jsonl_gz(self, bucket, key, rows):
        self.stored[key] = rows

    def put_json(self, bucket, key, data):
        self.stored[key] = data


def test_teste_coletado_antes_recebe_so_o_aquecimento():
    meta = {**_warmup_meta(), "test_id": "001-lambda-256-ping-5rps", "target": {"model": "lambda", "memory_mb": 256},
            "endpoint": {"function": "fn", "stack": "lambda"}}
    old = {"test_id": meta["test_id"], "requests_api": 900, "reports_matched": 900, "cold_starts": 0}
    cloud = CollectCloud({"results/r/001/metadata.json": meta, "results/r/001/collect.json": old})
    collect.collect_run(cloud, "r", log=lambda *_: None)
    saved = cloud.stored["results/r/001/collect.json"]
    assert saved["requests_api"] == 900, "a medicao ja coletada fica como estava"
    assert saved["warmup"]["cold_starts"] == 0
    assert all(start == 100 for _, start, _ in cloud.queries), "so busca o trecho de antes da medicao"
    assert "results/r/001/warmup-access-logs.jsonl.gz" in cloud.stored
    # na segunda vez, nada a fazer
    cloud.queries.clear()
    collect.collect_run(cloud, "r", log=lambda *_: None)
    assert cloud.queries == []


def _access_rows(n, t0, step=10):
    return [_event(t0 + i * step, {"integrationRequestId": f"r{t0}-{i}", "status": "200", "responseLatency": "15"})
            for i in range(n)]


def _report_rows(n, t0, step=10):
    return [_event(t0 + i * step + 1, {"type": "platform.report", "record": {"requestId": f"r{t0}-{i}",
                                                                             "metrics": {"durationMs": 1}}})
            for i in range(n)]


class LaggyCloud(CollectCloud):
    """A primeira busca do access log da medicao volta sem metade das linhas; as seguintes vem completas."""

    def __init__(self, stored, lag_calls=1):
        super().__init__(stored)
        self.lag_calls = lag_calls

    def filter_logs(self, group, start, end, pattern=None):
        self.queries.append((group, start, end))
        if start == 100:  # trecho de antes da medicao
            return _report_rows(40, 200) if pattern else _access_rows(40, 200)
        if pattern:
            return _report_rows(50, 1500)
        if self.lag_calls > 0:
            self.lag_calls -= 1
            return _access_rows(25, 1500)
        return _access_rows(50, 1500)


def _complete_meta():
    return {**_warmup_meta(), "test_id": "003-lambda-256-ping-5rps", "target": {"model": "lambda", "memory_mb": 256},
            "endpoint": {"function": "fn", "stack": "lambda"}, "wrk2": {"histogram_count": 50},
            "warmup": {"start": {"epoch_ms": 200}, "summary": {"requests": 40}}}


def test_busca_incompleta_e_refeita():
    cloud = LaggyCloud({"results/r/003/metadata.json": _complete_meta()})
    collect.collect_run(cloud, "r", log=lambda *_: None)
    saved = cloud.stored["results/r/003/collect.json"]
    assert saved["requests_api"] == 50 and saved["incomplete"] is False
    assert saved["warmup"]["requests_api"] == 40


def test_busca_que_continua_incompleta_fica_marcada_para_a_proxima():
    cloud = LaggyCloud({"results/r/003/metadata.json": _complete_meta()}, lag_calls=2)
    logs = []
    collect.collect_run(cloud, "r", log=logs.append)
    assert cloud.stored["results/r/003/collect.json"]["incomplete"] is True
    assert "INCOMPLETO" in logs[0]
    collect.collect_run(cloud, "r", log=logs.append)
    saved = cloud.stored["results/r/003/collect.json"]
    assert saved["requests_api"] == 50 and saved["incomplete"] is False


def test_coleta_antiga_incompleta_e_refeita():
    """Coletado antes da conferencia, com o access log pela metade: a proxima coleta refaz a medicao."""
    old = {"test_id": "003", "requests_api": 25, "reports_matched": 25, "cold_starts": 0, "warmup": {}}
    cloud = LaggyCloud({"results/r/003/metadata.json": _complete_meta(), "results/r/003/collect.json": old}, lag_calls=0)
    collect.collect_run(cloud, "r", log=lambda *_: None)
    assert cloud.stored["results/r/003/collect.json"]["requests_api"] == 50


def test_teste_que_acabou_de_terminar_espera_a_proxima_coleta():
    meta = {**_warmup_meta(), "test_id": "002-lambda-256-ping-5rps", "target": {"model": "lambda", "memory_mb": 256},
            "endpoint": {"function": "fn", "stack": "lambda"}}
    cloud = CollectCloud({"results/r/002/metadata.json": meta})
    logs = []
    collect.collect_run(cloud, "r", log=logs.append, now_ms=2000 + collect.SETTLE_MS - 1)
    assert cloud.queries == [] and "results/r/002/collect.json" not in cloud.stored
    assert "proxima coleta" in logs[0]
    collect.collect_run(cloud, "r", log=logs.append, now_ms=2000 + collect.SETTLE_MS)
    assert "results/r/002/collect.json" in cloud.stored


def test_coleta_aceita_request_time_epoch_em_segundos():
    """Na HTTP API o requestTimeEpoch vem em segundos; o horario do evento no CloudWatch e o usado."""
    meta = {"measure": {"start": {"epoch_ms": 1_794_775_748_000}, "end": {"epoch_ms": 1_794_775_768_000},
                        "recorded_start": {"epoch_ms": 1_794_775_758_000}}}
    access = collect.parse_access([
        _event(1_794_775_760_500, {"requestTimeEpoch": "1794775760", "integrationRequestId": "a", "status": "200"}),
        _event(1_794_775_750_000, {"requestTimeEpoch": "1794775750", "integrationRequestId": "c", "status": "200"}),
    ])
    s = collect.summarize(meta, access, [])
    assert s["requests_api"] == 1  # a de 750 cai na calibracao do wrk2 e fica fora
    assert collect.access_time_ms({"requestTimeEpoch": "1794775760"}) == 1_794_775_760_000
