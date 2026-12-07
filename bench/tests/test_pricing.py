"""Precos: extracao de um recorte real da Bulk API (publicado em 11/2026) e faixas."""

import copy
import json
from pathlib import Path

import pytest

from bench import pricing

OFFERS = json.loads((Path(__file__).parent / "data" / "offers-2026-11.json").read_text(encoding="utf8"))


@pytest.fixture(scope="module")
def snap():
    return pricing.build_snapshot(OFFERS, today="2026-11-15")


def test_precos_da_lambda_e_do_api_gateway(snap):
    assert pricing.price(snap, "lambda.request") == pytest.approx(0.20e-6)
    assert pricing.price(snap, "lambda.gb_second") == pytest.approx(0.0000166667)
    assert pricing.price(snap, "lambda.pc_gb_second") == pytest.approx(0.0000041667)
    assert pricing.price(snap, "lambda.pc_duration_gb_second") == pytest.approx(0.0000097222)
    assert pricing.price(snap, "apigw.http_request") == pytest.approx(1.0e-6)


def test_precos_dos_conteineres(snap):
    assert pricing.price(snap, "fargate.vcpu_hour") == pytest.approx(0.04048)
    assert pricing.price(snap, "fargate.gb_hour") == pytest.approx(0.004445)
    # O ALB, e nao o NLB nem o GWLB, que tem o mesmo usagetype
    assert pricing.price(snap, "alb.hour") == pytest.approx(0.0225)
    assert pricing.price(snap, "alb.lcu_hour") == pytest.approx(0.008)
    assert pricing.price(snap, "vpc.public_ipv4_hour") == pytest.approx(0.005)


def test_cada_preco_guarda_a_origem(snap):
    item = snap["prices"]["lambda.gb_second"]
    assert item["sku"] and item["usagetype"] == "Lambda-GB-Second"
    assert item["publication_date"].startswith("2026-11")
    assert snap["missing"]  # sem EC2 neste recorte


def test_faixas_do_http_api(snap):
    # Ate 300 milhoes a US$ 1,00; acima, US$ 0,90 por milhao
    assert pricing.tiered_cost(snap, "apigw.http_request", 100e6) == pytest.approx(100.0)
    assert pricing.tiered_cost(snap, "apigw.http_request", 500e6) == pytest.approx(300.0 + 200 * 0.9)


def test_preco_sem_faixas_e_linear(snap):
    assert pricing.tiered_cost(snap, "lambda.request", 10e6) == pytest.approx(2.0)


def test_produto_ambiguo_e_recusado():
    offers = copy.deepcopy(OFFERS)
    lam = offers["AWSLambda"]
    sku, prod = next((k, v) for k, v in lam["products"].items() if v["attributes"]["usagetype"] == "Request")
    lam["products"]["DUPLICADO"] = prod
    with pytest.raises(ValueError, match="2 produtos"):
        pricing.extract(lam, pricing.BULK_SELECTORS[0])


def test_salva_e_le_o_snapshot(tmp_path, snap):
    path = pricing.save(snap, tmp_path)
    assert path.name == "snapshot-2026-11-15.json"
    assert pricing.latest(tmp_path) == path
    assert pricing.load(path)["prices"]["alb.hour"]["usd"] == pytest.approx(0.0225)
