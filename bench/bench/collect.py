"""Coleta, por teste, do que a Lambda e o API Gateway registraram na janela medida.

Para cada teste de Lambda: os registros platform.report (duracao, duracao cobrada, memoria usada e
inicializacao) e os access logs do HTTP API (latencias e status). Cada linha do access log traz o
integrationRequestId, que e o requestId da invocacao, entao os dois lados sao ligados requisicao a
requisicao. A coleta e idempotente: um teste ja coletado e pulado, a menos que se peca --force.

Alem da janela medida, guarda o trecho de antes dela (reinicio, checagens, aquecimento e calibracao do wrk2),
que e onde caem quase todos os cold starts: o reinicio zera os ambientes e o aquecimento os recria. Esse trecho
fica fora dos percentis do teste, mas da a duracao de inicializacao e a latencia fria e quente vistas pelo API
Gateway, como dado complementar ao cenario proprio de cold start. Um teste coletado antes disso (collect.json
sem "warmup") recebe so o trecho novo.
"""

from __future__ import annotations

import json
import statistics
import time

LAMBDA_MODELS = ("lambda", "lambda-pc")
REPORT_PATTERN = '{ $.type = "platform.report" }'
# Folga depois do fim da medicao: o platform.report sai quando a invocacao termina.
REPORT_TAIL_MS = 10_000
# Os logs levam de segundos a minutos para aparecer no CloudWatch. Coletando com a janela em andamento, um teste
# que acabou de terminar ficaria incompleto e depois seria pulado como "ja coletado"; ele espera a proxima coleta.
SETTLE_MS = 5 * 60_000


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def _median(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return statistics.fmean(xs) if xs else None


def parse_reports(events: list[dict]) -> list[dict]:
    out = []
    for e in events:
        try:
            msg = json.loads(e["message"])
        except (KeyError, json.JSONDecodeError):
            continue
        if msg.get("type") != "platform.report":
            continue
        rec = msg.get("record", {})
        metrics = rec.get("metrics", {})
        out.append({
            "timestamp_ms": e.get("timestamp"),
            "requestId": rec.get("requestId"),
            "status": rec.get("status"),
            "durationMs": metrics.get("durationMs"),
            "billedDurationMs": metrics.get("billedDurationMs"),
            "memorySizeMB": metrics.get("memorySizeMB"),
            "maxMemoryUsedMB": metrics.get("maxMemoryUsedMB"),
            "initDurationMs": metrics.get("initDurationMs"),
        })
    return out


def parse_access(events: list[dict]) -> list[dict]:
    """Linhas do access log, com o horario do evento no CloudWatch (ms) em _timestamp_ms."""
    out = []
    for e in events:
        try:
            row = json.loads(e["message"])
        except (KeyError, json.JSONDecodeError):
            continue
        row["_timestamp_ms"] = e.get("timestamp")
        out.append(row)
    return out


def access_time_ms(a: dict) -> float | None:
    """Horario da requisicao em ms. Na HTTP API o requestTimeEpoch vem em segundos; o horario do evento no
    CloudWatch tem ms e e o usado quando existe."""
    if a.get("_timestamp_ms") is not None:
        return float(a["_timestamp_ms"])
    t = _num(a.get("requestTimeEpoch"))
    if t is None:
        return None
    return t * 1000 if t < 1e11 else t


def summarize(meta: dict, access: list[dict], reports: list[dict]) -> dict:
    # So o trecho que o wrk2 grava no histograma: depois da calibracao, ate o fim da medicao.
    start = meta["measure"].get("recorded_start", meta["measure"]["start"])["epoch_ms"]
    end = meta["measure"]["end"]["epoch_ms"]
    in_window = [a for a in access if (t := access_time_ms(a)) is not None and start <= t <= end]
    ids = {a.get("integrationRequestId") for a in in_window} - {None, "-", ""}
    matched = [r for r in reports if r["requestId"] in ids]
    statuses: dict[str, int] = {}
    for a in in_window:
        statuses[str(a.get("status"))] = statuses.get(str(a.get("status")), 0) + 1
    return {
        "requests_api": len(in_window),
        "reports_matched": len(matched),
        "reports_unmatched_in_window": sum(1 for r in reports if r["requestId"] not in ids),
        "status_counts": statuses,
        "billed_duration_ms_mean": _mean(r["billedDurationMs"] for r in matched),
        "duration_ms_mean": _mean(r["durationMs"] for r in matched),
        "duration_ms_median": _median(r["durationMs"] for r in matched),
        "max_memory_used_mb": max((r["maxMemoryUsedMB"] or 0 for r in matched), default=None),
        "cold_starts": sum(1 for r in matched if r["initDurationMs"]),
        "init_duration_ms_median": _median(r["initDurationMs"] for r in matched),
        "api_response_latency_ms_median": _median(_num(a.get("responseLatency")) for a in in_window),
        "api_integration_latency_ms_median": _median(_num(a.get("integrationLatency")) for a in in_window),
    }


def warmup_window(meta: dict) -> tuple[int, int]:
    """Do reinicio da Lambda ao inicio do trecho gravado (checagens, aquecimento, pausa e calibracao)."""
    measure = meta["measure"]
    first = (meta.get("capacity") or {}).get("prepared_at") or (meta.get("warmup") or {}).get("start") \
        or measure["start"]
    return first["epoch_ms"], measure.get("recorded_start", measure["start"])["epoch_ms"]


def _p90(xs):
    xs = sorted(x for x in xs if x is not None)
    return statistics.quantiles(xs, n=10, method="inclusive")[-1] if len(xs) >= 2 else (xs[0] if xs else None)


def summarize_warmup(meta: dict, access: list[dict], reports: list[dict]) -> dict:
    start, end = warmup_window(meta)
    rows = [a for a in access if (t := access_time_ms(a)) is not None and start <= t < end]
    by_id = {r["requestId"]: r for r in reports}
    statuses: dict[str, int] = {}
    inits, cold, warm = [], [], []
    matched = 0
    for a in rows:
        statuses[str(a.get("status"))] = statuses.get(str(a.get("status")), 0) + 1
        r = by_id.get(a.get("integrationRequestId"))
        if r is None:
            continue
        matched += 1
        if r["initDurationMs"]:
            inits.append(r["initDurationMs"])
            cold.append(_num(a.get("responseLatency")))
        else:
            warm.append(_num(a.get("responseLatency")))
    return {
        "start_ms": start,
        "end_ms": end,
        "requests_api": len(rows),
        "reports_matched": matched,
        "status_counts": statuses,
        "cold_starts": len(inits),
        "init_duration_ms_median": _median(inits),
        "init_duration_ms_p90": _p90(inits),
        "api_response_latency_ms_median_cold": _median(cold),
        "api_response_latency_ms_median_warm": _median(warm),
    }


COMPLETE_FRACTION = 0.99


def measure_complete(meta: dict, s: dict) -> bool:
    """O API Gateway viu ao menos 99% do que o wrk2 gravou, e quase toda requisicao tem seu platform.report
    (as respostas de erro do proprio API Gateway nao tem)."""
    hist = (meta.get("wrk2") or {}).get("histogram_count")
    if not hist:
        return True
    return s["requests_api"] >= COMPLETE_FRACTION * hist and s["reports_matched"] >= COMPLETE_FRACTION * s["requests_api"]


def warmup_complete(meta: dict, w: dict) -> bool:
    """O trecho de antes da medicao tem ao menos 99% das requisicoes do aquecimento (fora checagens e calibracao)."""
    sent = ((meta.get("warmup") or {}).get("summary") or {}).get("requests")
    if not sent:
        return True
    return w["requests_api"] >= COMPLETE_FRACTION * sent and w["reports_matched"] >= COMPLETE_FRACTION * w["requests_api"]


def collect_run(cloud, run_id: str, force: bool = False, log=print, now_ms: int | None = None) -> list[dict]:
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    bucket = cloud.results_bucket
    prefix = f"results/{run_id}/"
    keys = set(cloud.list_keys(bucket, prefix))
    metas = sorted(k for k in keys if k.endswith("/metadata.json"))
    if not metas:
        raise SystemExit(f"nenhum teste em s3://{bucket}/{prefix}")
    log_groups: dict[str, str] = {}
    done = []
    for key in metas:
        test_dir = key.rsplit("/", 1)[0]
        meta = cloud.get_json(bucket, key)
        if meta["target"]["model"] not in LAMBDA_MODELS or "measure" not in meta:
            continue
        if now_ms - meta["measure"]["end"]["epoch_ms"] < SETTLE_MS:
            log(f"{meta['test_id']}: terminou ha menos de {SETTLE_MS // 60_000} min, fica para a proxima coleta")
            continue
        coll_key = f"{test_dir}/collect.json"
        summary = cloud.get_json(bucket, coll_key) if coll_key in keys and not force else None
        if summary is not None and not measure_complete(meta, summary):
            summary["incomplete"] = True  # coletado antes da conferencia
        if summary is not None and "warmup" in summary and not summary.get("incomplete"):
            log(f"{meta['test_id']}: ja coletado")
            continue
        ep = meta["endpoint"]
        fn = ep["function"]
        if fn not in log_groups:
            log_groups[fn] = cloud.function_info(fn)["log_group"]
        access_group = cloud.output(ep["stack"], f"AccessLogGroup{meta['target']['memory_mb']}")

        def fetch_measure():
            start = meta["measure"]["start"]["epoch_ms"]
            end = meta["measure"]["end"]["epoch_ms"]
            reports = parse_reports(cloud.filter_logs(log_groups[fn], start, end + REPORT_TAIL_MS, REPORT_PATTERN))
            access = parse_access(cloud.filter_logs(access_group, start, end + REPORT_TAIL_MS))
            return reports, access, summarize(meta, access, reports)

        def fetch_warmup():
            # A folga pega as respostas frias que chegam depois do fim do trecho.
            w_start, w_end = warmup_window(meta)
            reports = parse_reports(cloud.filter_logs(log_groups[fn], w_start, w_end + REPORT_TAIL_MS, REPORT_PATTERN))
            access = parse_access(cloud.filter_logs(access_group, w_start, w_end + REPORT_TAIL_MS))
            return reports, access, summarize_warmup(meta, access, reports)

        # Uma busca pode voltar sem parte dos logs mesmo bem depois do teste (visto no piloto de 16/11): a contagem
        # e conferida com o wrk2 e, se faltar, a busca e refeita uma vez. Se ainda faltar, o teste fica marcado e a
        # proxima coleta tenta de novo.
        if summary is None or summary.get("incomplete"):
            reports, access, measured = fetch_measure()
            if not measure_complete(meta, measured):
                reports, access, measured = fetch_measure()
            measured.update({"test_id": meta["test_id"], "log_group": log_groups[fn], "access_log_group": access_group})
            cloud.put_jsonl_gz(bucket, f"{test_dir}/lambda-reports.jsonl.gz", reports)
            cloud.put_jsonl_gz(bucket, f"{test_dir}/access-logs.jsonl.gz", access)
            summary = measured
        w_reports, w_access, warm = fetch_warmup()
        if not warmup_complete(meta, warm):
            w_reports, w_access, warm = fetch_warmup()
        summary["warmup"] = warm
        cloud.put_jsonl_gz(bucket, f"{test_dir}/warmup-lambda-reports.jsonl.gz", w_reports)
        cloud.put_jsonl_gz(bucket, f"{test_dir}/warmup-access-logs.jsonl.gz", w_access)
        summary["incomplete"] = not (measure_complete(meta, summary) and warmup_complete(meta, warm))

        cloud.put_json(bucket, coll_key, summary)
        expected = meta.get("wrk2", {}).get("histogram_count")
        log(f"{meta['test_id']}: {summary['requests_api']} requisicoes no API Gateway (histograma do wrk2: {expected}), "
            f"{summary['reports_matched']} platform.report ligados, {summary['cold_starts']} frios; "
            f"antes da medicao: {warm['requests_api']} requisicoes, {warm['cold_starts']} frios"
            + ("; INCOMPLETO, a proxima coleta tenta de novo" if summary["incomplete"] else ""))
        done.append(summary)
    return done
