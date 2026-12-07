"""Acesso a AWS: saidas das stacks, reinicio da Lambda, S3 e SSM."""

from __future__ import annotations

import datetime as dt
import gzip
import json
import os
import shutil
import subprocess
import time
from functools import cached_property

import boto3
import botocore.session
from botocore.config import Config
from botocore.credentials import RefreshableCredentials
from botocore.exceptions import MissingDependencyException

_RETRY = Config(retries={"max_attempts": 10, "mode": "adaptive"})
_AWS_CLI_WINDOWS = r"C:\Program Files\Amazon\AWSCLIV2\aws.exe"


def _cli_credentials(profile: str | None) -> dict:
    """Credenciais temporarias pela AWS CLI (aws configure export-credentials), no formato do botocore."""
    aws = shutil.which("aws") or _AWS_CLI_WINDOWS
    cmd = [aws, "configure", "export-credentials", "--format", "process"]
    if profile:
        cmd += ["--profile", profile]
    d = json.loads(subprocess.run(cmd, check=True, capture_output=True, text=True).stdout)
    expiry = d.get("Expiration") or (dt.datetime.now(dt.timezone.utc) + dt.timedelta(minutes=10)).isoformat()
    return {"access_key": d["AccessKeyId"], "secret_key": d["SecretAccessKey"], "token": d.get("SessionToken"),
            "expiry_time": expiry}


def make_session(region: str) -> boto3.session.Session:
    """Sessao do boto3. Com credenciais do `aws login`, o botocore pede o pacote awscrt, que nao existe para
    o Python do MSYS2; nesse caso as credenciais vem da propria AWS CLI e sao renovadas antes de vencer.
    No gerador (papel da instancia) o caminho normal funciona."""
    session = boto3.session.Session(region_name=region)
    try:
        session.get_credentials()
        return session
    except MissingDependencyException:
        pass
    profile = os.environ.get("AWS_PROFILE")
    creds = RefreshableCredentials.create_from_metadata(
        metadata=_cli_credentials(profile), refresh_using=lambda: _cli_credentials(profile), method="aws-cli-export",
    )
    # Sessao sem perfil (o perfil de login quebraria de novo) e com as credenciais renovaveis.
    env_profile = os.environ.pop("AWS_PROFILE", None)
    try:
        core = botocore.session.Session()
    finally:
        if env_profile is not None:
            os.environ["AWS_PROFILE"] = env_profile
    core._credentials = creds  # API privada, mas estavel; e o jeito documentado na comunidade de injetar credenciais renovaveis
    return boto3.session.Session(botocore_session=core, region_name=region)


class Cloud:
    def __init__(self, region: str):
        self.region = region
        self._session = make_session(region)
        self._outputs: dict[str, dict[str, str]] = {}

    def client(self, name: str):
        return self._session.client(name, config=_RETRY)

    @cached_property
    def lambda_(self):
        return self.client("lambda")

    @cached_property
    def s3(self):
        return self.client("s3")

    @cached_property
    def logs(self):
        return self.client("logs")

    @cached_property
    def ssm(self):
        return self.client("ssm")

    # Saidas das stacks: nomes das funcoes, URLs, bucket de resultados.
    def outputs(self, stack: str) -> dict[str, str]:
        if stack not in self._outputs:
            res = self.client("cloudformation").describe_stacks(StackName=stack)
            self._outputs[stack] = {o["OutputKey"]: o["OutputValue"] for o in res["Stacks"][0].get("Outputs", [])}
        return self._outputs[stack]

    def output(self, stack: str, key: str) -> str:
        outs = self.outputs(stack)
        if key not in outs:
            raise KeyError(f"a stack {stack} nao tem a saida {key} (saidas: {', '.join(sorted(outs))})")
        return outs[key]

    @property
    def results_bucket(self) -> str:
        return self.output("base", "ResultsBucketName")

    # Lambda
    def function_info(self, name: str) -> dict:
        cfg = self.lambda_.get_function_configuration(FunctionName=name)
        return {
            "function_name": cfg["FunctionName"],
            "memory_mb": cfg["MemorySize"],
            "runtime": cfg["Runtime"],
            "architectures": cfg.get("Architectures"),
            "code_sha256": cfg["CodeSha256"],
            "version": cfg["Version"],
            "last_modified": cfg["LastModified"],
            "log_group": (cfg.get("LoggingConfig") or {}).get("LogGroup") or f"/aws/lambda/{cfg['FunctionName']}",
            "environment": (cfg.get("Environment") or {}).get("Variables", {}),
        }

    def reset_lambda(self, name: str, value: str) -> dict:
        """Muda BENCH_RESET e espera a atualizacao: a mudanca descarta todos os ambientes de execucao."""
        t0 = time.time()
        env = self.function_info(name)["environment"]
        env["BENCH_RESET"] = value
        self.lambda_.update_function_configuration(FunctionName=name, Environment={"Variables": env})
        self.lambda_.get_waiter("function_updated_v2").wait(
            FunctionName=name, WaiterConfig={"Delay": 2, "MaxAttempts": 90}
        )
        return {"bench_reset": value, "reset_s": round(time.time() - t0, 3)}

    # S3
    def put_json(self, bucket: str, key: str, data) -> None:
        body = json.dumps(data, ensure_ascii=False, indent=2, default=str).encode("utf8")
        self.s3.put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/json")

    def put_text(self, bucket: str, key: str, text: str) -> None:
        self.s3.put_object(Bucket=bucket, Key=key, Body=text.encode("utf8"), ContentType="text/plain; charset=utf-8")

    def put_jsonl_gz(self, bucket: str, key: str, rows) -> None:
        body = gzip.compress("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows).encode("utf8"))
        self.s3.put_object(Bucket=bucket, Key=key, Body=body, ContentType="application/gzip")

    def get_json(self, bucket: str, key: str):
        return json.loads(self.s3.get_object(Bucket=bucket, Key=key)["Body"].read())

    def get_text(self, bucket: str, key: str) -> str:
        return self.s3.get_object(Bucket=bucket, Key=key)["Body"].read().decode("utf8")

    def get_jsonl_gz(self, bucket: str, key: str) -> list:
        body = gzip.decompress(self.s3.get_object(Bucket=bucket, Key=key)["Body"].read()).decode("utf8")
        return [json.loads(line) for line in body.splitlines() if line.strip()]

    def list_keys(self, bucket: str, prefix: str) -> list[str]:
        keys: list[str] = []
        for page in self.s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
            keys += [o["Key"] for o in page.get("Contents", [])]
        return keys

    # Logs
    def filter_logs(self, group: str, start_ms: int, end_ms: int, pattern: str | None = None) -> list[dict]:
        kwargs = {"logGroupName": group, "startTime": start_ms, "endTime": end_ms}
        if pattern:
            kwargs["filterPattern"] = pattern
        events: list[dict] = []
        for page in self.logs.get_paginator("filter_log_events").paginate(**kwargs):
            events += page.get("events", [])
        return events
