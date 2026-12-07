"""Analise do piloto de capacidade (bench capacity), com CloudWatch e logs falsos."""

import datetime as dt
import json
from pathlib import Path

import pytest

from bench import capacity_pilot as cp
from bench.config import load_raw, resolve_profile
from bench.plan import build_plan

CONFIG = Path(__file__).resolve().parents[2] / "config" / "experiment.yaml"
T0 = 1_800_000_000_000  # limite de minuto exato


def test_perfil_do_piloto_usa_taxas_por_carga():
    p = resolve_profile(load_raw(CONFIG), "piloto-capacidade")
    assert p.models == ("fargate", "ec2")
    assert p.rates_for("cpu-pesada") == (5, 10) and p.rates_for("ping") == (100, 200)
    plan = build_plan(p, "2026-11-17", "manual")
    assert len(plan) == 12
    assert {(t.load, t.rate) for t in plan if t.target.model == "ec2"} == {
        ("ping", 100), ("ping", 200), ("cpu-media", 25), ("cpu-media", 50), ("cpu-pesada", 5), ("cpu-pesada", 10)}
    assert all(t.capacity == 1 for t in plan)


def test_taxas_por_carga_so_aceitam_cargas_do_perfil():
    raw = load_raw(CONFIG)
    raw["bench"]["profiles"]["x"] = {"loads": ["ping"], "rates_by_load": {"cpu-media": [5]}}
    with pytest.raises(ValueError, match="rates_by_load"):
        resolve_profile(raw, "x")


def test_minutos_inteiros_dentro_do_trecho():
    assert cp.full_minutes(T0 + 1, T0 + 190_000) == (T0 + 60_000, T0 + 180_000)
    assert cp.full_minutes(T0 + 1, T0 + 100_000) is None


class FakeCloud:
    results_bucket = "b"

    def __init__(self, cpu_by_service, metas):
        self.cpu = cpu_by_service
        self.metas = metas
        self.queries = []

    def client(self, name):
        assert name == "cloudwatch"
        cloud = self

        class Cw:
            def get_metric_statistics(self, **kw):
                service = kw["Dimensions"][1]["Value"]
                cloud.queries.append(kw)
                start = kw["StartTime"]
                n = int((kw["EndTime"] - start).total_seconds() // 60)
                return {"Datapoints": [{"Timestamp": start + dt.timedelta(minutes=i), "Average": cloud.cpu[service]}
                                       for i in range(n)]}
        return Cw()

    def output(self, stack, key):
        assert key == "LogGroup"
        return f"{stack}-logs"

    def outputs(self, stack):
        return {"ClusterName": f"{stack}-cluster", "ServiceName": f"{stack}-svc"}

    def filter_logs(self, group, start, end, pattern=None):
        task = pattern.strip('"')
        cpu = "AMD EPYC 7R13 Processor" if group == "ec2-logs" else "Intel(R) Xeon(R) Platinum 8259CL CPU @ 2.50GHz"
        return [{"message": json.dumps({"event": "start", "taskId": task, "cpu": cpu})}]

    def list_keys(self, bucket, prefix):
        return [f"{prefix}{i:03d}/metadata.json" for i in range(len(self.metas))]

    def get_json(self, bucket, key):
        return self.metas[int(key.rsplit("/", 2)[1])]


def _meta(model, load, rate, achieved, valid=True, container=True):
    return {
        "run_id": "piloto-capacidade/x", "test_id": f"{model}-{load}-{rate}", "valid": valid, "load": load,
        "rate": rate, "target": {"model": model},
        "endpoint": {"container": {"cluster": f"{model}-cluster", "service": f"{model}-svc"} if container else
                     "ContainerEndpoint(model='x')"},
        "capacity": {"tasks": 1, "tasks_detail": [{"task_id": f"t-{model}", "started_at": "2026-11-17 12:00:00+00:00"}]},
        "measure": {"start": {"epoch_ms": T0 - 10_000}, "recorded_start": {"epoch_ms": T0 + 1},
                    "end": {"epoch_ms": T0 + 190_000}},
        "wrk2": {"requests_per_s": achieved, "percentiles_ms": {"p50": 60.0, "p99": 70.0}},
    }


def test_cpu_por_requisicao_vem_da_cpu_do_servico_e_da_taxa_obtida():
    metas = [_meta("fargate", "cpu-pesada", 10, 10.0), _meta("ec2", "cpu-pesada", 10, 10.0, container=False),
             _meta("fargate", "ping", 200, 200.0, valid=False)]
    cloud = FakeCloud({"fargate-svc": 58.0, "ec2-svc": 36.0}, metas)
    rows = cp.measure(cloud, metas, log=lambda *_: None)
    assert [r["model"] for r in rows] == ["fargate", "ec2"], "so testes validos de conteiner"
    assert rows[0]["cpu_ms_per_req"] == pytest.approx(58.0)  # 58% de 1 vCPU / 10 req/s
    assert rows[1]["cpu_ms_per_req"] == pytest.approx(36.0)
    assert rows[0]["cpu_minutes"] == 2 and rows[0]["cpu_model"].startswith("Intel")
    assert rows[1]["cpu_model"].startswith("AMD")
    q = cloud.queries[0]
    assert q["Namespace"] == "AWS/ECS" and q["MetricName"] == "CPUUtilization" and q["Period"] == 60


def test_tarefas_por_cenario_miram_o_alvo_e_respeitam_o_teto():
    rows = [
        {"model": "fargate", "load": "cpu-pesada", "cpu_ms_per_req": 55.0},
        {"model": "fargate", "load": "cpu-pesada", "cpu_ms_per_req": 58.0},  # vale a maior
        {"model": "ec2", "load": "cpu-pesada", "cpu_ms_per_req": 36.0},
    ]
    cap, table, warnings = cp.capacity_map(rows, {"cpu-pesada": [5, 100, 200]}, target_cpu=0.6, max_tasks=20)
    assert cap["fargate"]["cpu-pesada"] == {5: 1, 100: 10, 200: 20}  # 200 x 0,058 / 0,6 = 19,3
    assert cap["ec2"]["cpu-pesada"] == {5: 1, 100: 6, 200: 12}
    hi = next(t for t in table if t["model"] == "fargate" and t["rate"] == 200)
    assert hi["expected_cpu"] == pytest.approx(0.58)
    cap2, _, warnings2 = cp.capacity_map(rows, {"cpu-pesada": [250]}, target_cpu=0.6, max_tasks=20)
    assert cap2["fargate"]["cpu-pesada"][250] == 20
    assert any("acima do teto" in w for w in warnings2)
    assert not warnings


def test_ec2_intel_arredonda_para_instancias_cheias():
    rows = [{"model": "ec2-intel", "load": "cpu-pesada", "cpu_ms_per_req": 50.0}]
    cap, _, _ = cp.capacity_map(rows, {"cpu-pesada": [5, 25, 200]}, target_cpu=0.6, max_tasks=20,
                                per_instance={"ec2-intel": 2})
    # 5 req/s: 0,4 tarefa -> 2; 25: 2,1 -> 4; 200: 16,7 -> 18
    assert cap == {"ec2-intel": {"cpu-pesada": {5: 2, 25: 4, 200: 18}}}


def test_bloco_capacity_em_yaml_e_lido_pelo_plano():
    import yaml
    block = cp.capacity_yaml({"fargate": {"cpu-media": {50: 3, 5: 1}}})
    assert block == "capacity:\n  fargate:\n    cpu-media: {5: 1, 50: 3}\n"
    raw = load_raw(CONFIG)
    raw["capacity"] = yaml.safe_load(block)["capacity"]
    plan = build_plan(resolve_profile(raw, "ensaio-conteineres"), "2026-11-18", "manha", raw["capacity"])
    by = {(t.target.model, t.load, t.rate): t.capacity for t in plan}
    assert by[("fargate", "cpu-media", 50)] == 3 and by[("ec2", "cpu-media", 50)] == 1
