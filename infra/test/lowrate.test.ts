import { test } from "node:test";
import assert from "node:assert/strict";
import { App, Tags } from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import { LowrateStack, lowrateWindow, rateExpression } from "../lib/lowrate-stack.ts";
import { config, env } from "./fixtures.ts";

function synth() {
  const app = new App();
  Tags.of(app).add("Project", config.project);
  const stack = new LowrateStack(app, "lowrate", { env, config: { ...config, lowrate: { ...config.lowrate, enabled: true } } });
  return Template.fromStack(stack);
}

const t = synth();

test("janela da sonda: inicio no fuso do gerador e fim depois das horas pedidas", () => {
  assert.deepEqual(lowrateWindow("2026-11-18T06:00", 48, "America/Recife"), {
    startDate: "2026-11-18T09:00:00.000Z",
    endDate: "2026-11-20T09:00:00.000Z",
  });
  assert.throws(() => lowrateWindow("2026-11-18", 48, "America/Recife"), /invalido/);
  assert.equal(rateExpression(1), "rate(1 minute)");
  assert.equal(rateExpression(20), "rate(20 minutes)");
});

test("uma copia da Lambda de 1769 MB por intervalo e uma com PC, cada uma com a propria HTTP API", () => {
  const fns = Object.values(t.findResources("AWS::Lambda::Function")).filter(
    (f: any) => f.Properties.MemorySize === 1769,
  );
  assert.equal(fns.length, 5);
  t.resourceCountIs("AWS::ApiGatewayV2::Api", 5);
  t.hasResourceProperties("AWS::Lambda::Alias", { Name: "live", ProvisionedConcurrencyConfig: { ProvisionedConcurrentExecutions: 1 } });
  t.resourceCountIs("AWS::Lambda::Alias", 1);
});

test("um agendamento por alvo, na taxa do intervalo, sem nova tentativa, dentro da janela", () => {
  const schedules = Object.values(t.findResources("AWS::Scheduler::Schedule")) as any[];
  assert.deepEqual(
    schedules.map((s) => s.Properties.ScheduleExpression).sort(),
    ["rate(1 minute)", "rate(10 minutes)", "rate(20 minutes)", "rate(20 minutes)", "rate(5 minutes)"],
  );
  for (const s of schedules) {
    assert.equal(s.Properties.StartDate, "2026-11-18T09:00:00.000Z");
    assert.equal(s.Properties.EndDate, "2026-11-20T09:00:00.000Z");
    assert.equal(s.Properties.Target.RetryPolicy.MaximumRetryAttempts, 0);
    assert.equal(s.Properties.FlexibleTimeWindow.Mode, "OFF");
  }
});

test("a sonda e uma Lambda de Node 24 sem nova tentativa automatica", () => {
  t.hasResourceProperties("AWS::Lambda::Function", {
    Handler: "prober.handler", Runtime: "nodejs24.x", Architectures: ["x86_64"], MemorySize: 256,
  });
  t.hasResourceProperties("AWS::Lambda::EventInvokeConfig", { MaximumRetryAttempts: 0 });
  t.hasOutput("ProberLogGroup", {});
});

test("tags Model: copias lambda, controle lambda-pc, sonda shared", () => {
  const fns = Object.values(t.findResources("AWS::Lambda::Function")) as any[];
  const model = (f: any) => f.Properties.Tags?.find((x: any) => x.Key === "Model")?.Value;
  const byHandler = (h: string) => fns.filter((f) => f.Properties.Handler === h).map(model).sort();
  assert.deepEqual(byHandler("prober.handler"), ["shared"]);
  assert.deepEqual(byHandler("lambda.handler"), ["lambda", "lambda", "lambda", "lambda", "lambda-pc"]);
});

test("a sonda pede conexao nova a cada requisicao", async () => {
  const { readFileSync } = await import("node:fs");
  const src = readFileSync(new URL("../lowrate/prober.mjs", import.meta.url), "utf8");
  assert.match(src, /agent: false/);
  assert.match(src, /apigw-requestid/);
  assert.ok(Match);
});
