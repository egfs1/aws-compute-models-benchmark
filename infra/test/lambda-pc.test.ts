import { test } from "node:test";
import assert from "node:assert/strict";
import { App, Tags } from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import { LambdaPcStack } from "../lib/lambda-pc-stack.ts";
import { config, env } from "./fixtures.ts";

function synth(cfg = config) {
  const app = new App();
  Tags.of(app).add("Project", cfg.project);
  const stack = new LambdaPcStack(app, "lambda-pc", { env, config: cfg });
  Tags.of(stack).add("Model", "lambda-pc");
  return Template.fromStack(stack);
}

const t = synth();

test("uma funcao, uma versao, um alias e uma HTTP API por memoria", () => {
  t.resourceCountIs("AWS::Lambda::Function", 1);
  t.resourceCountIs("AWS::Lambda::Version", 1);
  t.resourceCountIs("AWS::Lambda::Alias", 1);
  t.resourceCountIs("AWS::ApiGatewayV2::Api", 1);
  t.resourceCountIs("AWS::Logs::LogGroup", 2); // funcao e access log
  t.hasResourceProperties("AWS::Lambda::Function", { MemorySize: 1769 });
});

test("funcao igual a da Lambda, com MODEL=lambda-pc e sem BENCH_RESET", () => {
  t.allResourcesProperties("AWS::Lambda::Function", {
    Runtime: "nodejs24.x",
    Architectures: ["x86_64"],
    Handler: "lambda.handler",
    Timeout: 30,
    LoggingConfig: Match.objectLike({ LogFormat: "JSON" }),
    Environment: { Variables: { MODEL: "lambda-pc" } },
  });
});

test("alias live aponta para a versao publicada e nasce sem PC", () => {
  const [alias] = Object.values(t.findResources("AWS::Lambda::Alias"));
  assert.equal(alias.Properties.Name, "live");
  assert.equal(alias.Properties.ProvisionedConcurrencyConfig, undefined);
  assert.ok(alias.Properties.FunctionVersion["Fn::GetAtt"], "o alias deve apontar para uma versao, nao para $LATEST");
  const fns = Object.values(t.findResources("AWS::Lambda::Function"));
  for (const fn of fns) assert.equal(fn.Properties.ReservedConcurrentExecutions, undefined);
});

test("HTTP API chama o alias, nao a funcao", () => {
  const [aliasId] = Object.keys(t.findResources("AWS::Lambda::Alias"));
  t.hasResourceProperties("AWS::ApiGatewayV2::Integration", {
    PayloadFormatVersion: "2.0",
    IntegrationUri: { Ref: aliasId },
  });
  t.allResourcesProperties("AWS::ApiGatewayV2::Stage", {
    DefaultRouteSettings: { ThrottlingRateLimit: 1000, ThrottlingBurstLimit: 2000 },
  });
});

test("estagio grava access log no proprio grupo", () => {
  const [accessGroup] = Object.keys(t.findResources("AWS::Logs::LogGroup")).filter((id) => id.startsWith("AccessLogs"));
  t.hasResourceProperties("AWS::ApiGatewayV2::Stage", {
    AccessLogSettings: { DestinationArn: { "Fn::GetAtt": [accessGroup, "Arn"] }, Format: Match.stringLikeRegexp("integrationLatency") },
  });
});

test("permissao de invocacao da API e do alias", () => {
  const [aliasId] = Object.keys(t.findResources("AWS::Lambda::Alias"));
  t.hasResourceProperties("AWS::Lambda::Permission", {
    Action: "lambda:InvokeFunction",
    Principal: "apigateway.amazonaws.com",
    FunctionName: { Ref: aliasId },
  });
});

test("saidas com funcao, alias, versao e URL de cada memoria", () => {
  const outputs = Object.keys(t.toJSON().Outputs);
  for (const prefix of ["Function", "Alias", "Version", "Url", "AccessLogGroup"]) {
    assert.ok(outputs.includes(`${prefix}1769`), `falta a saida ${prefix}1769`);
  }
});

test("tags Project e Model=lambda-pc", () => {
  t.hasResourceProperties("AWS::Lambda::Function", {
    Tags: Match.arrayWith([
      { Key: "Model", Value: "lambda-pc" },
      { Key: "Project", Value: "aws-compute-models-benchmark" },
    ]),
  });
});

test("recusa a stack sem memoria escolhida", () => {
  assert.throws(() => synth({ ...config, lambdaPc: { ...config.lambdaPc, memoriesMb: [] } }), /lambda_pc.memories_mb/);
});
