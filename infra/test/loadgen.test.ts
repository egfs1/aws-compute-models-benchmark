import { test } from "node:test";
import assert from "node:assert/strict";
import { App, Tags } from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import { BaseStack } from "../lib/base-stack.ts";
import type { BenchConfig } from "../lib/config.ts";
import { LoadgenStack, localToUtcIso, shiftTime } from "../lib/loadgen-stack.ts";
import { config, env } from "./fixtures.ts";

function synth(cfg: BenchConfig = config) {
  const app = new App();
  Tags.of(app).add("Project", cfg.project);
  const base = new BaseStack(app, "base", { env, config: cfg });
  const stack = new LoadgenStack(app, "loadgen", {
    env,
    config: cfg,
    vpc: base.vpc,
    resultsBucket: base.resultsBucket,
    version: "v-teste",
  });
  Tags.of(stack).add("Model", "shared");
  return Template.fromStack(stack);
}

const t = synth();
const json = JSON.stringify(t.toJSON());

function statements(): any[] {
  return Object.values(t.findResources("AWS::IAM::Policy")).flatMap((p: any) => p.Properties.PolicyDocument.Statement);
}

function schedules(): Record<string, any> {
  return Object.fromEntries(
    Object.values(t.findResources("AWS::Scheduler::Schedule")).map((s: any) => [s.Properties.Name, s.Properties]),
  );
}

test("uma instancia c7a.large em sub-rede publica, sem chave SSH e com IMDSv2", () => {
  t.resourceCountIs("AWS::EC2::Instance", 1);
  const [instance] = Object.values(t.findResources("AWS::EC2::Instance")) as any[];
  assert.equal(instance.Properties.InstanceType, "c7a.large");
  assert.equal(instance.Properties.KeyName, undefined);
  t.hasResourceProperties("AWS::EC2::LaunchTemplate", {
    LaunchTemplateData: { MetadataOptions: { HttpTokens: "required" } },
  });
});

test("disco gp3 criptografado", () => {
  t.hasResourceProperties("AWS::EC2::Instance", {
    BlockDeviceMappings: [{ DeviceName: "/dev/xvda", Ebs: { VolumeSize: 16, VolumeType: "gp3", Encrypted: true } }],
  });
});

test("security group sem nenhuma porta de entrada", () => {
  const groups = Object.values(t.findResources("AWS::EC2::SecurityGroup")) as any[];
  assert.equal(groups.length, 1);
  assert.equal(groups[0].Properties.SecurityGroupIngress, undefined);
  t.resourceCountIs("AWS::EC2::SecurityGroupIngress", 0);
});

test("deploy espera o sinal do boot, e o user data compila o wrk2 no commit fixo", () => {
  const [instance] = Object.values(t.findResources("AWS::EC2::Instance")) as any[];
  assert.deepEqual(instance.CreationPolicy, { ResourceSignal: { Timeout: "PT20M" } });
  assert.ok(json.includes("set -euo pipefail"));
  assert.ok(json.includes("git checkout --detach 44a94c17d8e6a0bac8559b53da76848e430cb7a7"));
  assert.ok(json.includes("install -m 0755 wrk /usr/local/bin/wrk2"));
  assert.ok(json.includes("cfn-signal"));
});

test("user data instala o bench fixado, a configuracao e o commit, e confere a instalacao", () => {
  assert.ok(json.includes("/opt/bench/venv/bin/pip install --no-cache-dir -r /opt/bench/src/requirements.txt"));
  assert.ok(json.includes("ln -sf /opt/bench/venv/bin/bench /usr/local/bin/bench"));
  assert.ok(json.includes("/opt/bench/experiment.yaml"));
  assert.ok(json.includes("echo v-teste > /opt/bench/COMMIT"));
  assert.ok(json.includes("bench plan --profile ensaio-lambda"));
  // \\n no JSON do template = \n literal no script, que o printf transforma em quebra de linha
  assert.ok(json.includes("printf '[Service]\\\\nLimitNOFILE=65536\\\\n'"));
});

test("papel le os assets do bench no bucket do bootstrap", () => {
  const reads = statements().filter((s) => [s.Action].flat().some((a: string) => a.startsWith("s3:GetObject")));
  assert.ok(JSON.stringify(reads).includes(":s3:::cdk-hnb659fds-assets-111111111111-us-east-1/*"));
});

test("IP elastico associado a instancia e exportado", () => {
  t.resourceCountIs("AWS::EC2::EIP", 1);
  t.resourceCountIs("AWS::EC2::EIPAssociation", 1);
  const outputs = Object.keys(t.toJSON().Outputs);
  assert.ok(outputs.includes("InstanceId"));
  assert.ok(outputs.includes("PublicIp"));
});

test("papel com SSM e sem acao de escrita em todos os recursos", () => {
  t.hasResourceProperties("AWS::IAM::Role", {
    AssumeRolePolicyDocument: Match.objectLike({
      Statement: [Match.objectLike({ Principal: { Service: "ec2.amazonaws.com" } })],
    }),
    ManagedPolicyArns: Match.arrayWith([Match.objectLike({ "Fn::Join": Match.arrayWith([Match.arrayWith([Match.stringLikeRegexp("AmazonSSMManagedInstanceCore")])]) })]),
  });
  const writes = /^(lambda:(Update|Put|Delete)|ecs:Update|autoscaling:(Set|Update)|ec2:(Start|Stop))/;
  for (const s of statements()) {
    const actions: string[] = [s.Action].flat();
    if (actions.some((a) => writes.test(a))) assert.notEqual(s.Resource, "*", `${actions.join(", ")} em "*"`);
  }
});

test("escritas presas aos prefixos das stacks de modelo", () => {
  const text = JSON.stringify(statements());
  assert.ok(text.includes(":function:lambda-*"), "funcoes da lambda e da lambda-pc");
  assert.ok(text.includes(":service/fargate-*"));
  assert.ok(text.includes(":service/ec2-*"));
  assert.ok(text.includes(":autoScalingGroupName/ec2-*"));
  assert.ok(text.includes(":log-group:lambda-*"));
});

test("le e grava no bucket de resultados", () => {
  const s3 = statements().find((s) => [s.Action].flat().includes("s3:PutObject"));
  assert.ok(s3, "falta a permissao de gravar resultados");
  assert.ok(JSON.stringify(s3.Resource).includes("Results"));
});

test("agendamentos nascem desligados, no fuso de Recife", () => {
  const all = schedules();
  assert.deepEqual(Object.keys(all).sort(), [
    "run-manha", "run-noite", "run-tarde", "start-manha", "start-noite", "start-tarde", "stop",
  ]);
  const [groupId] = Object.keys(t.findResources("AWS::Scheduler::ScheduleGroup"));
  t.hasResourceProperties("AWS::Scheduler::ScheduleGroup", { Name: "aws-compute-models-benchmark" });
  for (const s of Object.values(all)) {
    assert.equal(s.State, "DISABLED");
    assert.equal(s.ScheduleExpressionTimezone, "America/Recife");
    assert.deepEqual(s.GroupName, { Ref: groupId });
  }
});

test("horarios: liga 15 min antes, roda na hora e desliga depois do limite da ultima janela", () => {
  const all = schedules();
  assert.equal(all["start-manha"].ScheduleExpression, "cron(45 5 * * ? *)");
  assert.equal(all["run-manha"].ScheduleExpression, "cron(0 6 * * ? *)");
  assert.equal(all["run-noite"].ScheduleExpression, "cron(0 18 * * ? *)");
  // 18:00 + 6 h + 15 min = 00:15 do dia seguinte
  assert.equal(all.stop.ScheduleExpression, "cron(15 0 * * ? *)");
});

test("cada janela dispara o bench pelo SSM com o limite de 6 h", () => {
  const run = schedules()["run-tarde"];
  assert.equal(run.Target.Arn, "arn:aws:scheduler:::aws-sdk:ssm:sendCommand");
  const input = JSON.stringify(run.Target.Input);
  assert.ok(input.includes("/usr/local/bin/bench run --profile bateria --window tarde"));
  assert.ok(input.includes("21600"));
  assert.ok(input.includes("ssm/tarde"));
});

test("agendamentos ligados quando a configuracao pede", () => {
  const on = synth({ ...config, loadgen: { ...config.loadgen, schedulesEnabled: true, scheduleUntil: "2026-11-16" } });
  for (const s of Object.values(on.findResources("AWS::Scheduler::Schedule")) as any[]) {
    assert.equal(s.Properties.State, "ENABLED");
    // 17/11 as 05:44 em Recife (um minuto antes de ligar para a manha), em UTC
    assert.equal(s.Properties.EndDate, "2026-11-17T08:44:00.000Z");
  }
});

test("agendamentos ligados exigem um ultimo dia", () => {
  assert.throws(
    () => synth({ ...config, loadgen: { ...config.loadgen, schedulesEnabled: true } }),
    /schedule_until/,
  );
});

test("sem ultimo dia, os agendamentos nao tem data de fim", () => {
  for (const s of Object.values(schedules())) assert.equal(s.EndDate, undefined);
});

test("janelas do piloto: 5h, 12h e 19h com 7 h cabem, e o desligamento fica para 2h15", () => {
  const pilot = synth({
    ...config,
    loadgen: {
      ...config.loadgen,
      windows: [{ name: "manha", start: "05:00" }, { name: "tarde", start: "12:00" }, { name: "noite", start: "19:00" }],
      windowTimeoutH: 7,
    },
  });
  const stop = Object.values(pilot.findResources("AWS::Scheduler::Schedule")).find((s: any) => s.Properties.Name === "stop") as any;
  assert.equal(stop.Properties.ScheduleExpression, "cron(15 2 * * ? *)");
});

test("recusa desligamento que invade a hora de ligar no dia seguinte", () => {
  const late = {
    ...config,
    loadgen: { ...config.loadgen, windows: [{ name: "manha", start: "06:00" }, { name: "noite", start: "23:40" }] },
  };
  assert.throws(() => synth(late), /invade o dia seguinte/);
});

test("localToUtcIso usa o deslocamento do fuso", () => {
  assert.equal(localToUtcIso("2026-11-17", 5 * 60 + 44, "America/Recife"), "2026-11-17T08:44:00.000Z");
  assert.equal(localToUtcIso("2026-11-17", 0, "UTC"), "2026-11-17T00:00:00.000Z");
  assert.throws(() => localToUtcIso("17/11/2026", 0, "UTC"), /AAAA-MM-DD/);
});

test("recusa janelas que se sobrepoem", () => {
  const overlapping = { ...config, loadgen: { ...config.loadgen, windowTimeoutH: 7 } };
  assert.throws(() => synth(overlapping), /invade a janela/);
});

test("shiftTime da a volta no dia", () => {
  assert.deepEqual(shiftTime("00:10", -15), { hour: 23, minute: 55 });
  assert.deepEqual(shiftTime("18:00", 375), { hour: 0, minute: 15 });
  assert.throws(() => shiftTime("6h", 0), /HH:MM/);
});

test("instancia e grupo de agendamentos carregam as tags", () => {
  t.hasResourceProperties("AWS::EC2::Instance", {
    Tags: Match.arrayWith([
      { Key: "Model", Value: "shared" },
      { Key: "Project", Value: "aws-compute-models-benchmark" },
    ]),
  });
  t.hasResourceProperties("AWS::Scheduler::ScheduleGroup", {
    Tags: Match.arrayWith([{ Key: "Project", Value: "aws-compute-models-benchmark" }]),
  });
});

test("avisos: topico com o e-mail dos alertas, publicacao pelo gerador e regra de falha do SSM", () => {
  t.hasResourceProperties("AWS::SNS::Subscription", { Protocol: "email", Endpoint: "teste@example.com" });
  const publish = statements().find((s) => [s.Action].flat().includes("sns:Publish"));
  assert.ok(publish, "o gerador precisa publicar o resumo da janela");
  const [rule] = Object.values(t.findResources("AWS::Events::Rule")) as any[];
  const pattern = rule.Properties.EventPattern;
  assert.deepEqual(pattern.source, ["aws.ssm"]);
  assert.deepEqual(pattern["detail-type"], ["EC2 Command Invocation Status-change Notification"]);
  assert.deepEqual(pattern.detail.status, ["Failed", "TimedOut", "Cancelled"]);
  assert.ok(pattern.detail["instance-id"], "a regra fica presa ao gerador");
  assert.equal(rule.Properties.Targets.length, 1);
  // Qualquer <...> no modelo que nao seja um campo do evento faz a AWS recusar a regra.
  const tr = rule.Properties.Targets[0].InputTransformer;
  const names = JSON.stringify(tr.InputTemplate).match(/<[^>]*>/g) ?? [];
  for (const n of names) assert.ok(n.slice(1, -1) in tr.InputPathsMap, `variavel desconhecida no aviso: ${n}`);
  t.hasOutput("AlertTopicArn", {});
});

test("o wrk2 compila com o patch de fase e o deploy falha se ele nao se aplicar", () => {
  assert.ok(json.includes("c->thread->start + c->thread_start"), "falta o patch de fase no user data");
  assert.ok(json.includes("grep -q '1000000.0 / thread->throughput' src/wrk.c"));
  assert.ok(json.includes("+fase > /usr/local/share/wrk2.commit"));
  assert.ok(json.includes("grep -q 'c->has_pending && maxAge > c->start' src/wrk.c"), "falta a correcao dos timeouts");
});

