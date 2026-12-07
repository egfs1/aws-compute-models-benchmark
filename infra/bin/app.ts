import { App, Tags } from "aws-cdk-lib";
import { execSync } from "node:child_process";
import { join } from "node:path";
import { BaseStack } from "../lib/base-stack.ts";
import { Ec2Stack } from "../lib/ec2-stack.ts";
import { FargateDiagStack } from "../lib/fargate-diag-stack.ts";
import { FargateStack } from "../lib/fargate-stack.ts";
import { loadConfig } from "../lib/config.ts";
import { LambdaPcStack } from "../lib/lambda-pc-stack.ts";
import { LambdaStack } from "../lib/lambda-stack.ts";
import { LoadgenStack } from "../lib/loadgen-stack.ts";
import { LowrateStack } from "../lib/lowrate-stack.ts";
import { STACKS } from "../lib/names.ts";

const config = loadConfig();
const app = new App();
const env = { account: process.env.CDK_DEFAULT_ACCOUNT, region: config.region };

// Tag Project em tudo; Model identifica o modelo de cada stack (shared para o que todos usam).
Tags.of(app).add("Project", config.project);

const base = new BaseStack(app, STACKS.base, { env, config });
Tags.of(base).add("Model", "shared");

// Git sempre a partir da raiz do repositorio, de onde quer que o CDK rode.
const repoRoot = join(import.meta.dirname, "..", "..");
function git(cmd: string, fallback: string): string {
  try {
    return execSync(`git -C "${repoRoot}" ${cmd}`, { encoding: "utf8" }).trim() || fallback;
  } catch {
    return fallback;
  }
}

// Commit do repositorio (com -dirty se houver mudanca nao commitada), gravado no gerador e em cada teste.
const version = git("describe --always --dirty", "sem-git");

// Tag da imagem dos conteineres: o ultimo commit que mexeu em app/. O `make image` usa a mesma regra.
// Mudancas nao commitadas em app/ nao entram na imagem: faca commit antes do make image.
const imageTag = `app-${git("log -1 --format=%h -- app", "sem-git")}`;

// Referencia a VPC e o bucket de resultados da base: o primeiro deploy da loadgen tambem atualiza a base (exports).
const loadgen = new LoadgenStack(app, STACKS.loadgen, {
  env,
  config,
  vpc: base.vpc,
  resultsBucket: base.resultsBucket,
  version,
});
Tags.of(loadgen).add("Model", "shared");

const lambdaStack = new LambdaStack(app, STACKS.lambda, { env, config });
Tags.of(lambdaStack).add("Model", "lambda");

// A lambda-pc usa a memoria escolhida no piloto; ate la, lambda_pc.memories_mb fica vazio e a stack nao existe.
if (config.lambdaPc.memoriesMb.length > 0) {
  const lambdaPcStack = new LambdaPcStack(app, STACKS.lambdaPc, { env, config });
  Tags.of(lambdaPcStack).add("Model", "lambda-pc");
} else {
  console.error("lambda-pc: lambda_pc.memories_mb vazio em config/experiment.yaml; stack omitida ate o piloto de memoria");
}

// Fargate e EC2 usam a VPC, o bucket e o ECR da base e o IP do gerador: apague-as antes de mexer na base.
const containerProps = {
  env,
  config,
  vpc: base.vpc,
  resultsBucket: base.resultsBucket,
  repository: base.repository,
  imageTag,
  loadgenIp: loadgen.publicIp,
};
const fargate = new FargateStack(app, STACKS.fargate, containerProps);
Tags.of(fargate).add("Model", "fargate");
const ec2Stack = new Ec2Stack(app, STACKS.ec2, containerProps);
Tags.of(ec2Stack).add("Model", "ec2");
// Segundo EC2, Intel com hyperthreading: separa o efeito do hardware (c7a, AMD sem SMT) do efeito do modelo.
// Fora da bateria desde 17/11/2026 (containers.ec2_intel.enabled: false): sem a flag, a stack nao existe.
const intel = config.containers.ec2Intel;
if (intel.enabled) {
  const ec2IntelStack = new Ec2Stack(app, STACKS.ec2Intel, {
    ...containerProps,
    model: "ec2-intel",
    instanceType: intel.instanceType,
    tasksPerInstance: intel.tasksPerInstance,
    memoryReservationMib: intel.memoryReservationMib,
  });
  Tags.of(ec2IntelStack).add("Model", "ec2-intel");
}

// Diagnostico das pausas do Fargate: so existe enquanto roda (fargate_diag.enabled).
if (config.fargateDiag.enabled) {
  const diag = new FargateDiagStack(app, STACKS.fargateDiag, containerProps);
  Tags.of(diag).add("Model", "fargate");
  Tags.of(diag).add("Scenario", "fargate-diag");
}

// Cenario de baixa taxa: so existe enquanto roda (lowrate.enabled); some depois do arquivamento dos logs.
if (config.lowrate.enabled) {
  const lowrate = new LowrateStack(app, STACKS.lowrate, { env, config });
  Tags.of(lowrate).add("Scenario", "lowrate");
}
