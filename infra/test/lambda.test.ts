import { test } from "node:test";
import assert from "node:assert/strict";
import { App, Tags } from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import { ACCESS_LOG_FIELDS } from "../lib/bench-function.ts";
import { LambdaStack } from "../lib/lambda-stack.ts";
import { config, env } from "./fixtures.ts";

function synth() {
  const app = new App();
  Tags.of(app).add("Project", config.project);
  const stack = new LambdaStack(app, "lambda", { env, config });
  Tags.of(stack).add("Model", "lambda");
  return Template.fromStack(stack);
}

const t = synth();

test("uma funcao, uma HTTP API e dois grupos de log (funcao e access log) por memoria", () => {
  t.resourceCountIs("AWS::Lambda::Function", 2);
  t.resourceCountIs("AWS::ApiGatewayV2::Api", 2);
  t.resourceCountIs("AWS::Logs::LogGroup", 4);
  for (const memoryMb of config.lambda.memoriesMb) {
    t.hasResourceProperties("AWS::Lambda::Function", { MemorySize: memoryMb });
  }
});

test("funcao em Node 24, x86_64, timeout de 30 s e log em JSON", () => {
  t.allResourcesProperties("AWS::Lambda::Function", {
    Runtime: "nodejs24.x",
    Architectures: ["x86_64"],
    Handler: "lambda.handler",
    Timeout: 30,
    LoggingConfig: Match.objectLike({ LogFormat: "JSON" }),
    Environment: { Variables: { MODEL: "lambda", BENCH_RESET: "0" } },
  });
});

test("sem concorrencia reservada nem provisionada", () => {
  const fns = Object.values(t.findResources("AWS::Lambda::Function"));
  for (const fn of fns) assert.equal(fn.Properties.ReservedConcurrentExecutions, undefined);
  t.resourceCountIs("AWS::Lambda::Alias", 0);
});

test("HTTP API no formato 2.0, com limite de taxa acima do maior cenario", () => {
  t.allResourcesProperties("AWS::ApiGatewayV2::Integration", { PayloadFormatVersion: "2.0" });
  t.allResourcesProperties("AWS::ApiGatewayV2::Stage", {
    DefaultRouteSettings: { ThrottlingRateLimit: 1000, ThrottlingBurstLimit: 2000 },
  });
});

test("cada estagio grava access log em JSON no proprio grupo", () => {
  const stages = Object.values(t.findResources("AWS::ApiGatewayV2::Stage")) as any[];
  const accessGroups = Object.keys(t.findResources("AWS::Logs::LogGroup")).filter((id) => id.startsWith("AccessLogs"));
  assert.equal(stages.length, 2);
  assert.equal(accessGroups.length, 2);
  const destinations = stages.map((st) => st.Properties.AccessLogSettings.DestinationArn["Fn::GetAtt"][0]).sort();
  assert.deepEqual(destinations, accessGroups.sort());
  for (const st of stages) {
    const format = JSON.parse(st.Properties.AccessLogSettings.Format);
    assert.deepEqual(format, ACCESS_LOG_FIELDS);
  }
});

test("access log traz as latencias e o requestId da invocacao", () => {
  for (const field of ["requestTimeEpoch", "status", "responseLatency", "integrationLatency", "integrationRequestId"]) {
    assert.ok(field in ACCESS_LOG_FIELDS, `falta ${field}`);
  }
  assert.equal(ACCESS_LOG_FIELDS.integrationRequestId, "$context.integration.requestId");
});

test("grupos de log somem com a stack e tem retencao", () => {
  const groups = Object.values(t.findResources("AWS::Logs::LogGroup"));
  for (const g of groups) {
    assert.equal(g.DeletionPolicy, "Delete");
    assert.equal(g.Properties.RetentionInDays, 30);
  }
});

test("saidas com a funcao, a URL e o grupo do access log de cada memoria", () => {
  const outputs = Object.keys(t.toJSON().Outputs);
  const expected = [128, 1769].flatMap((m) => [`Function${m}`, `Url${m}`, `AccessLogGroup${m}`]);
  assert.deepEqual(outputs.sort(), expected.sort());
});

test("funcao carrega as tags Project e Model", () => {
  t.hasResourceProperties("AWS::Lambda::Function", {
    Tags: Match.arrayWith([
      { Key: "Model", Value: "lambda" },
      { Key: "Project", Value: config.project },
    ]),
  });
});
