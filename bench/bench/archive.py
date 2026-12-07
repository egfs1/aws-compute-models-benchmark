"""Arquivamento dos grupos de log inteiros no bucket de resultados (bench archive).

A coleta (bench collect) guarda, por teste, so o platform.report e o access log do trecho medido e do
aquecimento. O resto (platform.start, eventos de inicializacao, a linha de partida do app com o modelo da
CPU, os logs dos conteineres e tudo o que cai fora dos trechos dos testes) so existe no CloudWatch, que
apaga os grupos junto com as stacks e depois da retencao. Este comando exporta cada grupo de log das stacks
do experimento, do comeco ao momento da chamada, para logs-archive/<rotulo>/<stack>/<grupo>/ no bucket de
resultados (RETAIN), pela exportacao do proprio CloudWatch, e grava um manifesto com o que foi exportado.

Cada chamada e uma foto completa: rodar de novo cria outro rotulo e nao apaga o anterior. O CloudWatch roda
uma exportacao por vez na conta; o comando espera cada uma terminar. Logs muito recentes podem ainda nao
estar disponiveis para exportacao, entao a foto que vale e a tirada horas depois do ultimo teste.
"""

from __future__ import annotations

import datetime as dt
import time

from botocore.exceptions import ClientError

PREFIX = "logs-archive"
# Stacks com grupos de log do experimento. A base e a loadgen nao tem grupos que o teste use.
STACKS = ("lambda", "lambda-pc", "fargate", "ec2", "ec2-intel", "lowrate", "fargate-diag")
POLL_S = 10
TIMEOUT_S = 2 * 3600


def default_label(now: dt.datetime | None = None) -> str:
    now = now or dt.datetime.now(dt.timezone.utc)
    return now.strftime("%Y-%m-%d-%H%M")


def log_groups(cloud, stacks: tuple[str, ...] = STACKS) -> list[tuple[str, str]]:
    """(stack, grupo) de cada AWS::Logs::LogGroup das stacks pedidas; stack inexistente e pulada."""
    cfn = cloud.client("cloudformation")
    out = []
    for stack in stacks:
        try:
            for page in cfn.get_paginator("list_stack_resources").paginate(StackName=stack):
                for r in page["StackResourceSummaries"]:
                    if r["ResourceType"] == "AWS::Logs::LogGroup" and r.get("PhysicalResourceId"):
                        out.append((stack, r["PhysicalResourceId"]))
        except ClientError as e:
            if "does not exist" not in str(e):
                raise
    return out


def _start_export(logs, sleep, **kwargs) -> str:
    """Cria a exportacao; se outra estiver rodando na conta (uma por vez), espera e tenta de novo."""
    deadline = time.monotonic() + TIMEOUT_S
    while True:
        try:
            return logs.create_export_task(**kwargs)["taskId"]
        except ClientError as e:
            if e.response["Error"]["Code"] != "LimitExceededException" or time.monotonic() > deadline:
                raise
            sleep(POLL_S)


def _wait_export(logs, task_id: str, sleep) -> dict:
    deadline = time.monotonic() + TIMEOUT_S
    while True:
        task = logs.describe_export_tasks(taskId=task_id)["exportTasks"][0]
        if task["status"]["code"] in ("COMPLETED", "FAILED", "CANCELLED"):
            return task
        if time.monotonic() > deadline:
            raise TimeoutError(f"exportacao {task_id} nao terminou em {TIMEOUT_S // 60} min")
        sleep(POLL_S)


def _objects(cloud, bucket: str, prefix: str) -> tuple[int, int]:
    count = size = 0
    for page in cloud.s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for o in page.get("Contents", []):
            count += 1
            size += o["Size"]
    return count, size


def archive(cloud, label: str | None = None, now_ms: int | None = None, log=print, sleep=time.sleep,
            stacks: tuple[str, ...] | None = None) -> dict:
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    label = label or default_label(dt.datetime.fromtimestamp(now_ms / 1000, dt.timezone.utc))
    bucket = cloud.results_bucket
    logs = cloud.logs
    stacks = tuple(stacks or STACKS)
    unknown = [s for s in stacks if s not in STACKS]
    if unknown:
        raise SystemExit(f"stacks fora do experimento: {', '.join(unknown)}")
    groups = log_groups(cloud, stacks)
    if not groups:
        raise SystemExit("nenhum grupo de log nas stacks " + ", ".join(stacks))
    stored = {}
    for page in logs.get_paginator("describe_log_groups").paginate():
        for g in page["logGroups"]:
            stored[g["logGroupName"]] = g.get("storedBytes")

    manifest = {"label": label, "to_ms": now_ms, "to_iso": dt.datetime.fromtimestamp(now_ms / 1000, dt.timezone.utc)
                .isoformat(timespec="milliseconds"), "bucket": bucket, "groups": []}
    failed = []
    for stack, group in groups:
        dest = f"{PREFIX}/{label}/{stack}/{group}"
        task_id = _start_export(logs, sleep, taskName=f"{label}-{group}"[:512], logGroupName=group, fromTime=0,
                                to=now_ms, destination=bucket, destinationPrefix=dest)
        task = _wait_export(logs, task_id, sleep)
        status = task["status"]["code"]
        files, size = _objects(cloud, bucket, dest + "/")
        manifest["groups"].append({"stack": stack, "log_group": group, "task_id": task_id, "status": status,
                                   "message": task["status"].get("message"), "prefix": dest, "files": files,
                                   "bytes_gz": size, "stored_bytes_cloudwatch": stored.get(group)})
        log(f"{stack} {group}: {status}, {files} arquivos, {size / 1e6:.1f} MB compactados")
        if status != "COMPLETED":
            failed.append(group)
    cloud.put_json(bucket, f"{PREFIX}/{label}/manifest.json", manifest)
    log(f"manifesto em s3://{bucket}/{PREFIX}/{label}/manifest.json")
    if failed:
        raise SystemExit(f"exportacao falhou em: {', '.join(failed)}")
    return manifest
