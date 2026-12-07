"""Linha de comando: bench plan | run | remote | burst | runs | collect | report | pricing | memory..."""

from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path

from .config import load_profile, load_raw, find_config


def _cloud(args):
    from .cloud import Cloud

    return Cloud(load_raw(find_config(args.config))["region"])


def cmd_plan(args):
    from .plan import build_plan

    p = load_profile(args.profile, args.config)
    plan = build_plan(p, args.date, args.window)
    print(f"perfil {p.name}, janela {args.window}, {args.date}: {len(plan)} testes")
    for t in plan:
        print(f"  {t.position:3d}  {t.target.key:<16} {t.load:<7} {t.rate:>4} rps")
    per_test = p.warmup_s + p.duration_s + p.pause_s
    print(f"duracao minima: {len(plan) * per_test / 60:.0f} min (sem reinicios e trocas de capacidade)")


def cmd_run(args):
    from .runner import Runner

    p = load_profile(args.profile, args.config)
    cloud = None if args.dry_run else _cloud(args)
    from .notify import notify_error, notify_summary

    try:
        summary = Runner(p, args.window, cloud=cloud, date=args.date, dry_run=args.dry_run).run()
    except Exception:
        # Erro que derrubou a janela inteira: avisa com o traceback e deixa o comando falhar (o EventBridge
        # tambem avisa pelo status do SSM).
        if cloud is not None:
            notify_error(cloud, p.name, args.window, traceback.format_exc())
        raise
    if args.dry_run:
        for t in summary["dry_run"]:
            print(" ".join(t["warmup_cmd"]))
        return
    loadgen = p.raw.get("loadgen", {})
    notify_summary(cloud, summary, windows=loadgen.get("windows"), timezone=loadgen.get("timezone", "America/Recife"))


def cmd_notify(args):
    """Manda um aviso de teste pelo topico de alertas (confere a inscricao e a permissao do gerador)."""
    from .notify import publish

    if not publish(_cloud(args), args.subject, args.message):
        raise SystemExit(1)


def cmd_remote(args):
    """Dispara o bench no gerador pelo SSM (o mesmo caminho dos agendamentos) e, com --wait, acompanha."""
    _remote(_cloud(args), f"/usr/local/bin/bench run --profile {args.profile} --window {args.window}",
            args.window, args.timeout_h, args.wait)


def cmd_burst(args):
    """Rajadas (no gerador): cold start sob pico subito, com a Lambda reiniciada e o PC como controle."""
    from .burst import BurstRun, load_config

    cfg = load_config(load_raw(find_config(args.config)), ensaio=args.ensaio)
    BurstRun(_cloud(args), cfg).run()


def cmd_burst_remote(args):
    _remote(_cloud(args), "/usr/local/bin/bench burst" + (" --ensaio" if args.ensaio else ""), "rajadas",
            args.timeout_h, args.wait)


def cmd_burst_analyze(args):
    from .burst import analyze

    print(analyze(_cloud(args), args.run, Path(args.out) / "rajadas" / args.run))


def cmd_fargate_diag(args):
    """Diagnostico das pausas do Fargate, do computador local (stack fargate-diag implantada e gerador ligado)."""
    from . import fargate_diag as fd

    raw = load_raw(find_config(args.config))
    steps = fd.plan(raw)
    if args.ensaio:
        # Uma etapa de 2 min com o monitor: confere a subida, o wrk2, o log do monitor e a gravacao.
        raw["fargate_diag"]["measure_min"] = 2
        steps = [s for s in steps if raw["fargate_diag"]["variants"][s.variant].get("monitor")][:1]
    if args.action == "plan":
        for s in steps:
            print(s.name)
        print(f"cerca de {fd.total_minutes(raw):.0f} min" if not args.ensaio else "cerca de 5 min")
        return
    cloud = _cloud(args)
    if args.action == "run":
        run = fd.DiagRun(cloud, raw).run(steps)
        time.sleep(60)  # os ultimos logs do conteiner ainda estao chegando
        fd.collect(cloud, run)
        print(f"agora, depois de uns 10 min (logs do ALB): bench fargate-diag analyze --run {run}")
    else:
        if not args.run:
            raise SystemExit("informe --run")
        if args.action == "collect":
            fd.collect(cloud, args.run)
        else:
            print(fd.analyze(cloud, args.run, Path(args.out)))


def _remote(cloud, command: str, prefix: str, timeout_h: int, wait: bool):
    instance = cloud.output("loadgen", "InstanceId")
    res = cloud.ssm.send_command(
        InstanceIds=[instance],
        DocumentName="AWS-RunShellScript",
        Comment=command[:100],
        TimeoutSeconds=600,
        Parameters={"commands": [command], "executionTimeout": [str(timeout_h * 3600)]},
        OutputS3BucketName=cloud.results_bucket,
        OutputS3KeyPrefix=f"ssm/{prefix}",
    )
    cid = res["Command"]["CommandId"]
    print(f"comando {cid} enviado para {instance}: {command}")
    if not wait:
        return
    status = "Pending"
    while status in ("Pending", "InProgress", "Delayed"):
        time.sleep(15)
        try:
            inv = cloud.ssm.get_command_invocation(CommandId=cid, InstanceId=instance)
        except cloud.ssm.exceptions.InvocationDoesNotExist:
            continue
        status = inv["Status"]
        print(f"  {time.strftime('%H:%M:%S')} {status}")
    print(inv.get("StandardOutputContent", ""))
    if inv.get("StandardErrorContent"):
        print("--- stderr ---\n" + inv["StandardErrorContent"], file=sys.stderr)
    if status != "Success":
        raise SystemExit(f"o comando terminou com status {status}")


def cmd_runs(args):
    cloud = _cloud(args)
    bucket = cloud.results_bucket
    keys = cloud.list_keys(bucket, f"results/{args.profile + '/' if args.profile else ''}")
    for k in sorted(k for k in keys if k.endswith("/summary.json")):
        s = cloud.get_json(bucket, k)
        print(f"{s['run_id']:<48} {s['valid']}/{s['tests']} validos, {s['valid_after_retry']}/{s['retried']} refeitos")


def _run_ids(cloud, profile: str) -> list[str]:
    """Execucoes de um perfil gravadas no S3 (as que ja tem summary.json, ou seja, terminaram)."""
    keys = cloud.list_keys(cloud.results_bucket, f"results/{profile}/")
    return sorted(k[len("results/"):-len("/summary.json")] for k in keys if k.endswith("/summary.json"))


def cmd_collect(args):
    from .collect import collect_run
    from .metrics import collect_run_metrics

    cloud = _cloud(args)
    if bool(args.run) == bool(args.profile):
        raise SystemExit("informe --run ou --profile")
    runs = [args.run] if args.run else _run_ids(cloud, args.profile)
    for run in runs:
        print(f"== {run}")
        if not args.metrics_only:
            collect_run(cloud, run, force=args.force)
        collect_run_metrics(cloud, run, force=args.force)


def cmd_archive(args):
    from .archive import archive

    archive(_cloud(args), args.label, stacks=tuple(args.stacks) if args.stacks else None)


def cmd_report(args):
    cloud = _cloud(args)
    bucket = cloud.results_bucket
    prefix = f"results/{args.run}/"
    keys = set(cloud.list_keys(bucket, prefix))
    rows = []
    for k in sorted(k for k in keys if k.endswith("/metadata.json")):
        m = cloud.get_json(bucket, k)
        d = k.rsplit("/", 1)[0]
        c = cloud.get_json(bucket, f"{d}/collect.json") if f"{d}/collect.json" in keys else {}
        p = m.get("wrk2", {}).get("percentiles_ms", {})
        rows.append({
            "teste": m["test_id"], "alvo": m["target"]["key"], "carga": m["load"], "rps": m["rate"],
            "valido": m.get("valid"), "reset_ok": m.get("reset_ok"),
            "req": m.get("wrk2", {}).get("requests"), "hist": m.get("wrk2", {}).get("histogram_count"),
            "C": m.get("measure", {}).get("connections"),
            "p50": p.get("p50"), "p95": p.get("p95"), "p99": p.get("p99"),
            # em porcentagem: o gerador costuma ficar abaixo de 1% e duas casas decimais da fracao arredondavam a zero
            "cpu_ger_%": None if m.get("generator_cpu", {}).get("mean") is None else round(100 * m["generator_cpu"]["mean"], 1),
            "req_api": c.get("requests_api"), "reports": c.get("reports_matched"),
            "cobrado_ms": c.get("billed_duration_ms_mean"), "frios": c.get("cold_starts"),
            "frios_aq": (c.get("warmup") or {}).get("cold_starts"),
            "init_ms": (c.get("warmup") or {}).get("init_duration_ms_median"),
            "problemas": "; ".join(m.get("problems", [])),
        })
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return
    cols = ["teste", "valido", "reset_ok", "req", "hist", "C", "p50", "p95", "p99", "cpu_ger_%", "req_api",
            "reports", "cobrado_ms", "frios", "frios_aq", "init_ms"]
    fmt = lambda v: f"{v:.2f}" if isinstance(v, float) else ("-" if v is None else str(v))
    print("  ".join(cols))
    for r in rows:
        print("  ".join(fmt(r[c]) for c in cols))
        if r["problemas"]:
            print(f"    problemas: {r['problemas']}")


def cmd_pricing(args):
    from . import pricing

    services = sorted({s.service for s in pricing.BULK_SELECTORS})
    offers = {svc: pricing.fetch_bulk(svc) for svc in services}
    ec2 = None
    if args.with_ec2:
        raw = load_raw(find_config(args.config))
        ec2 = pricing.query_ec2(_cloud(args), raw["containers"]["ec2_instance_type"])
    path = pricing.save(pricing.build_snapshot(offers, ec2), Path(args.out))
    snap = pricing.load(path)
    for key, item in snap["prices"].items():
        print(f"  {key:<32} {item['usd']:.10f} USD/{item['unit']}  ({item['publication_date']})")
    print(f"gravado em {path}" + (" (sem EC2 e EBS: use --with-ec2 com credenciais)" if not ec2 else ""))


def _load_tests(cloud, run_ids: list[str]) -> tuple[list, dict]:
    bucket = cloud.results_bucket
    tests, plan = [], None
    for run in run_ids:
        keys = set(cloud.list_keys(bucket, f"results/{run}/"))
        if f"results/{run}/plan.json" not in keys:
            raise SystemExit(f"execucao {run} nao encontrada em s3://{bucket}/results/")
        plan = plan or cloud.get_json(bucket, f"results/{run}/plan.json")
        for k in sorted(k for k in keys if k.endswith("/metadata.json")):
            d = k.rsplit("/", 1)[0]
            coll = cloud.get_json(bucket, f"{d}/collect.json") if f"{d}/collect.json" in keys else None
            tests.append((cloud.get_json(bucket, k), coll))
    return tests, plan


def cmd_lowrate(args):
    from . import lowrate

    out = Path(args.out) / "lowrate"
    if args.saved:
        print(lowrate.reanalyze(_cloud(args), out, args.saved))
    else:
        print(lowrate.analyze(_cloud(args), out, args.label))


def cmd_capacity(args):
    from . import capacity_pilot

    raw = load_raw(find_config(args.config))
    out = Path(args.out) / "piloto-capacidade"
    print(capacity_pilot.analyze(_cloud(args), args.runs, raw, out))
    print(f"tabelas em {out}")


def cmd_memory(args):
    from . import memory_pilot, pricing

    snap_path = Path(args.pricing) if args.pricing else pricing.latest(Path(args.pricing_dir))
    snapshot = pricing.load(snap_path)
    tests, plan = _load_tests(_cloud(args), args.runs)
    params = plan["parameters"]
    out = Path(args.out) / (args.runs[0].split("/")[0])
    result = memory_pilot.analyze(
        tests, snapshot, snap_path.name, args.runs,
        memories=list(params["memories_mb"]), loads=list(params["loads"]), rates=list(params["rates"]), out_dir=out,
    )
    print(Path(result["summary"]).read_text(encoding="utf8"))
    print(f"tabelas e figura em {out}")


def cmd_cost(args):
    from . import cost_model, pricing

    snap_path = Path(args.pricing) if args.pricing else pricing.latest(Path(args.pricing_dir))
    if args.from_tests:
        rows = cost_model.rows_from_csv(Path(args.from_tests))
        summary = cost_model.analyze_rows(rows, [], pricing.load(snap_path), snap_path.name,
                                          sorted({r.run_id for r in rows}), load_raw(find_config(args.config)),
                                          Path(args.out) / "custo")
        print(summary.read_text(encoding="utf8"))
        print(f"tabelas em {summary.parent}")
        return
    cloud = _cloud(args)
    runs = args.runs or cost_model.runs_of(cloud, args.profile)
    summary = cost_model.analyze(cost_model.load_tests(cloud, runs), pricing.load(snap_path), snap_path.name, runs,
                                 load_raw(find_config(args.config)), Path(args.out) / "custo")
    print(summary.read_text(encoding="utf8"))
    print(f"tabelas em {summary.parent}")


def cmd_decompose(args):
    from . import cost_model, decomposition

    cloud = _cloud(args)
    runs = args.runs or cost_model.runs_of(cloud, args.profile)
    summary = decomposition.decompose(cloud, runs, Path(args.out) / "decomposicao")
    print(summary.read_text(encoding="utf8"))
    print(f"tabelas em {summary.parent}")


def cmd_latency(args):
    from . import cost_model, latency

    cloud = _cloud(args)
    runs = args.runs or cost_model.runs_of(cloud, args.profile)
    summary = latency.analyze(latency.load_tests(cloud, runs), runs, Path(args.out) / "latencia", args.resamples)
    print(summary.read_text(encoding="utf8"))
    print(f"tabelas em {summary.parent}")


def cmd_cur(args):
    from . import cost_model, cur_check, pricing

    snap_path = Path(args.pricing) if args.pricing else pricing.latest(Path(args.pricing_dir))
    cloud = _cloud(args)
    runs = args.runs or cost_model.runs_of(cloud, args.profile)
    summary = cur_check.check(cloud, runs, load_raw(find_config(args.config)), pricing.load(snap_path), snap_path.name,
                              Path(args.out) / "cur")
    print(summary.read_text(encoding="utf8"))
    print(f"tabelas em {summary.parent}")


def cmd_figures(args):
    from . import figures

    analysis = Path(args.analysis)
    burst = args.burst_run or max(d.name for d in (analysis / "rajadas").iterdir() if not d.name.startswith("ensaio"))
    figures.build(analysis, Path(args.out), Path(args.pricing_dir), load_raw(find_config(args.config)), burst)


def cmd_export_raw(args):
    """Copia limpa dos dados brutos para publicar: conta, IP do gerador e e-mails trocados."""
    import yaml

    from . import export_raw

    account, ips = args.account, list(args.ip or [])
    if not account or not ips:
        import boto3

        session = boto3.Session()
        account = account or session.client("sts").get_caller_identity()["Account"]
        if not ips:
            ips = [a["PublicIp"] for a in session.client("ec2").describe_addresses()["Addresses"] if a.get("PublicIp")]
    extras = list(args.extra or [])
    local = Path(args.local)
    if local.exists():
        extras += [v for v in (yaml.safe_load(local.read_text(encoding="utf8")) or {}).values()
                   if isinstance(v, str) and "@" in v]
    pairs = export_raw.pairs_for(account, ips, extras, args.other_ip)
    out = Path(args.out)
    report = export_raw.export_tree(Path(args.src), out, pairs)
    export_raw.write_manifest(out)
    print(f"{report.files} arquivos, {report.bytes_in / 1e6:.0f} MB lidos; trocas: {report.replaced}")
    if report.leftovers:
        print(f"{len(report.leftovers)} arquivos com algo a conferir:")
        print("\n".join(report.leftovers[:50]))
        raise SystemExit(1)
    print(f"sem pendencias; pacote em {out}")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="bench", description="Executor e coleta do aws-compute-models-benchmark")
    ap.add_argument("--config", help="caminho do experiment.yaml (padrao: BENCH_CONFIG, /opt/bench ou config/)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def profile_window(sp, window_default=None):
        sp.add_argument("--profile", required=True, help="ensaio-lambda, piloto-memoria, bateria...")
        sp.add_argument("--window", required=window_default is None, default=window_default,
                        help="manha, tarde, noite ou manual")

    sp = sub.add_parser("plan", help="mostra a ordem sorteada de uma janela, sem tocar na AWS")
    profile_window(sp)
    sp.add_argument("--date", required=True, help="AAAA-MM-DD (entra na semente)")
    sp.set_defaults(fn=cmd_plan)

    sp = sub.add_parser("run", help="roda uma janela (no gerador)")
    profile_window(sp)
    sp.add_argument("--date", help="AAAA-MM-DD; padrao: hoje no fuso de Recife")
    sp.add_argument("--dry-run", action="store_true", help="so mostra o plano e os comandos do wrk2")
    sp.set_defaults(fn=cmd_run)

    sp = sub.add_parser("remote", help="dispara `bench run` no gerador pelo SSM")
    profile_window(sp, window_default="manual")
    sp.add_argument("--timeout-h", type=int, default=6)
    sp.add_argument("--wait", action="store_true", help="acompanha ate o fim e mostra a saida")
    sp.set_defaults(fn=cmd_remote)

    sp = sub.add_parser("burst", help="rajadas de cold start (no gerador, fora das janelas da bateria)")
    sp.add_argument("--ensaio", action="store_true", help="rodada minima: rajada de 5, 1 ciclo, 1 memoria e 1 carga")
    sp.set_defaults(fn=cmd_burst)

    sp = sub.add_parser("burst-remote", help="dispara `bench burst` no gerador pelo SSM")
    sp.add_argument("--ensaio", action="store_true")
    sp.add_argument("--timeout-h", type=int, default=2)
    sp.add_argument("--wait", action="store_true", help="acompanha ate o fim e mostra a saida")
    sp.set_defaults(fn=cmd_burst_remote)

    sp = sub.add_parser("burst-analyze", help="liga as rajadas aos logs da Lambda e do API Gateway e resume")
    sp.add_argument("--run", required=True, help="id em results/rajadas/ (ex.: 2026-11-21-100000)")
    sp.add_argument("--out", default="../results/analysis", help="pasta das tabelas")
    sp.set_defaults(fn=cmd_burst_analyze)

    sp = sub.add_parser("fargate-diag", help="diagnostico das pausas do Fargate: plan, run, collect ou analyze")
    sp.add_argument("action", choices=["plan", "run", "collect", "analyze"])
    sp.add_argument("--ensaio", action="store_true", help="uma etapa de 2 min com o monitor")
    sp.add_argument("--run", help="id em results/fargate-diag/ (collect e analyze)")
    sp.add_argument("--out", default="../results/analysis", help="pasta das tabelas")
    sp.set_defaults(fn=cmd_fargate_diag)

    sp = sub.add_parser("notify", help="manda um aviso de teste pelo topico de alertas da loadgen")
    sp.add_argument("--subject", default="bench: aviso de teste")
    sp.add_argument("--message", default="Aviso de teste do bench: o topico de alertas esta funcionando.")
    sp.set_defaults(fn=cmd_notify)

    sp = sub.add_parser("runs", help="lista as execucoes gravadas no S3")
    sp.add_argument("--profile")
    sp.set_defaults(fn=cmd_runs)

    sp = sub.add_parser("collect", help="coleta os logs da Lambda e do API Gateway e as metricas do CloudWatch")
    sp.add_argument("--run", help="id da execucao, como em `bench runs`")
    sp.add_argument("--profile", help="todas as execucoes terminadas deste perfil (ex.: bateria)")
    sp.add_argument("--force", action="store_true", help="coleta de novo os testes ja coletados")
    sp.add_argument("--metrics-only", action="store_true", help="so as metricas do CloudWatch")
    sp.set_defaults(fn=cmd_collect)

    sp = sub.add_parser("archive", help="exporta os grupos de log inteiros das stacks para o bucket de resultados")
    sp.add_argument("--label", help="nome da foto em logs-archive/ (padrao: data e hora UTC)")
    sp.add_argument("--stacks", nargs="+", help="so estas stacks (padrao: todas as do experimento)")
    sp.set_defaults(fn=cmd_archive)

    sp = sub.add_parser("report", help="tabela por teste de uma execucao (wrk2, validacao e coleta)")
    sp.add_argument("--run", required=True)
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(fn=cmd_report)

    sp = sub.add_parser("pricing", help="congela os precos da AWS (Price List API) em pricing/snapshot-<data>.json")
    sp.add_argument("--out", default="../pricing", help="pasta dos snapshots (padrao: pricing/ na raiz)")
    sp.add_argument("--with-ec2", action="store_true", help="inclui EC2 e EBS pela Query API (precisa de credenciais)")
    sp.set_defaults(fn=cmd_pricing)

    sp = sub.add_parser("lowrate", help="analise do cenario de baixa taxa: chance de cold start por tempo parado")
    sp.add_argument("--label", help="nome dos dados ligados em results/lowrate/ (padrao: inicio da sonda)")
    sp.add_argument("--saved", metavar="ROTULO", help="refaz a analise com os dados ja ligados, sem precisar da stack")
    sp.add_argument("--out", default="../results/analysis", help="pasta da tabela")
    sp.set_defaults(fn=cmd_lowrate)

    sp = sub.add_parser("capacity", help="analise do piloto de capacidade: CPU por requisicao e tarefas por cenario")
    sp.add_argument("--runs", nargs="+", required=True, help="ids das execucoes do perfil piloto-capacidade")
    sp.add_argument("--out", default="../results/analysis", help="pasta das tabelas e do bloco capacity")
    sp.set_defaults(fn=cmd_capacity)

    sp = sub.add_parser("memory", help="analise do piloto de memoria: custo x p95 e a memoria escolhida")
    sp.add_argument("--runs", nargs="+", required=True, help="ids das execucoes (uma por janela)")
    sp.add_argument("--pricing", help="snapshot de precos (padrao: o mais recente em pricing/)")
    sp.add_argument("--pricing-dir", default="../pricing")
    sp.add_argument("--out", default="../results/analysis", help="pasta das tabelas e da figura")
    sp.set_defaults(fn=cmd_memory)

    sp = sub.add_parser("cost", help="modelo de custo: custo por milhao, custo mensal e ponto de equilibrio")
    sp.add_argument("--profile", default="bateria", help="perfil cujas execucoes entram (padrao: bateria)")
    sp.add_argument("--runs", nargs="+", help="so estas execucoes, no lugar de todas as do perfil")
    sp.add_argument("--pricing", help="snapshot de precos (padrao: o mais recente em pricing/)")
    sp.add_argument("--pricing-dir", default="../pricing")
    sp.add_argument("--out", default="../results/analysis", help="pasta das tabelas")
    sp.add_argument("--from-tests", help="tests.csv de uma analise anterior, no lugar do bucket (sem AWS)")
    sp.set_defaults(fn=cmd_cost)

    sp = sub.add_parser("latency", help="analise de latencia: percentis, comparacao entre modelos e horario")
    sp.add_argument("--profile", default="bateria", help="perfil cujas execucoes entram (padrao: bateria)")
    sp.add_argument("--runs", nargs="+", help="so estas execucoes, no lugar de todas as do perfil")
    sp.add_argument("--resamples", type=int, default=10_000, help="reamostras do bootstrap (padrao: 10.000)")
    sp.add_argument("--out", default="../results/analysis", help="pasta das tabelas")
    sp.set_defaults(fn=cmd_latency)

    sp = sub.add_parser("decompose", help="decomposicao da latencia: rede, entrada gerenciada, plataforma e codigo")
    sp.add_argument("--profile", default="bateria", help="perfil cujas execucoes entram (padrao: bateria)")
    sp.add_argument("--runs", nargs="+", help="so estas execucoes, no lugar de todas as do perfil")
    sp.add_argument("--out", default="../results/analysis", help="pasta das tabelas")
    sp.set_defaults(fn=cmd_decompose)

    sp = sub.add_parser("cur", help="conferencia do custo com a CUR: precos, uso cobrado e o que ficou fora do modelo")
    sp.add_argument("--profile", default="bateria", help="perfil cujas execucoes entram (padrao: bateria)")
    sp.add_argument("--runs", nargs="+", help="so estas execucoes, no lugar de todas as do perfil")
    sp.add_argument("--pricing", help="snapshot de precos (padrao: o mais recente em pricing/)")
    sp.add_argument("--pricing-dir", default="../pricing")
    sp.add_argument("--out", default="../results/analysis", help="pasta das tabelas")
    sp.set_defaults(fn=cmd_cur)

    sp = sub.add_parser("export-raw", help="copia limpa dos dados brutos (results, alb-logs, logs-archive) para publicar")
    sp.add_argument("--src", required=True, help="copia local do bucket (aws s3 sync)")
    sp.add_argument("--out", required=True, help="pasta do pacote limpo")
    sp.add_argument("--account", help="ID da conta (padrao: o da sessao da AWS)")
    sp.add_argument("--ip", action="append", help="IP publico do gerador (padrao: os IPs elasticos da conta)")
    sp.add_argument("--extra", action="append", help="outro texto a remover")
    sp.add_argument("--other-ip", action="append", help="outro IP de fora da AWS (por exemplo, o do seu computador); vira 198.51.100.N")
    sp.add_argument("--local", default="../config/local.yaml", help="e-mails deste arquivo tambem sao removidos")
    sp.set_defaults(fn=cmd_export_raw)

    sp = sub.add_parser("figures", help="figuras da monografia em PDF, a partir das tabelas das analises")
    sp.add_argument("--analysis", default="../results/analysis", help="pasta das tabelas das analises")
    sp.add_argument("--burst-run", help="execucao das rajadas (padrao: a mais recente que nao e ensaio)")
    sp.add_argument("--pricing-dir", default="../pricing")
    sp.add_argument("--out", default="../results/figuras", help="pasta das figuras")
    sp.set_defaults(fn=cmd_figures)

    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
