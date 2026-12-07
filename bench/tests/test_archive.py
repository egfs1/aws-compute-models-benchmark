"""Arquivamento dos grupos de log (bench archive)."""

import pytest
from botocore.exceptions import ClientError

from bench import archive


def _error(code, msg=""):
    return ClientError({"Error": {"Code": code, "Message": msg}}, "op")


class Paginated:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, **kw):
        return self.pages(**kw)


class FakeCfn:
    RESOURCES = {
        "lambda": [{"ResourceType": "AWS::Logs::LogGroup", "PhysicalResourceId": "lambda-Logs1769"},
                   {"ResourceType": "AWS::Logs::LogGroup", "PhysicalResourceId": "lambda-AccessLogs1769"},
                   {"ResourceType": "AWS::Lambda::Function", "PhysicalResourceId": "fn"}],
        "fargate": [{"ResourceType": "AWS::Logs::LogGroup", "PhysicalResourceId": "fargate-Logs"}],
    }

    def get_paginator(self, name):
        def pages(StackName):
            if StackName not in self.RESOURCES:
                raise _error("ValidationError", f"Stack with id {StackName} does not exist")
            return [{"StackResourceSummaries": self.RESOURCES[StackName]}]
        return Paginated(pages)


class FakeLogs:
    def __init__(self, busy_first=0, fail=()):
        self.busy = busy_first
        self.fail = set(fail)
        self.tasks = {}
        self.created = []

    def get_paginator(self, name):
        return Paginated(lambda: [{"logGroups": [{"logGroupName": "lambda-Logs1769", "storedBytes": 123}]}])

    def create_export_task(self, **kw):
        if self.busy:
            self.busy -= 1
            raise _error("LimitExceededException", "Resource limit exceeded")
        task_id = f"t{len(self.created)}"
        self.created.append(kw)
        self.tasks[task_id] = {"polls": 1, "group": kw["logGroupName"]}
        return {"taskId": task_id}

    def describe_export_tasks(self, taskId):
        t = self.tasks[taskId]
        if t["polls"]:
            t["polls"] -= 1
            code = "RUNNING"
        else:
            code = "FAILED" if t["group"] in self.fail else "COMPLETED"
        return {"exportTasks": [{"taskId": taskId, "status": {"code": code}}]}


class FakeS3:
    def get_paginator(self, name):
        return Paginated(lambda Bucket, Prefix: [{"Contents": [{"Key": Prefix + "t/s/000000.gz", "Size": 2000}]}])


class FakeCloud:
    results_bucket = "b"

    def __init__(self, logs):
        self.logs = logs
        self.s3 = FakeS3()
        self.saved = {}

    def client(self, name):
        assert name == "cloudformation"
        return FakeCfn()

    def put_json(self, bucket, key, data):
        self.saved[key] = data


def test_exporta_cada_grupo_das_stacks_e_grava_manifesto():
    logs = FakeLogs(busy_first=2)
    cloud = FakeCloud(logs)
    sleeps = []
    m = archive.archive(cloud, label="fim-piloto", now_ms=1_800_000_000_000, log=lambda *_: None,
                        sleep=sleeps.append)
    assert [c["logGroupName"] for c in logs.created] == ["lambda-Logs1769", "lambda-AccessLogs1769", "fargate-Logs"]
    first = logs.created[0]
    assert first["fromTime"] == 0 and first["to"] == 1_800_000_000_000 and first["destination"] == "b"
    assert first["destinationPrefix"] == "logs-archive/fim-piloto/lambda/lambda-Logs1769"
    assert len(sleeps) == 2 + 3, "espera a exportacao ocupada e cada uma terminar"
    assert cloud.saved["logs-archive/fim-piloto/manifest.json"] is m
    g = m["groups"][0]
    assert g["status"] == "COMPLETED" and g["files"] == 1 and g["bytes_gz"] == 2000
    assert g["stored_bytes_cloudwatch"] == 123
    assert m["to_iso"].startswith("2027-01-15T08:00:00.000")


def test_falha_numa_exportacao_grava_o_manifesto_e_avisa():
    cloud = FakeCloud(FakeLogs(fail={"fargate-Logs"}))
    with pytest.raises(SystemExit, match="fargate-Logs"):
        archive.archive(cloud, label="x", now_ms=1, log=lambda *_: None, sleep=lambda *_: None)
    statuses = {g["log_group"]: g["status"] for g in cloud.saved["logs-archive/x/manifest.json"]["groups"]}
    assert statuses["fargate-Logs"] == "FAILED" and statuses["lambda-Logs1769"] == "COMPLETED"


def test_rotulo_padrao_e_a_data_e_hora_utc():
    import datetime as dt
    assert archive.default_label(dt.datetime(2026, 11, 17, 9, 5, tzinfo=dt.timezone.utc)) == "2026-11-17-0905"


def test_so_as_stacks_pedidas():
    logs = FakeLogs()
    cloud = FakeCloud(logs)
    archive.archive(cloud, label="x", now_ms=1, log=lambda *_: None, sleep=lambda *_: None, stacks=("fargate",))
    assert [c["logGroupName"] for c in logs.created] == ["fargate-Logs"]
    with pytest.raises(SystemExit, match="fora do experimento"):
        archive.archive(cloud, label="y", now_ms=1, log=lambda *_: None, sleep=lambda *_: None, stacks=("base",))

