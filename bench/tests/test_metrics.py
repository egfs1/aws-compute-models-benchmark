"""Coleta das metricas do CloudWatch por teste, com CloudWatch e S3 falsos."""

import datetime as dt

from bench import metrics

T0 = 1_763_500_000_000 - (1_763_500_000_000 % 60_000)  # um limite de minuto


def stamp(ms):
    return {"epoch_ms": ms, "iso": dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc).isoformat()}


def meta_lambda(alias=None):
    return {
        "test_id": "001-lambda-pc-1769-ping-50rps", "target": {"model": "lambda-pc" if alias else "lambda", "memory_mb": 1769},
        "endpoint": {"stack": "lambda-pc", "url": "https://abc123.execute-api.us-east-1.amazonaws.com",
                     "function": "lambda-pc-Fn1769", "alias": alias, "container": None},
        "capacity": {"prepared_at": stamp(T0 + 5_000)},
        "measure": {"start": stamp(T0 + 60_000), "recorded_start": stamp(T0 + 70_000), "end": stamp(T0 + 250_000)},
    }


def meta_ec2():
    return {
        "test_id": "002-ec2-cpu-pesada-50rps", "target": {"model": "ec2", "memory_mb": None},
        "endpoint": {"stack": "ec2", "url": "http://alb", "function": None, "alias": None,
                     "container": {"model": "ec2", "url": "http://alb", "cluster": "c", "service": "s",
                                   "target_group_arn": "arn:aws:elasticloadbalancing:us-east-1:1:targetgroup/tg/abc",
                                   "asg": "asg-1"}},
        "capacity": {"prepared_at": stamp(T0 + 5_000)},
        "measure": {"start": stamp(T0 + 60_000), "recorded_start": stamp(T0 + 70_000), "end": stamp(T0 + 250_000)},
    }


class FakeCW:
    def __init__(self, missing_minute=None):
        self.calls = []
        self.missing = missing_minute

    def get_metric_data(self, **kw):
        self.calls.append(kw)
        start = int(kw["StartTime"].timestamp() * 1000)
        end = int(kw["EndTime"].timestamp() * 1000)
        res = []
        for q in kw["MetricDataQueries"]:
            ts = [t for t in range(start, end, 60_000) if t != self.missing]
            res.append({"Id": q["Id"], "StatusCode": "Complete",
                        "Timestamps": [dt.datetime.fromtimestamp(t / 1000, dt.timezone.utc) for t in reversed(ts)],
                        "Values": [10.0 for _ in ts]})
        return {"MetricDataResults": res}


class FakeCloud:
    results_bucket = "bucket"

    def __init__(self, files, cw=None):
        self.files = dict(files)
        self.cw = cw or FakeCW()
        self.puts = {}

    def client(self, name):
        assert name == "cloudwatch"
        return self.cw

    def outputs(self, stack):
        return {"LoadBalancerFullName": "app/alb/123", "ClusterName": "c", "ServiceName": "s"}

    def list_keys(self, bucket, prefix):
        return [k for k in list(self.files) + list(self.puts) if k.startswith(prefix)]

    def get_json(self, bucket, key):
        return self.puts.get(key) or self.files[key]

    def put_json(self, bucket, key, data):
        self.puts[key] = data


def test_janela_vai_do_minuto_do_preparo_ao_fim_mais_a_folga():
    start, end = metrics.window(meta_lambda())
    assert start == T0
    assert end == T0 + 7 * 60_000  # fim em T0+250 s, mais 120 s (370 s), arredondado para cima
    # minutos inteiros do trecho gravado (T0+70 s a T0+250 s): T0+120 s e T0+180 s
    assert metrics.recorded_minutes(meta_lambda()) == [T0 + 120_000, T0 + 180_000]


def test_lambda_pc_inclui_alias_pc_e_api_gateway():
    specs = metrics.lambda_specs(meta_lambda(alias="live"))
    names = {(s["group"], s["metric"]) for s in specs}
    assert ("lambda-alias", "ProvisionedConcurrencySpilloverInvocations") in names
    assert ("lambda-alias", "ProvisionedConcurrencyUtilization") in names
    assert ("apigw", "Count") in names
    alias = next(s for s in specs if s["group"] == "lambda-alias")
    assert alias["dimensions"] == {"FunctionName": "lambda-pc-Fn1769", "Resource": "lambda-pc-Fn1769:live"}
    assert next(s for s in specs if s["group"] == "apigw")["dimensions"] == {"ApiId": "abc123"}
    # sem alias, so a funcao e o API Gateway
    assert not any(s["group"] == "lambda-alias" for s in metrics.lambda_specs(meta_lambda()))


def test_ec2_inclui_alb_target_group_asg_e_instancias():
    specs = metrics.container_specs(meta_ec2(), meta_ec2()["endpoint"]["container"], "app/alb/123", ["i-1", "i-2"])
    groups = {s["group"] for s in specs}
    assert groups == {"ecs", "alb", "target-group", "ec2-asg", "ec2-instance"}
    tg = next(s for s in specs if s["group"] == "target-group")
    assert tg["dimensions"]["TargetGroup"] == "targetgroup/tg/abc"
    assert sorted(s["dimensions"]["InstanceId"] for s in specs if s["group"] == "ec2-instance") == ["i-1", "i-2"]


def test_instancias_vem_do_bloco_do_mesmo_modelo():
    summary = {"container_blocks": {"ec2": {"instances_detail": [{"ec2_instance_id": "i-1"}]},
                                    "fargate": {}, "ec2-intel": {"instances_detail": [{"ec2_instance_id": "i-9"}]}}}
    assert metrics.instances_of_run(summary, "ec2") == ["i-1"]


def _files(meta):
    run = "bateria/2026-11-18-manha-050000"
    return run, {f"results/{run}/summary.json": {"container_blocks": {"ec2": {"instances_detail": [{"ec2_instance_id": "i-1"}]}}},
                 f"results/{run}/{meta['test_id']}/metadata.json": meta}


def test_coleta_grava_series_e_resumo_do_trecho_gravado():
    run, files = _files(meta_ec2())
    cloud = FakeCloud(files)
    out = metrics.collect_run_metrics(cloud, run, log=lambda *_: None, now_ms=T0 + 3600_000)
    assert len(out) == 1
    saved = cloud.puts[f"results/{run}/002-ec2-cpu-pesada-50rps/{metrics.FILE}"]
    assert not saved["incomplete"]
    assert saved["summary"]["alb:RequestCount:Sum"] == {"points": 2, "mean": 10.0, "max": 10.0, "sum": 20.0}
    assert "ec2-instance:CPUUtilization:Average[InstanceId=i-1]" in saved["summary"]
    # pontos em ordem de tempo, mesmo que o CloudWatch devolva fora de ordem
    s = saved["series"][0]
    assert s["epoch_ms"] == sorted(s["epoch_ms"])
    # rodar de novo nao refaz
    assert metrics.collect_run_metrics(cloud, run, log=lambda *_: None, now_ms=T0 + 3600_000) == []


def test_minuto_faltando_marca_incompleto_e_a_proxima_coleta_refaz():
    run, files = _files(meta_lambda())
    cloud = FakeCloud(files, FakeCW(missing_minute=T0 + 120_000))
    metrics.collect_run_metrics(cloud, run, log=lambda *_: None, now_ms=T0 + 3600_000)
    key = f"results/{run}/001-lambda-pc-1769-ping-50rps/{metrics.FILE}"
    assert cloud.puts[key]["incomplete"]
    assert len(cloud.cw.calls) == 2  # tentou de novo na hora
    cloud.cw.missing = None
    metrics.collect_run_metrics(cloud, run, log=lambda *_: None, now_ms=T0 + 3600_000)
    assert not cloud.puts[key]["incomplete"]


def test_teste_recente_ou_execucao_em_andamento_espera():
    run, files = _files(meta_lambda())
    cloud = FakeCloud(files)
    assert metrics.collect_run_metrics(cloud, run, log=lambda *_: None, now_ms=T0 + 300_000) == []
    del cloud.files[f"results/{run}/summary.json"]
    assert metrics.collect_run_metrics(cloud, run, log=lambda *_: None, now_ms=T0 + 3600_000) == []
    assert cloud.cw.calls == []
