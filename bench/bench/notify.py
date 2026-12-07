"""Aviso por e-mail no fim de cada janela, pelo topico de alertas da stack loadgen.

O texto e escrito para ser lido no celular por quem nao esta acompanhando: o que rodou, se deu certo, o que
fazer e, no fim, os detalhes tecnicos. O aviso nunca derruba a execucao: sem o topico (stack antiga) ou com
erro ao publicar, so fica no log. Falhas do proprio comando (erro fatal, limite da janela estourado) sao
avisadas tambem pela regra do EventBridge da stack loadgen, porque nesses casos o bench pode nao publicar.
"""

from __future__ import annotations

import datetime as dt
import re
from zoneinfo import ZoneInfo

# O assunto do SNS aceita no maximo 99 caracteres, sem quebra de linha.
SUBJECT_MAX = 99
INVALID_SHOWN = 15
DEFAULT_TZ = "America/Recife"

PROFILES = {
    "ensaio-lambda": "Ensaio da Lambda",
    "ensaio-conteineres": "Ensaio dos contêineres",
    "piloto-memoria": "Piloto de memória",
    "piloto-capacidade": "Piloto de capacidade",
    "ensaio-bateria": "Ensaio da bateria",
    "bateria": "Bateria",
}
WINDOWS = {"manha": "manhã", "tarde": "tarde", "noite": "noite", "manual": "manual"}
LOADS = {"ping": "ping (/noop)", "cpu-media": "CPU média", "cpu-pesada": "CPU pesada"}


def profile_name(profile: str | None) -> str:
    return PROFILES.get(profile or "", profile or "?")


def window_name(window: str | None) -> str:
    return WINDOWS.get(window or "", window or "?")


def target_name(key: str) -> str:
    if key.startswith("lambda-pc-"):
        return f"Lambda com PC {key.removeprefix('lambda-pc-')} MB"
    if key.startswith("lambda-"):
        return f"Lambda {key.removeprefix('lambda-')} MB"
    return {"fargate": "Fargate", "ec2": "ECS sobre EC2", "ec2-intel": "ECS sobre EC2 Intel"}.get(key, key)


def test_name(test_id: str) -> str:
    """'007-ec2-cpu-media-50rps' -> 'teste 7: ECS sobre EC2, CPU média a 50 req/s'."""
    m = re.match(r"^(\d+)-(.+)-(ping|cpu-media|cpu-pesada)-(\d+)rps$", test_id or "")
    if not m:
        return test_id or "?"
    pos, key, load, rate = m.groups()
    return f"teste {int(pos)}: {target_name(key)}, {LOADS.get(load, load)} a {rate} req/s"


def _local(stamp: dict | None, tz: ZoneInfo) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(stamp["iso"]).astimezone(tz)
    except (TypeError, KeyError, ValueError):
        return None


def _duration(a: dt.datetime | None, b: dt.datetime | None) -> str:
    if not a or not b:
        return "?"
    minutes = round((b - a).total_seconds() / 60)
    return f"{minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f"{minutes} min"


def _next_window(windows: list[dict] | None, window: str | None) -> str | None:
    """Horario da janela seguinte no mesmo dia, se houver (a ultima do dia e a manual nao tem)."""
    ordered = sorted(windows or [], key=lambda w: w["start"])
    names = [w["name"] for w in ordered]
    if window not in names or names.index(window) == len(names) - 1:
        return None
    return ordered[names.index(window) + 1]["start"]


def summary_message(summary: dict, bucket: str | None = None, windows: list[dict] | None = None,
                    timezone: str = DEFAULT_TZ) -> tuple[str, str]:
    tz = ZoneInfo(timezone)
    tests = summary.get("tests", 0)
    valid = summary.get("valid", 0)
    retried = summary.get("retried", 0)
    rescued = summary.get("valid_after_retry", 0)
    total_valid = valid + rescued
    failed_blocks = summary.get("failed_blocks") or {}
    still_invalid = summary.get("invalid_final", summary.get("invalid", []))
    ok = total_valid == tests and not failed_blocks

    what = f"{profile_name(summary.get('profile'))}, janela {window_name(summary.get('window'))}"
    if ok:
        subject = f"[OK] {what}: {tests} de {tests} testes válidos"
    else:
        subject = f"[ATENÇÃO] {what}: {total_valid} de {tests} testes válidos"

    start, end = _local(summary.get("started"), tz), _local(summary.get("finished"), tz)
    day = start.strftime("%d/%m/%Y") if start else "?"
    hours = f"das {start:%H:%M} às {end:%H:%M} ({_duration(start, end)})" if start and end else "?"

    lines = [f"{what} de {day}", ""]
    if ok:
        lines.append(f"Tudo certo: os {tests} testes terminaram válidos.")
    else:
        lines.append(f"Atenção: {tests - total_valid} de {tests} testes não ficaram válidos, mesmo depois de repetidos.")
        lines.append("Os testes válidos já estão salvos; só os inválidos precisam de atenção.")
    lines += [
        "",
        f"Horário (Recife): {hours}",
        f"Válidos na primeira tentativa: {valid} de {tests}",
        f"Repetidos no fim da janela: {retried}" + (f" ({rescued} ficaram válidos)" if retried else ""),
    ]
    if failed_blocks:
        lines += ["", "Alvos que nem começaram (todos os testes deles ficaram de fora):"]
        lines += [f"- {target_name(k)}: {v}" for k, v in failed_blocks.items()]
    if still_invalid:
        lines += ["", "Testes que ficaram inválidos e o motivo:"]
        for item in still_invalid[:INVALID_SHOWN]:
            problems = "; ".join(str(p) for p in (item.get("problems") or []))[:300]
            lines.append(f"- {test_name(item.get('test_id'))}")
            lines.append(f"  {problems}")
        if len(still_invalid) > INVALID_SHOWN:
            lines.append(f"- e mais {len(still_invalid) - INVALID_SHOWN}")

    lines += ["", "O que fazer:"]
    nxt = _next_window(windows, summary.get("window"))
    if ok:
        lines.append(f"Nada. A próxima janela começa às {nxt}." if nxt else "Nada.")
    else:
        lines.append(f"Veja os metadados e os logs da execução {summary.get('run_id')}.")
        if nxt:
            lines.append(f"A próxima janela começa às {nxt}; dá tempo de corrigir antes dela.")

    lines += ["", "Detalhes técnicos", f"Execução: {summary.get('run_id')}"]
    if bucket:
        lines.append(f"Resultados: s3://{bucket}/results/{summary.get('run_id')}/")
    lines.append(f"Tabela por teste: make report RUN={summary.get('run_id')}")
    return subject[:SUBJECT_MAX], "\n".join(lines)


def error_message(profile: str, window: str, error: str) -> tuple[str, str]:
    what = f"{profile_name(profile)}, janela {window_name(window)}"
    subject = f"[ERRO] {what}: a execução parou"
    lines = [
        f"{what}: o bench parou com um erro antes de terminar a janela.",
        "",
        "Os testes concluídos até ali ficaram salvos; os que faltavam não rodaram.",
        "",
        "O que fazer:",
        "Veja o erro abaixo e os logs do comando no gerador.",
        "",
        "Erro:",
        error[:1500],
    ]
    return subject[:SUBJECT_MAX], "\n".join(lines)


def publish(cloud, subject: str, message: str, log=print) -> bool:
    try:
        topic = cloud.output("loadgen", "AlertTopicArn")
        cloud.client("sns").publish(TopicArn=topic, Subject=subject[:SUBJECT_MAX], Message=message)
        log(f"aviso enviado: {subject}")
        return True
    except Exception as e:  # o aviso nunca derruba a janela
        log(f"aviso nao enviado: {e!r}")
        return False


def notify_summary(cloud, summary: dict, windows: list[dict] | None = None, timezone: str = DEFAULT_TZ,
                   log=print) -> bool:
    try:
        bucket = cloud.results_bucket
    except Exception:
        bucket = None
    subject, message = summary_message(summary, bucket, windows, timezone)
    return publish(cloud, subject, message, log)


def notify_error(cloud, profile: str, window: str, error: str, log=print) -> bool:
    subject, message = error_message(profile, window, error)
    return publish(cloud, subject, message, log)
