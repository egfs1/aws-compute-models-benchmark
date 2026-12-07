import { test } from "node:test";
import assert from "node:assert/strict";
import { App, Tags } from "aws-cdk-lib";
import { Template } from "aws-cdk-lib/assertions";
import { BaseStack } from "../lib/base-stack.ts";
import { FargateDiagStack } from "../lib/fargate-diag-stack.ts";
import { LoadgenStack } from "../lib/loadgen-stack.ts";
import { config, env } from "./fixtures.ts";

const app = new App();
Tags.of(app).add("Project", config.project);
const base = new BaseStack(app, "base", { env, config });
const loadgen = new LoadgenStack(app, "loadgen", { env, config, vpc: base.vpc, resultsBucket: base.resultsBucket, version: "v" });
const t = Template.fromStack(new FargateDiagStack(app, "fargate-diag", {
  env, config, vpc: base.vpc, resultsBucket: base.resultsBucket, repository: base.repository,
  imageTag: "app-abc1234", loadgenIp: loadgen.publicIp,
}));
const tasks = Object.values(t.findResources("AWS::ECS::TaskDefinition")) as any[];
const variant = (name: string) =>
  tasks.find((x) => x.Properties.ContainerDefinitions[0].Environment.some((e: any) => e.Value === name));

test("diag: um servico por variante, todos com zero tarefas e no mesmo target group", () => {
  const services = Object.values(t.findResources("AWS::ECS::Service")) as any[];
  assert.equal(services.length, 3);
  assert.ok(services.every((s) => s.Properties.DesiredCount === 0));
  assert.equal(new Set(services.map((s) => JSON.stringify(s.Properties.LoadBalancers[0].TargetGroupArn))).size, 1);
  t.resourceCountIs("AWS::ElasticLoadBalancingV2::TargetGroup", 1);
});

test("diag: a variante sem monitor e igual a da bateria; as outras so mudam o comando e o tamanho", () => {
  const plain = tasks.find((x) => x.Properties.ContainerDefinitions[0].Command === undefined);
  assert.equal(plain.Properties.Cpu, "1024");
  assert.equal(plain.Properties.Memory, "2048");
  assert.equal(variant("v1m").Properties.Cpu, "1024");
  assert.equal(variant("v2m").Properties.Cpu, "2048");
  assert.equal(variant("v2m").Properties.Memory, "4096");
  for (const name of ["v1m", "v2m"]) {
    const [cmd, flag, url, server] = variant(name).Properties.ContainerDefinitions[0].Command;
    assert.deepEqual([cmd, flag, server], ["node", "--import", "src/server.mjs"]);
    assert.ok(url.startsWith("data:text/javascript;base64,"));
    assert.ok(url.length < 20_000);
  }
});
