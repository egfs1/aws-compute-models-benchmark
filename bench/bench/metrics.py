"""Coleta das metricas do CloudWatch por teste (parte do bench collect).

Para cada teste, de qualquer modelo, busca pelo GetMetricData, com periodo de 60 s, as metricas do recurso que
atendeu, do preparo da capacidade ate 2 minutos depois do fim da medicao:

- Lambda: invocacoes, erros, throttles, concorrencia e duracao da funcao; na Lambda com PC, tambem o alias e as
  metricas do PC (ambientes provisionados, uso e transbordo).
- API Gateway (HTTP API): contagem, 4xx, 5xx, latencia e latencia da integracao.
- ECS: CPU e memoria do servico.
- ALB: requisicoes, conexoes novas e ativas, LCUs, bytes, tempo de resposta do alvo e codigos de status; no
  target group, alvos saudaveis e requisicoes por alvo.
- EC2: CPU do grupo de Auto Scaling e de cada instancia do bloco (monitoramento detalhado, de minuto em minuto).

O CloudWatch so guarda os pontos de 1 minuto por 15 dias (depois, de 5 em 5 minutos por 63 dias), entao esta
coleta precisa rodar ate 15 dias depois de cada teste. O resultado fica em cloudwatch-metrics.json, ao lado
dos metadados do teste, com as series inteiras e um resumo do trecho gravado pelo wrk2 (so minutos inteiros).
Uma serie principal (invocacoes na Lambda, requisicoes no ALB) precisa ter um ponto em cada minuto inteiro do
trecho gravado; se faltar, o arquivo fica marcado como incompleto e a proxima coleta busca de novo.

O ALB nao publica contagens zeradas: uma serie de erros (4XX, 5XX, conexoes rejeitadas) sem pontos quer dizer
zero naquele minuto, nao falta de dado.
"""

from __future__ import annotations

import datetime as dt
import math
import time
from urllib.parse import urlparse

from .config import CONTAINER_MODELS

FILE = "cloudwatch-metrics.json"
PERIOD_S = 60
MINUTE_MS = 60_000
# Folga depois do fim da medicao: pega o minuto que ainda estava aberto e o fim das conexoes.
TAIL_MS = 2 * MINUTE_MS
# As metricas levam alguns minutos para fechar o minuto; um teste mais novo que isso espera a proxima coleta.
SETTLE_MS = 10 * MINUTE_MS
# Pontos de 1 minuto ficam 15 dias no CloudWatch.
RETENTION_1MIN_MS = 15 * 24 * 3600 * 1000
MAX_QUERIES = 500


def _utc(ms: int) -> dt.datetime:
    return dt.datetime.fromtimestamp(ms / 1000, dt.timezone.utc)


def _iso(ms: int) -> str:
    return _utc(ms).isoformat(timespec="seconds")


def spec(namespace: str, metric: str, dims: dict[str, str], stat: str, group: str) -> dict:
    return {"group": group, "namespace": namespace, "metric": metric, "dimensions": dims, "stat": stat}


def api_id(url: str) -> str | None:
    """ID do HTTP API pela URL (https://<id>.execute-api.<regiao>.amazonaws.com)."""
    host = urlparse(url).hostname or ""
    return host.split(".", 1)[0] if ".execute-api." in host else None


def lambda_specs(meta: dict) -> list[dict]:
    ep = meta["endpoint"]
    fn = ep["function"]
    out = []
    base = {"FunctionName": fn}
    for metric, stat in (("Invocations", "Sum"), ("Errors", "Sum"), ("Throttles", "Sum"),
                         ("ConcurrentExecutions", "Maximum"), ("Duration", "Average"), ("Duration", "Maximum")):
        out.append(spec("AWS/Lambda", metric, base, stat, "lambda"))
    if ep.get("alias"):
        res = {"FunctionName": fn, "Resource": f"{fn}:{ep['alias']}"}
        for metric, stat in (("Invocations", "Sum"), ("ConcurrentExecutions", "Maximum"),
                             ("ProvisionedConcurrentExecutions", "Maximum"),
                             ("ProvisionedConcurrencyUtilization", "Maximum"),
                             ("ProvisionedConcurrencyInvocations", "Sum"),
                             ("ProvisionedConcurrencySpilloverInvocations", "Sum")):
            out.append(spec("AWS/Lambda", metric, res, stat, "lambda-alias"))
    api = api_id(ep.get("url") or meta.get("url") or "")
    if api:
        dims = {"ApiId": api}
        for metric, stat in (("Count", "Sum"), ("4xx", "Sum"), ("5xx", "Sum"), ("Latency", "Average"),
                             ("Latency", "p99"), ("IntegrationLatency", "Average")):
            out.append(spec("AWS/ApiGateway", metric, dims, stat, "apigw"))
    return out


def container_specs(meta: dict, ce: dict, lb_full_name: str | None, instance_ids: list[str]) -> list[dict]:
    out = []
    svc = {"ClusterName": ce["cluster"], "ServiceName": ce["service"]}
    for metric, stat in (("CPUUtilization", "Average"), ("CPUUtilization", "Maximum"),
                         ("MemoryUtilization", "Average"), ("MemoryUtilization", "Maximum")):
        out.append(spec("AWS/ECS", metric, svc, stat, "ecs"))
    if lb_full_name:
        lb = {"LoadBalancer": lb_full_name}
        for metric, stat in (("RequestCount", "Sum"), ("NewConnectionCount", "Sum"), ("ActiveConnectionCount", "Sum"),
                             ("RejectedConnectionCount", "Sum"), ("ConsumedLCUs", "Sum"), ("ProcessedBytes", "Sum"),
                             ("TargetResponseTime", "Average"), ("TargetResponseTime", "p99"),
                             ("HTTPCode_Target_2XX_Count", "Sum"), ("HTTPCode_Target_4XX_Count", "Sum"),
                             ("HTTPCode_Target_5XX_Count", "Sum"), ("HTTPCode_ELB_5XX_Count", "Sum"),
                             ("TargetConnectionErrorCount", "Sum")):
            out.append(spec("AWS/ApplicationELB", metric, lb, stat, "alb"))
        tg_arn = ce.get("target_group_arn") or ""
        if "targetgroup/" in tg_arn:
            tg = {"TargetGroup": tg_arn[tg_arn.index("targetgroup/"):], "LoadBalancer": lb_full_name}
            for metric, stat in (("HealthyHostCount", "Minimum"), ("UnHealthyHostCount", "Maximum"),
                                 ("RequestCountPerTarget", "Sum")):
                out.append(spec("AWS/ApplicationELB", metric, tg, stat, "target-group"))
    if ce.get("asg"):
        asg = {"AutoScalingGroupName": ce["asg"]}
        for stat in ("Average", "Maximum"):
            out.append(spec("AWS/EC2", "CPUUtilization", asg, stat, "ec2-asg"))
        for i in instance_ids:
            out.append(spec("AWS/EC2", "CPUUtilization", {"InstanceId": i}, "Average", "ec2-instance"))
    return out


def window(meta: dict) -> tuple[int, int]:
    """Do minuto do preparo da capacidade ao minuto seguinte ao fim da medicao mais a folga."""
    measure = meta["measure"]
    first = (meta.get("capacity") or {}).get("prepared_at") or (meta.get("warmup") or {}).get("start") \
        or measure["start"]
    start = math.floor(first["epoch_ms"] / MINUTE_MS) * MINUTE_MS
    end = math.ceil((measure["end"]["epoch_ms"] + TAIL_MS) / MINUTE_MS) * MINUTE_MS
    return start, end


def recorded_minutes(meta: dict) -> list[int]:
    """Inicio (ms) de cada minuto inteiro dentro do trecho gravado pelo wrk2."""
    measure = meta["measure"]
    start = measure.get("recorded_start", measure["start"])["epoch_ms"]
    end = measure["end"]["epoch_ms"]
    first = math.ceil(start / MINUTE_MS) * MINUTE_MS
    return list(range(first, end - MINUTE_MS + 1, MINUTE_MS))


def fetch(cloud, specs: list[dict], start_ms: int, end_ms: int) -> list[dict]:
    """GetMetricData paginado; devolve cada serie com os pontos em ordem de tempo."""
    cw = cloud.client("cloudwatch")
    series = []
    for offset in range(0, len(specs), MAX_QUERIES):
        chunk = specs[offset:offset + MAX_QUERIES]
        queries = [{
            "Id": f"m{offset + i}",
            "MetricStat": {
                "Metric": {"Namespace": s["namespace"], "MetricName": s["metric"],
                           "Dimensions": [{"Name": k, "Value": v} for k, v in s["dimensions"].items()]},
                "Period": PERIOD_S, "Stat": s["stat"],
            },
            "ReturnData": True,
        } for i, s in enumerate(chunk)]
        points: dict[str, dict[int, float]] = {q["Id"]: {} for q in queries}
        status: dict[str, str] = {}
        kwargs = {"MetricDataQueries": queries, "StartTime": _utc(start_ms), "EndTime": _utc(end_ms),
                  "ScanBy": "TimestampAscending"}
        while True:
            res = cw.get_metric_data(**kwargs)
            for r in res["MetricDataResults"]:
                for t, v in zip(r.get("Timestamps", []), r.get("Values", [])):
                    points[r["Id"]][int(t.timestamp() * 1000)] = v
                status[r["Id"]] = r.get("StatusCode")
            if not res.get("NextToken"):
                break
            kwargs["NextToken"] = res["NextToken"]
        for i, s in enumerate(chunk):
            qid = f"m{offset + i}"
            pts = sorted(points[qid].items())
            series.append({**s, "status": status.get(qid), "timestamps": [_iso(t) for t, _ in pts],
                           "epoch_ms": [t for t, _ in pts], "values": [v for _, v in pts]})
    return series


def _label(s: dict) -> str:
    dims = ",".join(f"{k}={v}" for k, v in s["dimensions"].items() if k in ("Resource", "InstanceId"))
    return f"{s['group']}:{s['metric']}:{s['stat']}" + (f"[{dims}]" if dims else "")


def summarize(series: list[dict], minutes: list[int]) -> dict:
    """Media, maximo e soma de cada serie nos minutos inteiros do trecho gravado."""
    wanted = set(minutes)
    out = {}
    for s in series:
        vals = [v for t, v in zip(s["epoch_ms"], s["values"]) if t in wanted]
        out[_label(s)] = {"points": len(vals), "mean": sum(vals) / len(vals) if vals else None,
                          "max": max(vals) if vals else None, "sum": sum(vals) if vals else None}
    return out


def primary(meta: dict) -> tuple[str, str]:
    """Serie que precisa estar completa: invocacoes na Lambda, requisicoes no ALB nos conteineres."""
    if meta["target"]["model"] in CONTAINER_MODELS:
        return "alb", "RequestCount"
    return "lambda", "Invocations"


def complete(meta: dict, series: list[dict], minutes: list[int]) -> bool:
    group, metric = primary(meta)
    s = next((x for x in series if x["group"] == group and x["metric"] == metric), None)
    if s is None:
        return False
    have = set(s["epoch_ms"])
    return all(m in have for m in minutes)


def _container(cloud, meta: dict) -> tuple[dict, str | None]:
    model = meta["target"]["model"]
    ce = meta["endpoint"].get("container")
    out = {}
    try:
        out = cloud.outputs(model)
    except Exception:  # stack ja removida: os nomes ficam so nos metadados
        pass
    if not isinstance(ce, dict):  # metadados antigos guardavam o repr
        ce = {"cluster": out["ClusterName"], "service": out["ServiceName"],
              "target_group_arn": out.get("TargetGroupArn"), "asg": out.get("AsgName")}
    return ce, out.get("LoadBalancerFullName")


def instances_of_run(run_summary: dict | None, model: str) -> list[str]:
    """IDs das instancias do bloco do EC2, gravados no summary.json da execucao."""
    ids = []
    for key, block in ((run_summary or {}).get("container_blocks") or {}).items():
        if key != model or not block:
            continue
        ids += [i["ec2_instance_id"] for i in block.get("instances_detail") or [] if i.get("ec2_instance_id")]
    return sorted(set(ids))


def specs_for(cloud, meta: dict, run_summary: dict | None) -> list[dict]:
    model = meta["target"]["model"]
    if model in CONTAINER_MODELS:
        ce, lb = _container(cloud, meta)
        return container_specs(meta, ce, lb, instances_of_run(run_summary, model) if ce.get("asg") else [])
    return lambda_specs(meta)


def collect_test(cloud, meta: dict, run_summary: dict | None, now_ms: int) -> dict:
    start, end = window(meta)
    minutes = recorded_minutes(meta)
    series = fetch(cloud, specs_for(cloud, meta, run_summary), start, end)
    ok = complete(meta, series, minutes)
    return {
        "test_id": meta["test_id"], "model": meta["target"]["model"], "period_s": PERIOD_S,
        "window": {"start": _iso(start), "end": _iso(end), "start_ms": start, "end_ms": end},
        "recorded_minutes": [_iso(m) for m in minutes],
        "collected_at": _iso(now_ms),
        "incomplete": not ok,
        "summary": summarize(series, minutes),
        "series": series,
    }


def collect_run_metrics(cloud, run_id: str, force: bool = False, log=print, now_ms: int | None = None) -> list[dict]:
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    bucket = cloud.results_bucket
    prefix = f"results/{run_id}/"
    keys = set(cloud.list_keys(bucket, prefix))
    run_summary = cloud.get_json(bucket, f"{prefix}summary.json") if f"{prefix}summary.json" in keys else None
    done = []
    for key in sorted(k for k in keys if k.endswith("/metadata.json")):
        test_dir = key.rsplit("/", 1)[0]
        meta = cloud.get_json(bucket, key)
        if "measure" not in meta:
            continue
        end = meta["measure"]["end"]["epoch_ms"]
        if now_ms - end < SETTLE_MS:
            log(f"{meta['test_id']}: metricas ainda fechando (menos de {SETTLE_MS // MINUTE_MS} min), "
                "ficam para a proxima coleta")
            continue
        out_key = f"{test_dir}/{FILE}"
        if out_key in keys and not force:
            if not cloud.get_json(bucket, out_key).get("incomplete"):
                continue
        if now_ms - end > RETENTION_1MIN_MS:
            log(f"{meta['test_id']}: AVISO, teste com mais de 15 dias; o CloudWatch ja nao tem os pontos de 1 minuto")
        if run_summary is None:
            # Sem summary.json a execucao ainda roda, e os IDs das instancias do EC2 so saem no fim dela.
            log(f"{meta['test_id']}: execucao ainda sem summary.json; metricas ficam para a proxima coleta")
            continue
        result = collect_test(cloud, meta, run_summary, now_ms)
        if result["incomplete"]:  # um minuto pode faltar logo depois do teste; tenta de novo uma vez
            result = collect_test(cloud, meta, run_summary, now_ms)
        cloud.put_json(bucket, out_key, result)
        group, metric = primary(meta)
        main = next((v for k, v in result["summary"].items() if k.startswith(f"{group}:{metric}:")), {})
        log(f"{meta['test_id']}: {len(result['series'])} series, {group} {metric} em "
            f"{main.get('points', 0)}/{len(result['recorded_minutes'])} min"
            + ("; INCOMPLETO, a proxima coleta tenta de novo" if result["incomplete"] else ""))
        done.append(result)
    return done
