import { CfnOutput, Duration, RemovalPolicy, Stack, Tags, type StackProps } from "aws-cdk-lib";
import * as iam from "aws-cdk-lib/aws-iam";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";
import * as scheduler from "aws-cdk-lib/aws-scheduler";
import { Construct } from "constructs";
import { join } from "node:path";
import { appCode, benchApi, benchFunction } from "./bench-function.ts";
import type { BenchConfig } from "./config.ts";
import { localToUtcIso } from "./loadgen-stack.ts";

export interface LowrateStackProps extends StackProps {
  config: BenchConfig;
}

// "2026-11-18T06:00" no fuso dado -> instante UTC no formato do Scheduler, mais um deslocamento em horas.
export function lowrateWindow(start: string, hours: number, timeZone: string): { startDate: string; endDate: string } {
  const m = /^(\d{4}-\d{2}-\d{2})T(\d{2}):(\d{2})$/.exec(start);
  if (!m) throw new Error(`lowrate.start invalido: ${start} (use AAAA-MM-DDTHH:MM, no fuso do gerador)`);
  if (!(hours > 0)) throw new Error("lowrate.hours deve ser positivo");
  const startDate = localToUtcIso(m[1], Number(m[2]) * 60 + Number(m[3]), timeZone);
  const endDate = new Date(new Date(startDate).getTime() + hours * 3_600_000).toISOString();
  return { startDate, endDate };
}

export function rateExpression(minutes: number): string {
  if (!Number.isInteger(minutes) || minutes < 1) throw new Error(`intervalo invalido: ${minutes}`);
  return minutes === 1 ? "rate(1 minute)" : `rate(${minutes} minutes)`;
}

// Cenario de baixa taxa (cold start em funcao do tempo parado): uma copia identica da Lambda por intervalo,
// cada uma com a propria HTTP API, para um intervalo nao aquecer o outro; uma copia com Provisioned
// Concurrency como controle; e a sonda, chamada pelo Scheduler, que faz uma requisicao em conexao nova a cada
// intervalo e grava o resultado no proprio log. A stack existe so durante o cenario (lowrate.enabled) e some
// depois do arquivamento dos logs; o PC cobra enquanto ela existe.
export class LowrateStack extends Stack {
  constructor(scope: Construct, id: string, props: LowrateStackProps) {
    super(scope, id, props);
    const { config } = props;
    const cfg = config.lowrate;
    const code = appCode();
    const { startDate, endDate } = lowrateWindow(cfg.start, cfg.hours, config.loadgen.timezone);

    const probeLogs = new logs.LogGroup(this, "ProberLogs", {
      retention: logs.RetentionDays.ONE_MONTH,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    const prober = new lambda.Function(this, "Prober", {
      runtime: lambda.Runtime.NODEJS_24_X,
      architecture: lambda.Architecture.X86_64,
      handler: "prober.handler",
      code: lambda.Code.fromAsset(join(import.meta.dirname, "..", "lowrate")),
      memorySize: 256,
      timeout: Duration.seconds(60),
      logGroup: probeLogs,
      // Uma requisicao por invocacao: sem nova tentativa automatica, que duplicaria a amostra.
      retryAttempts: 0,
    });
    Tags.of(prober).add("Model", "shared");

    const role = new iam.Role(this, "SchedulerRole", {
      assumedBy: new iam.ServicePrincipal("scheduler.amazonaws.com", {
        conditions: { StringEquals: { "aws:SourceAccount": this.account } },
      }),
    });
    prober.grantInvoke(role);

    const targets: { name: string; interval: number; url: string }[] = [];
    const addTarget = (name: string, interval: number, pc: boolean) => {
      const scope = new Construct(this, name);
      const model = pc ? "lambda-pc" : "lambda";
      const fn = benchFunction(scope, { config, code, memoryMb: cfg.memoryMb, model });
      let target: lambda.IFunction = fn;
      if (pc) {
        target = new lambda.Alias(scope, "Live", {
          aliasName: config.lambdaPc.aliasName,
          version: fn.currentVersion,
          provisionedConcurrentExecutions: cfg.pcConcurrency,
        });
      }
      const api = benchApi(scope, config, cfg.memoryMb, `${config.project}-lowrate-${name.toLowerCase()}`, target);
      Tags.of(scope).add("Model", model);
      new CfnOutput(this, `Function${name}`, { value: fn.functionName });
      new CfnOutput(this, `Url${name}`, { value: api.apiEndpoint });
      targets.push({ name, interval, url: api.apiEndpoint });
    };
    for (const interval of cfg.intervalsMin) addTarget(`I${interval}`, interval, false);
    addTarget(`Pc${cfg.pcIntervalMin}`, cfg.pcIntervalMin, true);

    for (const t of targets) {
      new scheduler.CfnSchedule(this, `Probe${t.name}`, {
        name: `lowrate-${t.name.toLowerCase()}`,
        description: `Sonda de baixa taxa: ${t.name}, uma requisicao a cada ${t.interval} min`,
        state: "ENABLED",
        flexibleTimeWindow: { mode: "OFF" },
        scheduleExpression: rateExpression(t.interval),
        startDate,
        endDate,
        target: {
          arn: prober.functionArn,
          roleArn: role.roleArn,
          input: this.toJsonString({ target: t.name, interval_min: t.interval, url: `${t.url}${cfg.path}` }),
          retryPolicy: { maximumRetryAttempts: 0 },
        },
      });
    }

    new CfnOutput(this, "ProberLogGroup", { value: probeLogs.logGroupName });
    new CfnOutput(this, "Targets", { value: targets.map((t) => `${t.name}:${t.interval}`).join(",") });
    new CfnOutput(this, "StartDate", { value: startDate });
    new CfnOutput(this, "EndDate", { value: endDate });
  }
}
