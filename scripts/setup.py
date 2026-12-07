"""Passos de conta que o CDK nao cobre: cotas de servico e tags de custo.

Sem argumentos, so le e informa. Com --apply, pede os aumentos de cota e ativa as tags.
Usa o perfil e a regiao do ambiente (o Makefile exporta AWS_PROFILE e AWS_REGION).
"""
import argparse
import json
import subprocess
import sys

# (servico, codigo da cota, nome, minimo necessario, valor pedido no aumento).
# Fargate e EC2: a CPU pesada a 200 req/s pede cerca de 17 tarefas ou instancias de 1 vCPU; no EC2 soma-se
# o gerador de carga (ate 4 vCPUs). Lambda: cerca de 80 concorrentes no pior cenario do piloto
# (128 MB, 200 req/s), mais 22 do PC e 100 que o PC deixa livres; 1000 e o padrao da AWS.
QUOTAS = [
    ("lambda", "L-B99A9384", "Lambda: execucoes concorrentes", 300, 1000),
    ("ec2", "L-1216C47A", "EC2: vCPUs On-Demand (familias A, C, D, H, I, M, R, T, Z)", 24, 32),
    ("fargate", "L-3032A538", "Fargate: vCPUs On-Demand", 20, 30),
]
# Chaves das tags aplicadas pelo CDK em todos os recursos.
COST_TAGS = ["Project", "Model"]


def aws(*args):
    out = subprocess.run(["aws", *args, "--output", "json", "--no-cli-pager"],
                         capture_output=True, text=True)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip())
    return json.loads(out.stdout) if out.stdout.strip() else {}


def quotas(apply):
    print("== Cotas ==")
    for service, code, name, minimum, desired in QUOTAS:
        value = aws("service-quotas", "get-service-quota", "--service-code", service,
                    "--quota-code", code)["Quota"]["Value"]
        ok = value >= minimum
        print(f"{'OK  ' if ok else 'BAIXA'} {name}: {value:g} (minimo {minimum})")
        if not ok and apply:
            aws("service-quotas", "request-service-quota-increase", "--service-code", service,
                "--quota-code", code, "--desired-value", str(desired))
            print(f"      aumento para {desired} solicitado")


def cost_tags(apply):
    print("== Tags de custo ==")
    for key in COST_TAGS:
        if not apply:
            print(f"      {key}: sera ativada com --apply (precisa existir em algum recurso)")
            continue
        try:
            aws("ce", "update-cost-allocation-tags-status", "--cost-allocation-tags-status",
                f"TagKey={key},Status=Active")
            print(f"OK    {key} ativada")
        except RuntimeError as err:
            print(f"AINDA NAO {key}: {err}\n      Rode de novo depois do primeiro deploy da stack base.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        quotas(args.apply)
        cost_tags(args.apply)
    except RuntimeError as err:
        sys.exit(f"erro: {err}")
