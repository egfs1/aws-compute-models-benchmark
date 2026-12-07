"""Rajadas de cold start, com AWS e requisicoes falsas."""

from pathlib import Path

import pytest

from bench import burst
from bench.config import load_raw

CONFIG = Path(__file__).resolve().parents[2] / "config" / "experiment.yaml"


def test_config_do_experimento_e_ensaio():
    cfg = burst.load_config(load_raw(CONFIG))
    assert cfg.size == 50 and cfg.cycles == 4
    assert cfg.pc_spillover < cfg.size <= cfg.pc_control
    assert all(load in cfg.paths for load in cfg.loads)
    e = burst.load_config(load_raw(CONFIG), ensaio=True)
    assert e.ensaio and e.size == 5 and e.cycles == 1 and len(e.memories_mb) == 1 and len(e.loads) == 1
    assert e.pc_spillover < e.size <= e.pc_control


def test_config_invalida():
    raw = load_raw(CONFIG)
    with pytest.raises(SystemExit):
        burst.load_config({**raw, "burst": {**raw["burst"], "pc_spillover": 50}})
    with pytest.raises(SystemExit):
        burst.load_config({**raw, "burst": {**raw["burst"], "loads": ["io"]}})


def test_fire_dispara_todas_juntas():
    seen = []

    def send(url, timeout_s):
        seen.append(url)
        return {"status": 200, "sent_ms": 1}

    rows = burst.fire("https://x/noop", 8, 1, send=send)
    assert len(rows) == 8 and sorted(r["index"] for r in rows) == list(range(8))
    assert seen == ["https://x/noop"] * 8


class FakeLambda:
    def __init__(self):
        self.pc = {}
        self.calls = []

    def put_provisioned_concurrency_config(self, FunctionName, Qualifier, ProvisionedConcurrentExecutions):
        self.calls.append(("put", ProvisionedConcurrentExecutions))
        self.pc[FunctionName] = ProvisionedConcurrentExecutions

    def get_provisioned_concurrency_config(self, FunctionName, Qualifier):
        return {"Status": "READY", "AllocatedProvisionedConcurrentExecutions": self.pc[FunctionName]}

    def delete_provisioned_concurrency_config(self, FunctionName, Qualifier):
        self.calls.append(("delete", FunctionName))


class FakeCloud:
    results_bucket = "bucket"

    def __init__(self):
        self.lambda_ = FakeLambda()
        self.resets = []
        self.puts = {}

    def output(self, stack, key):
        return f"{stack}-{key}"

    def function_info(self, name):
        return {"function_name": name, "log_group": f"/aws/lambda/{name}", "environment": {"A": "1"}}

    def reset_lambda(self, name, value):
        self.resets.append((name, value))
        return {"bench_reset": value}

    def put_json(self, bucket, key, data):
        self.puts[key] = data

    def put_jsonl_gz(self, bucket, key, rows):
        self.puts[key] = list(rows)


def fake_fire(url, n, timeout_s):
    return [{"index": i, "status": 200, "sent_ms": 1000 + i, "headers": {"x-cold-start": "true"}} for i in range(n)]


def test_execucao_reinicia_a_lambda_e_usa_o_pc_como_controle(monkeypatch):
    monkeypatch.setattr("bench.runner.versions", lambda: {"repo_commit": "abc"})
    cfg = burst.load_config(load_raw(CONFIG), ensaio=True)
    cloud = FakeCloud()
    run = burst.BurstRun(cloud, cfg, log=lambda *_: None, sleep=lambda s: None, fire_fn=fake_fire)
    meta = run.run()
    # Lambda: 1 memoria x 1 carga x 1 ciclo = 1 reinicio e 2 rajadas
    assert len(cloud.resets) == 1
    kinds = [b["kind"] for b in meta["bursts"]]
    assert kinds == ["apos-reinicio", "em-seguida", "transbordo", "transbordo-em-seguida", "pc", "pc-em-seguida"]
    # PC: transbordo antes do controle, e removido no fim
    assert cloud.lambda_.calls == [("put", 2), ("put", 5), ("delete", "lambda-pc-Function1769")]
    prefix = f"results/rajadas/{run.run_id}"
    assert run.run_id.startswith("ensaio-")
    assert len(cloud.puts[f"{prefix}/requests.jsonl.gz"]) == 6 * 5
    assert cloud.puts[f"{prefix}/burst.json"]["requests"] == 30
    assert "environment" not in cloud.puts[f"{prefix}/burst.json"]["functions"]["lambda-1769"]


def test_pc_e_removido_mesmo_com_erro(monkeypatch):
    monkeypatch.setattr("bench.runner.versions", lambda: {})
    cfg = burst.load_config(load_raw(CONFIG), ensaio=True)
    cloud = FakeCloud()

    def broken(url, n, timeout_s):
        if "lambda-pc" in url:
            raise RuntimeError("falhou")
        return fake_fire(url, n, timeout_s)

    run = burst.BurstRun(cloud, cfg, log=lambda *_: None, sleep=lambda s: None, fire_fn=broken)
    with pytest.raises(SystemExit):
        run.run()
    assert cloud.lambda_.calls[-1][0] == "delete"
    meta = cloud.puts[f"results/rajadas/{run.run_id}/burst.json"]
    assert meta["failures"][0]["setup"] == "lambda-pc-1769"


def test_link_e_resumo():
    rows = [
        {"setup": "lambda-1769", "load": "ping", "kind": "apos-reinicio", "status": 200, "total_ms": 400, "server_ms": 300,
         "headers": {"apigw-requestid": "a1", "x-cold-start": "true"}},
        {"setup": "lambda-1769", "load": "ping", "kind": "apos-reinicio", "status": 200, "total_ms": 200, "server_ms": 100,
         "headers": {"apigw-requestid": "a2", "x-cold-start": "true"}},
        {"setup": "lambda-1769", "load": "ping", "kind": "em-seguida", "status": 200, "total_ms": 60, "server_ms": 20,
         "headers": {"apigw-requestid": "a3", "x-cold-start": "false"}},
        {"setup": "lambda-1769", "load": "ping", "kind": "em-seguida", "status": None, "total_ms": 35000},
    ]
    access = [{"requestId": "a1", "integrationRequestId": "r1", "responseLatency": "290"},
              {"requestId": "a2", "integrationRequestId": "r2", "responseLatency": "95"},
              {"requestId": "a3", "integrationRequestId": "r3", "responseLatency": "15"}]
    reports = [{"requestId": "r1", "initDurationMs": 170.0, "durationMs": 5},
               {"requestId": "r2", "initDurationMs": None, "durationMs": 5},
               {"requestId": "r3", "initDurationMs": None, "durationMs": 2}]
    linked = burst.link(rows, access, reports)
    assert [r["class"] for r in linked] == ["fria", "ambiente novo sem init no caminho", "quente", "erro"]
    assert linked[0]["api_response_latency_ms"] == 290.0
    table = {t["kind"]: t for t in burst.summarize(linked)}
    first = table["apos-reinicio"]
    assert first["cold_in_path"] == 1 and first["new_env_without_init"] == 1 and first["init_ms_median"] == 170.0
    assert first["server_ms_median_cold"] == 300 and first["server_ms_median_not_cold"] == 100
    assert table["em-seguida"]["errors"] == 1 and table["em-seguida"]["warm"] == 1


def test_init_maior_que_o_tempo_no_servidor_nao_conta_como_fria():
    # Report com inicializacao de 170 ms numa resposta de 40 ms no servidor: o ambiente ja estava pronto.
    rows = [{"setup": "lambda-1769", "load": "ping", "kind": "apos-reinicio", "status": 200, "total_ms": 90,
             "server_ms": 40, "headers": {"apigw-requestid": "a1", "x-cold-start": "true"}}]
    access = [{"requestId": "a1", "integrationRequestId": "r1"}]
    reports = [{"requestId": "r1", "initDurationMs": 170.0, "durationMs": 5}]
    linked = burst.link(rows, access, reports)
    assert linked[0]["class"] == "ambiente novo sem init no caminho" and linked[0]["init_duration_ms"] == 170.0
    t = burst.summarize(linked)[0]
    assert t["cold_in_path"] == 0 and t["new_env_without_init"] == 1 and t["init_ms_median"] is None


def test_request_de_verdade_num_servidor_local():
    import http.server
    import threading

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("x-cold-start", "true")
            self.send_header("apigw-requestid", "abc")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        rows = burst.fire(f"http://127.0.0.1:{srv.server_port}/noop?x=1", 4, 5)
    finally:
        srv.shutdown()
    assert all(r["status"] == 200 for r in rows)
    assert rows[0]["headers"]["apigw-requestid"] == "abc" and rows[0]["headers"]["x-cold-start"] == "true"
    assert all(r["total_ms"] >= r["server_ms"] for r in rows)
    err = burst.request("http://127.0.0.1:1/noop", 1)
    assert err["status"] is None and "error" in err
