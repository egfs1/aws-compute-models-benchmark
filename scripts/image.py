"""Constroi e envia a imagem dos conteineres para o ECR da stack base.

A tag e app-<commit>, o ultimo commit que mexeu em app/ (a mesma regra do infra/bin/app.ts). As tags
do ECR sao imutaveis: se a tag ja existe, nada e feito. Mudancas nao commitadas em app/ sao recusadas,
porque nao entrariam na tag.

    python scripts/image.py            constroi e envia (precisa do Docker e da AWS)
    python scripts/image.py --local    so constroi, sobe o conteiner e chama as rotas (sem AWS)

So biblioteca padrao.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "app"
REGION = "us-east-1"


def run(cmd: list[str], **kw) -> str:
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=True, text=True, capture_output=kw.pop("capture", True), **kw).stdout or ""


def image_tag() -> str:
    dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--", "app"],
                           capture_output=True, text=True, check=True).stdout.strip()
    if dirty:
        sys.exit(f"app/ tem mudancas nao commitadas; faca commit antes de construir a imagem:\n{dirty}")
    sha = subprocess.run(["git", "-C", str(ROOT), "log", "-1", "--format=%h", "--", "app"],
                         capture_output=True, text=True, check=True).stdout.strip()
    return f"app-{sha}"


def build(ref: str) -> None:
    # x86_64 em tudo, como a regra do projeto (a maquina de quem constroi pode ser ARM).
    run(["docker", "build", "--platform", "linux/amd64", "-t", ref, str(APP)], capture=False)


def smoke(ref: str) -> None:
    """Sobe o conteiner local e confere /health, /noop e /cpu, com os cabecalhos de instrumentacao."""
    name = "bench-app-smoke"
    subprocess.run(["docker", "rm", "-f", name], capture_output=True)
    run(["docker", "run", "-d", "--rm", "--name", name, "-e", "MODEL=local", "-p", "18080:8080", ref])
    try:
        for _ in range(30):
            try:
                urllib.request.urlopen("http://127.0.0.1:18080/health", timeout=1)
                break
            except OSError:
                time.sleep(0.5)
        for path in ("/health", "/noop", "/cpu?n=5000"):
            with urllib.request.urlopen(f"http://127.0.0.1:18080{path}", timeout=10) as res:
                body = res.read().decode()
                headers = {k: v for k, v in res.headers.items() if k.lower().startswith("x-")}
                print(f"  {path}: {res.status} {body[:80]} {json.dumps(headers)}")
                if res.status != 200:
                    sys.exit(f"{path} respondeu {res.status}")
        print(run(["docker", "logs", name]).strip())
    finally:
        subprocess.run(["docker", "stop", name], capture_output=True)


def stack_output(stack: str, key: str) -> str:
    out = run(["aws", "cloudformation", "describe-stacks", "--stack-name", stack, "--region", REGION,
               "--query", f"Stacks[0].Outputs[?OutputKey=='{key}'].OutputValue", "--output", "text"]).strip()
    if not out or out == "None":
        sys.exit(f"a stack {stack} nao tem a saida {key}")
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--local", action="store_true", help="so constroi e testa localmente, sem AWS")
    args = ap.parse_args()

    tag = image_tag()
    if args.local:
        ref = f"bench-app:{tag}"
        build(ref)
        smoke(ref)
        print(f"imagem local {ref} ok")
        return

    uri = stack_output("base", "RepositoryUri")
    repo_name = uri.split("/", 1)[1]
    exists = subprocess.run(
        ["aws", "ecr", "describe-images", "--region", REGION, "--repository-name", repo_name,
         "--image-ids", f"imageTag={tag}", "--query", "imageDetails[0].imageDigest", "--output", "text"],
        capture_output=True, text=True,
    )
    if exists.returncode == 0 and exists.stdout.strip() not in ("", "None"):
        print(f"{uri}:{tag} ja existe ({exists.stdout.strip()}); nada a fazer")
        return

    ref = f"{uri}:{tag}"
    build(ref)
    smoke(ref)
    registry = uri.split("/", 1)[0]
    password = run(["aws", "ecr", "get-login-password", "--region", REGION])
    subprocess.run(["docker", "login", "--username", "AWS", "--password-stdin", registry],
                   input=password, text=True, check=True)
    run(["docker", "push", ref], capture=False)
    digest = run(["aws", "ecr", "describe-images", "--region", REGION, "--repository-name", repo_name,
                  "--image-ids", f"imageTag={tag}", "--query", "imageDetails[0].imageDigest", "--output", "text"])
    print(f"enviada {ref} ({digest.strip()})")


if __name__ == "__main__":
    main()
