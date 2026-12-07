"""Troca de capacidade dos conteineres e blocos do executor, com ECS, ELB e Auto Scaling falsos."""

from pathlib import Path

import pytest

from bench import capacity, probe, runner
from bench.config import load_raw, resolve_profile

CONFIG = Path(__file__).resolve().parents[2] / "config" / "experiment.yaml"
OK = (Path(__file__).parent / "data" / "wrk2-ok.txt").read_text(encoding="utf8")
CLEAN = "\n".join(l for l in OK.splitlines() if "Socket errors" not in l and "Non-2xx" not in l)


class FakeAws:
    """ECS, ELB e Auto Scaling num so objeto: tarefas e instancias ficam prontas na proxima consulta."""

    def __init__(self):
        self.calls = []
        self.desired = 0
        self.instances = 0
        self.lag = 1  # consultas ate estabilizar

    # ECS
    def update_service(self, cluster, service, desiredCount):
        self.calls.append(("tasks", desiredCount))
        self.desired = desiredCount
        self.lag = 1

    def describe_services(self, cluster, services):
        running = self.desired if self.lag <= 0 else 0
        self.lag -= 1
        return {"services": [{"desiredCount": self.desired, "runningCount": running, "pendingCount": 0,
                              "deployments": [{}]}]}

    def list_container_instances(self, cluster, status):
        return {"containerInstanceArns": [f"arn:ci/{i}" for i in range(self.instances)]}

    def describe_container_instances(self, cluster, containerInstances):
        return {"containerInstances": [{"ec2InstanceId": f"i-{i}", "attributes": [{"name": "ecs.ami-id", "value": "ami-1"}],
                                        "versionInfo": {"agentVersion": "1.0"}} for i, _ in enumerate(containerInstances)]}

    def list_tasks(self, cluster, serviceName, desiredStatus):
        return {"taskArns": [f"arn:task/c/{i}" for i in range(self.desired)]}

    def describe_tasks(self, cluster, tasks):
        return {"tasks": [{"taskArn": a, "containers": [{"imageDigest": "sha256:x"}]} for a in tasks]}

    # ELB
    def describe_target_health(self, TargetGroupArn):
        n = self.desired if self.lag < 0 else 0
        return {"TargetHealthDescriptions": [{"TargetHealth": {"State": "healthy"}}] * n}

    # Auto Scaling
    def set_desired_capacity(self, AutoScalingGroupName, DesiredCapacity, HonorCooldown):
        self.calls.append(("instances", DesiredCapacity))
        self.instances = DesiredCapacity


class FakeCloud:
    results_bucket = "bucket"

    def __init__(self, aws):
        self.aws = aws
        self.puts = {}

    def client(self, name):
        return self.aws

    def outputs(self, stack):
        out = {"Url": f"http://{stack}-alb", "ClusterName": f"{stack}-c", "ServiceName": f"{stack}-s",
               "TargetGroupArn": "arn:tg"}
        if stack == "ec2":
            out["AsgName"] = "ec2-Asg"
        return out

    def put_json(self, bucket, key, data):
        self.puts[key] = data

    def put_text(self, bucket, key, text):
        self.puts[key] = text


@pytest.fixture
def aws(monkeypatch):
    monkeypatch.setattr(capacity.time, "sleep", lambda s: None)
    return FakeAws()


def test_set_tasks_espera_tarefas_saudaveis(aws):
    cap = capacity.ContainerCapacity(FakeCloud(aws), log=lambda *_: None, poll_s=0)
    ep = capacity.resolve(FakeCloud(aws), "fargate")
    info = cap.set_tasks(ep, 3)
    assert aws.calls == [("tasks", 3)]
    assert info["tasks"] == 3 and info["tasks_before"] == 0
    assert len(info["tasks_detail"]) == 3


def test_set_tasks_sem_mudanca_nao_chama_update(aws):
    aws.desired = 2
    aws.lag = -1
    cap = capacity.ContainerCapacity(FakeCloud(aws), log=lambda *_: None, poll_s=0)
    cap.set_tasks(capacity.resolve(FakeCloud(aws), "fargate"), 2)
    assert aws.calls == []


def test_timeout_quando_nao_estabiliza(aws, monkeypatch):
    cap = capacity.ContainerCapacity(FakeCloud(aws), log=lambda *_: None, poll_s=0, timeout_s=-1)
    with pytest.raises(TimeoutError, match="nao estabilizou"):
        cap.set_tasks(capacity.resolve(FakeCloud(aws), "fargate"), 2)


def test_release_zera_tarefas_antes_das_instancias(aws):
    cap = capacity.ContainerCapacity(FakeCloud(aws), log=lambda *_: None, poll_s=0)
    ep = capacity.resolve(FakeCloud(aws), "ec2")
    cap.set_instances(ep, 2)
    cap.set_tasks(ep, 2)
    cap.release(ep)
    assert aws.calls == [("instances", 2), ("tasks", 2), ("tasks", 0), ("instances", 0)]


def _runner(aws, monkeypatch, tmp_path, profile_name, capacity_map=None):
    raw = load_raw(CONFIG)
    if capacity_map is not None:
        raw = {**raw, "capacity": capacity_map}
    p = resolve_profile(raw, profile_name)
    cloud = FakeCloud(aws)
    r = runner.Runner(p, "manual", cloud=cloud, date="2026-11-20", out_dir=tmp_path, log=lambda *_: None)
    r._capacity.poll_s = 0
    monkeypatch.setattr(r, "_wrk2", lambda url, rate, d, c: (["wrk2", url], CLEAN, 0))
    monkeypatch.setattr(runner.time, "sleep", lambda s: None)
    monkeypatch.setattr(runner, "versions", lambda: {})
    monkeypatch.setattr(runner, "single_instance_lock", lambda: __import__("contextlib").nullcontext())
    return r, cloud


def test_ensaio_conteineres_liga_e_zera_cada_bloco(aws, monkeypatch, tmp_path):
    monkeypatch.setattr(probe, "get", lambda url, timeout_s=30: {
        "url": url, "status": 200, "headers": {"x-model": "fargate" if "fargate" in url else "ec2"}})
    r, cloud = _runner(aws, monkeypatch, tmp_path, "ensaio-conteineres")
    summary = r.run()
    assert summary["valid"] == 8, summary["invalid"]
    # Uma instancia no bloco do EC2 (1 tarefa em todos os cenarios), e tudo zerado no fim de cada bloco
    assert ("instances", 1) in aws.calls
    assert aws.calls[-1] in (("instances", 0), ("tasks", 0))
    assert aws.desired == 0 and aws.instances == 0


def test_ec2_liga_de_uma_vez_as_instancias_do_maior_cenario(aws, monkeypatch, tmp_path):
    monkeypatch.setattr(probe, "get", lambda url, timeout_s=30: {
        "url": url, "status": 200, "headers": {"x-model": "fargate" if "fargate" in url else "ec2"}})
    r, _ = _runner(aws, monkeypatch, tmp_path, "ensaio-conteineres", {"ec2": {"cpu-media": {50: 3}}})
    r.run()
    assert [c for c in aws.calls if c[0] == "instances"][0] == ("instances", 3)
    assert ("tasks", 3) in aws.calls


def test_resposta_de_outro_modelo_invalida(aws, monkeypatch, tmp_path):
    monkeypatch.setattr(probe, "get", lambda url, timeout_s=30: {"url": url, "status": 200, "headers": {"x-model": "lambda"}})
    r, _ = _runner(aws, monkeypatch, tmp_path, "ensaio-conteineres")
    summary = r.run()
    assert summary["valid"] == 0
    assert any("x-model" in p for i in summary["invalid"] for p in i["problems"])


def test_bloco_que_nao_comeca_nao_derruba_a_janela(aws, monkeypatch, tmp_path):
    monkeypatch.setattr(probe, "get", lambda url, timeout_s=30: {
        "url": url, "status": 200, "headers": {"x-model": "fargate" if "fargate" in url else "ec2"}})
    r, cloud = _runner(aws, monkeypatch, tmp_path, "ensaio-conteineres")
    original = cloud.outputs

    def outputs(stack):
        if stack == "ec2":
            raise KeyError("stack ec2 nao existe")
        return original(stack)

    cloud.outputs = outputs
    summary = r.run()
    assert summary["valid"] == 4  # so o fargate
    assert "ec2" in summary["failed_blocks"]
    assert summary["retried"] == 0  # bloco que nem comecou nao e repetido
