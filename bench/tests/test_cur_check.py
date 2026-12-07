"""Conferencia com a CUR: classificacao das linhas, recursos da bateria, uso registrado e comparacao."""

import datetime as dt
from pathlib import Path

import pytest

from bench import cost_model as cm
from bench import cur_check as cc
from bench import pricing
from bench.config import load_raw

ROOT = Path(__file__).resolve().parents[2]
SNAP = pricing.load(ROOT / "pricing" / "snapshot-2026-11-15.json")
SETUP = cm.Setup.from_config(load_raw(ROOT / "config" / "experiment.yaml"))
H = int(dt.datetime(2026, 11, 18, 8, 0, tzinfo=dt.timezone.utc).timestamp() * 1000)
MIN = 60_000
ALB_URL = "http://ec2-FrontAlb-QQ3E8uyecfXz-1633590592.us-east-1.elb.amazonaws.com"


def _meta(model, position, prepared, end, run="bateria/j1", **capacity):
    meta = {"run_id": run, "test_id": f"{position:03d}", "position": position, "target": {"model": model},
            "capacity": {"prepared_at": {"epoch_ms": prepared}, **capacity}, "measure": {"end": {"epoch_ms": end}},
            "url": "https://abc123.execute-api.us-east-1.amazonaws.com/noop", "checks": [{}, {}, {}]}
    if model in cc.CONTAINER_MODELS:
        cluster = "fargate-Cluster-X" if model == "fargate" else "ec2-Cluster-Y"
        url = ALB_URL if model == "ec2" else "http://fargat-Front-bwPTG6b52fxW-99.us-east-1.elb.amazonaws.com"
        meta["endpoint"] = {"container": {"cluster": cluster, "url": url}}
        meta["url"] = url + "/noop"
    return meta


def _row(product, usage_type, resource="", amount=1.0, rate=None, cost=0.0, tag=None, hour=H):
    return {"hour": hour, "product": product, "usage_type": usage_type, "resource": resource, "amount": amount,
            "rate": rate, "cost": cost, "unit": None, "tag": tag}


@pytest.mark.parametrize("product,usage,expected", [
    ("AWSLambda", "Lambda-Provisioned-Concurrency", "lambda.pc_gb_second"),
    ("AWSLambda", "Lambda-Provisioned-GB-Second", "lambda.pc_duration_gb_second"),
    ("AWSLambda", "Lambda-GB-Second", "lambda.gb_second"),
    ("AWSLambda", "Request", "lambda.request"),
    ("AmazonApiGateway", "USE1-ApiGatewayHttpRequest", "apigw.http_request"),
    ("AmazonApiGateway", "DataTransfer-Out-Bytes", None),
    ("AmazonECS", "USE1-Fargate-vCPU-Hours:perCPU", "fargate.vcpu_hour"),
    ("AmazonEC2", "BoxUsage:c7a.medium", "ec2.c7a.medium_hour"),
    ("AmazonEC2", "BoxUsage:c7a.large", None),
    ("AmazonCloudWatch", "USE1-VendedLog-Bytes", None),
])
def test_item_do_modelo(product, usage, expected):
    assert cc.component(product, usage, "c7a.medium") == expected


def test_linha_da_cur():
    raw = {"line_item_line_item_type": "Usage", "line_item_usage_start_date": dt.datetime(2026, 11, 18, 8, 0),
           "line_item_product_code": "AWSLambda", "line_item_usage_type": "Request",
           "line_item_resource_id": "arn:aws:lambda:us-east-1:000000000000:function:fn", "line_item_usage_amount": 5.0,
           "pricing_public_on_demand_rate": "0.0000002000", "pricing_public_on_demand_cost": 1e-6,
           "resource_tags": [("user_model", "lambda"), ("user_project", "x")]}
    row = cc.normalize(raw)
    assert row["hour"] == H and row["tag"] == "lambda" and row["rate"] == pytest.approx(2e-7)
    assert cc.normalize({**raw, "line_item_line_item_type": "Credit"}) is None


def test_recursos_da_bateria():
    summary = {"functions": {"lambda-1769": {"function_name": "fn-a", "log_group": "lg-a"},
                             "lambda-pc-1769": {"function_name": "fn-b", "log_group": "lg-b"}}}
    metas = [_meta("lambda", 1, H, H), _meta("ec2", 2, H, H), _meta("fargate", 3, H, H)]
    res = cc.Resources([summary], metas, [{"log_group": "lg-b", "access_log_group": "acc-b"}, None])
    arn = "arn:aws:{}:us-east-1:000000000000:{}"
    assert res.model_of(_row("AWSLambda", "Request", arn.format("lambda", "function:fn-b"))) == "lambda-pc"
    assert res.model_of(_row("AWSLambda", "Request", arn.format("lambda", "function:lowrate-Pc"), tag="lambda-pc")) is None
    assert res.model_of(_row("AmazonApiGateway", "X", "arn:aws:apigateway:us-east-1::/apis/abc123/stages/$default")) \
        == "lambda"
    assert res.model_of(_row("AmazonCloudWatch", "X", arn.format("logs", "log-group:acc-b"))) == "lambda-pc"
    assert res.model_of(_row("AmazonECS", "X", arn.format("ecs", "task/fargate-Cluster-X/0123"))) == "fargate"
    alb = arn.format("elasticloadbalancing", "loadbalancer/app/ec2-FrontAlb-QQ3E8uyecfXz/f36c")
    assert res.model_of(_row("AWSELB", "LoadBalancerUsage", alb, tag="ec2")) == "ec2"
    assert res.model_of(_row("AmazonVPC", "USE1-PublicIPv4:InUseAddress", "eni-1")) == cc.IPV4
    assert res.model_of(_row("AmazonEC2", "BoxUsage:c7a.medium", "i-1", tag="ec2")) == "ec2"
    assert res.model_of(_row("AmazonEC2", "BoxUsage:c7a.large", "i-2", tag="shared")) is None


def test_capacidade_dos_blocos():
    metas = [_meta("fargate", 1, H + 50 * MIN, H + 55 * MIN, tasks=2),
             _meta("fargate", 2, H + 55 * MIN, H + 59 * MIN, tasks=4),
             _meta("lambda", 3, H + 70 * MIN, H + 75 * MIN),
             _meta("fargate", 4, H + 80 * MIN, H + 90 * MIN, tasks=1)]
    assert [len(b) for b in cc.blocks(metas, "fargate")] == [2, 1]
    usage = cc.container_usage(metas, "fargate", SETUP, None)
    # 2 tarefas por 5 min, 4 por 4 min (as duas na hora das 8) e 1 por 10 min na hora das 9.
    assert usage[(H, "fargate.vcpu_hour")] == pytest.approx((2 * 5 + 4 * 4) / 60)
    assert usage[(H + 60 * MIN, "fargate.vcpu_hour")] == pytest.approx(10 / 60)
    assert usage[(H, "fargate.gb_hour")] == pytest.approx(usage[(H, "fargate.vcpu_hour")] * SETUP.fargate_gb)
    ec2 = cc.container_usage([_meta("ec2", 1, H + 30 * MIN, H + 90 * MIN)], "ec2", SETUP, 10)
    assert ec2[(H, "ec2.c7a.medium_hour")] == pytest.approx(5.0) and ec2[(H + 60 * MIN, "ec2.c7a.medium_hour")] == 5.0
    assert ec2[(H, "ebs.gp3_gb_month")] == pytest.approx(5.0 * cm.EBS_GB / cm.HOURS_PER_MONTH)


def test_pc_arredonda_para_5_minutos():
    metas = [_meta("lambda-pc", 1, H, H + 11 * MIN, provisioned_concurrency=22),
             _meta("lambda-pc", 2, H + 11 * MIN, H + 21 * MIN)]
    usage = cc.pc_usage(metas, SETUP)
    assert usage[(H, "lambda.pc_gb_second")] == pytest.approx(22 * SETUP.gb * 25 * 60)


def test_reports_repetidos_e_checagens():
    meta = _meta("lambda-pc", 1, H, H + 5 * MIN)
    reports = [{"requestId": f"r{i}", "timestamp_ms": H + i, "billedDurationMs": 10, "memorySizeMB": 1024}
               for i in range(4)]
    usage = cc.lambda_usage(meta, reports + reports[:2])
    assert usage[(H, "lambda.request")] == 4 + 3 and usage[(H, "apigw.http_request")] == 7
    assert usage[(H, "lambda.pc_duration_gb_second")] == pytest.approx(4 * 0.01)
    assert (H, "lambda.gb_second") not in usage


def test_comparacao_e_resumo():
    windows = {"bateria/j1": [H, H + 60 * MIN]}
    cur = [_row("AWSLambda", "Request", "arn:aws:lambda:us-east-1:000000000000:function:fn-a", 100, 2e-7, 2e-5),
           _row("AWSLambda", "Lambda-GB-Second", "arn:aws:lambda:us-east-1:000000000000:function:fn-a", 50,
                1.66667e-5, 50 * 1.66667e-5, hour=H + 60 * MIN),
           _row("AmazonCloudWatch", "USE1-VendedLog-Bytes", "arn:aws:logs:us-east-1:000000000000:log-group:lg-a",
                1, 0.5, 0.5),
           _row("AWSLambda", "Request", "arn:aws:lambda:us-east-1:000000000000:function:fn-a", 999, 2e-7, 1.0,
                hour=H + 5 * 60 * MIN)]
    res = cc.Resources([{"functions": {"lambda-1769": {"function_name": "fn-a", "log_group": "lg-a"}}}], [], [])
    obs = cc.observed(cur, res, set(windows["bateria/j1"]), "c7a.medium")
    recorded = {("lambda", H, "lambda.request"): 98.0, ("lambda", H + 60 * MIN, "lambda.gb_second"): 50.0}
    rows = cc.compare(obs, recorded, windows, SNAP, "c7a.medium")
    by = {r["item"]: r for r in rows}
    assert by["lambda.request"]["cur_amount"] == 100 and by["lambda.request"]["ratio"] == pytest.approx(100 / 98)
    assert by["lambda.gb_second"]["ratio"] == pytest.approx(1.0)
    assert by["fora:AmazonCloudWatch USE1-VendedLog-Bytes"]["in_model"] is False
    items = cc.totals(rows)
    assert [p["equal"] for p in cc.price_check(obs, SNAP)] == [True, True]
    hours = cc.hourly(obs, {("lambda", H, "lambda.request"): 98.0}, windows)
    text = "\n".join(cc.summary_lines(items, cc.price_check(obs, SNAP), hours, 1, 2, "snap", []))
    assert "| lambda | 0,50 | 0,00 | 0,00 | 0,50 | 99,8% |" in text and "AmazonCloudWatch USE1-VendedLog-Bytes" in text
    assert "de 2 a 2" in text
