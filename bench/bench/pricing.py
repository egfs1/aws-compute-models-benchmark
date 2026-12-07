"""Precos da AWS em us-east-1, congelados num arquivo com data (pricing/snapshot-<data>.json).

Fonte: a Price List API da AWS. Os servicos pequenos vem dos arquivos publicos da Bulk API (nao pedem
credenciais); a EC2, cujo arquivo regional tem gigabytes, vem da Query API (GetProducts), que pede
credenciais. Cada preco guarda o SKU, o usagetype, a descricao e a data de publicacao da AWS, para a
monografia citar exatamente o que foi usado. Precos por faixa (tiers) guardam todas as faixas.

O custo modelado ignora o nivel gratuito: os itens "Global-*" (free tier) nunca sao selecionados.
"""

from __future__ import annotations

import datetime as dt
import json
import ssl
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

BULK_URL = "https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/{service}/current/us-east-1/index.json"
LOCATION = "US East (N. Virginia)"


@dataclass(frozen=True)
class Selector:
    key: str
    service: str
    usagetype: str
    product_family: str | None = None
    attributes: dict = field(default_factory=dict)
    what: str = ""


# Itens que o modelo de custo usa. Os usagetype foram conferidos nos arquivos publicados em 11/2026.
BULK_SELECTORS = [
    Selector("lambda.request", "AWSLambda", "Request", "Serverless", what="requisicao da Lambda"),
    Selector("lambda.gb_second", "AWSLambda", "Lambda-GB-Second", "Serverless", what="duracao da Lambda x86 (GB-s)"),
    Selector("lambda.pc_gb_second", "AWSLambda", "Lambda-Provisioned-Concurrency", "Serverless",
             what="PC configurado (GB-s)"),
    Selector("lambda.pc_duration_gb_second", "AWSLambda", "Lambda-Provisioned-GB-Second", "Serverless",
             what="duracao das invocacoes no PC (GB-s)"),
    Selector("apigw.http_request", "AmazonApiGateway", "USE1-ApiGatewayHttpRequest", what="requisicao do HTTP API"),
    Selector("fargate.vcpu_hour", "AmazonECS", "USE1-Fargate-vCPU-Hours:perCPU", what="vCPU-hora do Fargate"),
    Selector("fargate.gb_hour", "AmazonECS", "USE1-Fargate-GB-Hours", what="GB-hora do Fargate"),
    Selector("alb.hour", "AWSELB", "LoadBalancerUsage", "Load Balancer-Application", what="hora do ALB"),
    Selector("alb.lcu_hour", "AWSELB", "LCUUsage", "Load Balancer-Application", what="LCU-hora do ALB"),
    Selector("vpc.public_ipv4_hour", "AmazonVPC", "USE1-PublicIPv4:InUseAddress", what="IPv4 publico em uso (hora)"),
]


def _tls_context() -> ssl.SSLContext:
    """Contexto TLS padrao; sem certificados raiz no sistema (Python do MSYS2), usa os do botocore."""
    ctx = ssl.create_default_context()
    if ctx.cert_store_stats()["x509_ca"] == 0:
        from botocore.httpsession import where

        ctx = ssl.create_default_context(cafile=where())
    return ctx


def fetch_bulk(service: str) -> dict:
    with urllib.request.urlopen(BULK_URL.format(service=service), timeout=120, context=_tls_context()) as res:
        return json.load(res)


def _tiers(offer: dict, sku: str) -> list[dict]:
    tiers = []
    for term in offer["terms"]["OnDemand"].get(sku, {}).values():
        for dim in term["priceDimensions"].values():
            tiers.append({
                "begin": float(dim["beginRange"]),
                "end": None if dim["endRange"] == "Inf" else float(dim["endRange"]),
                "usd": float(dim["pricePerUnit"]["USD"]),
                "unit": dim["unit"],
                "description": dim["description"],
                "rate_code": dim.get("rateCode"),
            })
    return sorted(tiers, key=lambda t: t["begin"])


def extract(offer: dict, sel: Selector) -> dict:
    """Um item do arquivo da Bulk API. Falha se houver zero ou mais de um produto que case."""
    matches = []
    for sku, prod in offer["products"].items():
        a = prod.get("attributes", {})
        if a.get("usagetype") != sel.usagetype:
            continue
        if sel.product_family and prod.get("productFamily") != sel.product_family:
            continue
        if any(a.get(k) != v for k, v in sel.attributes.items()):
            continue
        matches.append(sku)
    if len(matches) != 1:
        raise ValueError(f"{sel.key}: {len(matches)} produtos com usagetype {sel.usagetype} em {sel.service}")
    sku = matches[0]
    tiers = _tiers(offer, sku)
    if not tiers:
        raise ValueError(f"{sel.key}: sem preco sob demanda para o SKU {sku}")
    return {
        "usd": tiers[0]["usd"],
        "unit": tiers[0]["unit"],
        "tiers": tiers if len(tiers) > 1 else None,
        "sku": sku,
        "service": sel.service,
        "usagetype": sel.usagetype,
        "what": sel.what,
        "description": tiers[0]["description"],
        "publication_date": offer.get("publicationDate"),
        "source": "bulk",
    }


def _query_one(client, service: str, filters: dict[str, str]) -> dict:
    res = client.get_products(
        ServiceCode=service,
        Filters=[{"Type": "TERM_MATCH", "Field": k, "Value": v} for k, v in filters.items()],
        MaxResults=10,
    )
    items = [json.loads(p) for p in res["PriceList"]]
    if len(items) != 1:
        raise ValueError(f"{service} {filters}: {len(items)} produtos (esperado 1)")
    item = items[0]
    sku = item["product"]["sku"]
    # Na Query API, terms.OnDemand ja e {codigo do termo: termo}, sem o nivel do SKU que a Bulk API tem.
    tiers = _tiers({"terms": {"OnDemand": {sku: item["terms"]["OnDemand"]}}}, sku)
    return {
        "usd": tiers[0]["usd"],
        "unit": tiers[0]["unit"],
        "tiers": None,
        "sku": sku,
        "service": service,
        "usagetype": item["product"]["attributes"].get("usagetype"),
        "description": tiers[0]["description"],
        "publication_date": item.get("publicationDate"),
        "source": "query",
    }


def query_ec2(cloud, instance_type: str) -> dict:
    """Instancia sob demanda (Linux, tenancy compartilhada) e o GB-mes do gp3, pela Query API."""
    client = cloud.client("pricing")  # a Query API fica em us-east-1, a mesma regiao do experimento
    instance = _query_one(client, "AmazonEC2", {
        "instanceType": instance_type, "location": LOCATION, "operatingSystem": "Linux", "tenancy": "Shared",
        "preInstalledSw": "NA", "capacitystatus": "Used", "licenseModel": "No License required",
    })
    instance["what"] = f"hora da {instance_type}"
    gp3 = _query_one(client, "AmazonEC2", {"productFamily": "Storage", "volumeApiName": "gp3", "location": LOCATION})
    gp3["what"] = "GB-mes do EBS gp3"
    return {f"ec2.{instance_type}_hour": instance, "ebs.gp3_gb_month": gp3}


def build_snapshot(offers: dict[str, dict], ec2: dict | None = None, today: str | None = None) -> dict:
    prices = {sel.key: extract(offers[sel.service], sel) for sel in BULK_SELECTORS}
    if ec2:
        prices.update(ec2)
    return {
        "region": "us-east-1",
        "created": today or dt.date.today().isoformat(),
        "free_tier": "ignorado",
        "missing": [] if ec2 else ["ec2 e ebs (rode com credenciais para a Query API)"],
        "prices": prices,
    }


def save(snapshot: dict, out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"snapshot-{snapshot['created']}.json"
    path.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n", encoding="utf8")
    return path


def load(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf8"))


def latest(out_dir: Path) -> Path:
    files = sorted(Path(out_dir).glob("snapshot-*.json"))
    if not files:
        raise FileNotFoundError(f"nenhum snapshot de precos em {out_dir}; rode `bench pricing`")
    return files[-1]


def price(snapshot: dict, key: str) -> float:
    """Preco da primeira faixa. Para volumes mensais grandes, use tiered_cost."""
    return snapshot["prices"][key]["usd"]


def tiered_cost(snapshot: dict, key: str, quantity: float) -> float:
    """Custo de uma quantidade mensal aplicando as faixas (ex.: HTTP API acima de 300 milhoes)."""
    item = snapshot["prices"][key]
    tiers = item.get("tiers") or [{"begin": 0.0, "end": None, "usd": item["usd"]}]
    total = 0.0
    for t in tiers:
        lo, hi = t["begin"], t["end"] if t["end"] is not None else float("inf")
        if quantity <= lo:
            break
        total += (min(quantity, hi) - lo) * t["usd"]
    return total
