import { test } from "node:test";
import assert from "node:assert/strict";
import { App, Tags } from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import { BaseStack } from "../lib/base-stack.ts";
import { Ec2Stack } from "../lib/ec2-stack.ts";
import { FargateStack } from "../lib/fargate-stack.ts";
import { LoadgenStack } from "../lib/loadgen-stack.ts";
import { config, env } from "./fixtures.ts";

function synth() {
  const app = new App();
  Tags.of(app).add("Project", config.project);
  const base = new BaseStack(app, "base", { env, config });
  const loadgen = new LoadgenStack(app, "loadgen", {
    env,
    config,
    vpc: base.vpc,
    resultsBucket: base.resultsBucket,
    version: "v",
  });
  const props = {
    env,
    config,
    vpc: base.vpc,
    resultsBucket: base.resultsBucket,
    repository: base.repository,
    imageTag: "app-abc1234",
    loadgenIp: loadgen.publicIp,
  };
  const fargate = new FargateStack(app, "fargate", props);
  Tags.of(fargate).add("Model", "fargate");
  const ec2 = new Ec2Stack(app, "ec2", props);
  Tags.of(ec2).add("Model", "ec2");
  const intel = new Ec2Stack(app, "ec2-intel", {
    ...props, model: "ec2-intel", instanceType: "c5.large", tasksPerInstance: 2, memoryReservationMib: 1024,
  });
  Tags.of(intel).add("Model", "ec2-intel");
  return {
    fargate: Template.fromStack(fargate), ec2: Template.fromStack(ec2), intel: Template.fromStack(intel),
    base: Template.fromStack(base),
  };
}

const t = synth();
const both = [
  ["fargate", t.fargate],
  ["ec2", t.ec2],
  ["ec2-intel", t.intel],
] as const;

for (const [model, tpl] of both) {
  test(`${model}: ALB HTTP que so aceita o IP do gerador`, () => {
    tpl.hasResourceProperties("AWS::ElasticLoadBalancingV2::LoadBalancer", { Scheme: "internet-facing" });
    tpl.hasResourceProperties("AWS::ElasticLoadBalancingV2::Listener", { Port: 80, Protocol: "HTTP" });
    const groups = Object.values(tpl.findResources("AWS::EC2::SecurityGroup")) as any[];
    const ingress = groups.flatMap((g) => g.Properties.SecurityGroupIngress ?? []);
    assert.equal(ingress.length, 1, "so a regra do gerador");
    assert.equal(ingress[0].FromPort, 80);
    assert.ok(JSON.stringify(ingress[0].CidrIp).includes("/32"));
    assert.ok(!JSON.stringify(groups).includes("0.0.0.0/0\",\"Description\":\"Allow from anyone"));
  });

  test(`${model}: target group com checagem a cada 5 s, 2 checagens e 10 s de drenagem`, () => {
    tpl.hasResourceProperties("AWS::ElasticLoadBalancingV2::TargetGroup", {
      Port: 8080,
      TargetType: "ip",
      HealthCheckPath: "/health",
      HealthCheckIntervalSeconds: 5,
      HealthCheckTimeoutSeconds: 4,
      HealthyThresholdCount: 2,
      UnhealthyThresholdCount: 2,
      TargetGroupAttributes: Match.arrayWith([{ Key: "deregistration_delay.timeout_seconds", Value: "10" }]),
    });
  });

  test(`${model}: logs de acesso do ALB no bucket de resultados`, () => {
    tpl.hasResourceProperties("AWS::ElasticLoadBalancingV2::LoadBalancer", {
      LoadBalancerAttributes: Match.arrayWith([
        { Key: "access_logs.s3.enabled", Value: "true" },
        { Key: "access_logs.s3.prefix", Value: `alb-logs/${model}` },
      ]),
    });
    tpl.hasResourceProperties("AWS::ElasticLoadBalancingV2::LoadBalancer", {
      LoadBalancerAttributes: Match.arrayWith([{ Key: "idle_timeout.timeout_seconds", Value: "60" }]),
    });
  });

  test(`${model}: tarefas so recebem do ALB, na porta 8080`, () => {
    const rules = Object.values(tpl.findResources("AWS::EC2::SecurityGroupIngress")) as any[];
    assert.equal(rules.length, 1);
    assert.equal(rules[0].Properties.FromPort, 8080);
    assert.ok(rules[0].Properties.SourceSecurityGroupId, "a origem e o security group do ALB");
  });

  test(`${model}: servico nasce com zero tarefas, mesma imagem e MODEL=${model}`, () => {
    tpl.hasResourceProperties("AWS::ECS::Service", { DesiredCount: 0 });
    const [td] = Object.values(tpl.findResources("AWS::ECS::TaskDefinition")) as any[];
    const [c] = td.Properties.ContainerDefinitions;
    assert.ok(JSON.stringify(c.Image).includes(":app-abc1234"));
    // O CDK acrescenta AWS_REGION nas tarefas do EC2; o que importa e MODEL e PORT.
    const vars = Object.fromEntries(c.Environment.map((e: any) => [e.Name, e.Value]));
    assert.equal(vars.MODEL, model);
    assert.equal(vars.PORT, "8080");
    assert.deepEqual(c.PortMappings, [{ ContainerPort: 8080, Protocol: "tcp" }]);
    assert.equal(td.Properties.NetworkMode, "awsvpc");
  });

  test(`${model}: grupo de log some com a stack, e saidas para o executor`, () => {
    for (const g of Object.values(tpl.findResources("AWS::Logs::LogGroup")) as any[]) {
      assert.equal(g.DeletionPolicy, "Delete");
      assert.equal(g.Properties.RetentionInDays, 30);
    }
    const outputs = Object.keys(tpl.toJSON().Outputs);
    for (const o of ["Url", "ClusterName", "ServiceName", "TargetGroupArn", "LoadBalancerFullName", "TargetGroupFullName", "LogGroup"]) {
      assert.ok(outputs.includes(o), `falta a saida ${o}`);
    }
  });

  test(`${model}: sem NAT Gateway`, () => {
    tpl.resourceCountIs("AWS::EC2::NatGateway", 0);
  });
}

test("fargate: tarefa de 1 vCPU e 2 GB, x86_64, IP publico so para baixar a imagem", () => {
  t.fargate.hasResourceProperties("AWS::ECS::TaskDefinition", {
    Cpu: "1024",
    Memory: "2048",
    RequiresCompatibilities: ["FARGATE"],
    RuntimePlatform: { CpuArchitecture: "X86_64", OperatingSystemFamily: "LINUX" },
  });
  t.fargate.hasResourceProperties("AWS::ECS::Service", {
    LaunchType: "FARGATE",
    NetworkConfiguration: { AwsvpcConfiguration: Match.objectLike({ AssignPublicIp: "ENABLED" }) },
  });
});

test("ec2: c7a.medium com AMI do ECS, IMDSv2, monitoramento detalhado e disco gp3 criptografado", () => {
  t.ec2.hasResourceProperties("AWS::EC2::LaunchTemplate", {
    LaunchTemplateData: Match.objectLike({
      InstanceType: "c7a.medium",
      Monitoring: { Enabled: true },
      MetadataOptions: Match.objectLike({ HttpTokens: "required" }),
      BlockDeviceMappings: [{ DeviceName: "/dev/xvda", Ebs: { VolumeSize: 30, VolumeType: "gp3", Encrypted: true } }],
    }),
  });
  assert.ok(JSON.stringify(t.ec2.toJSON()).includes("ecs/optimized-ami/amazon-linux-2023/recommended/image_id"));
  t.ec2.resourceCountIs("AWS::AutoScaling::LaunchConfiguration", 0);
});

test("ec2: ASG de 0 a 20 instancias, sem desiredCapacity", () => {
  const [asg] = Object.values(t.ec2.findResources("AWS::AutoScaling::AutoScalingGroup")) as any[];
  assert.equal(asg.Properties.MinSize, "0");
  assert.equal(asg.Properties.MaxSize, "20");
  assert.equal(asg.Properties.DesiredCapacity, undefined);
});

test("ec2: capacity provider sem escala gerenciada e uma tarefa por instancia", () => {
  t.ec2.hasResourceProperties("AWS::ECS::CapacityProvider", {
    AutoScalingGroupProvider: Match.objectLike({ ManagedTerminationProtection: "DISABLED" }),
  });
  const [cp] = Object.values(t.ec2.findResources("AWS::ECS::CapacityProvider")) as any[];
  const scaling = cp.Properties.AutoScalingGroupProvider.ManagedScaling;
  assert.ok(scaling === undefined || scaling.Status === "DISABLED", JSON.stringify(scaling));
  t.ec2.hasResourceProperties("AWS::ECS::Service", {
    PlacementConstraints: [{ Type: "distinctInstance" }],
    CapacityProviderStrategy: [Match.objectLike({ Weight: 1 })],
  });
  t.ec2.hasResourceProperties("AWS::ECS::TaskDefinition", {
    RequiresCompatibilities: ["EC2"],
    ContainerDefinitions: [Match.objectLike({ Cpu: 1024, MemoryReservation: 1024 })],
  });
});

test("tags Model por stack", () => {
  t.fargate.hasResourceProperties("AWS::ECS::Cluster", {
    Tags: Match.arrayWith([{ Key: "Model", Value: "fargate" }]),
  });
  t.ec2.hasResourceProperties("AWS::ECS::Cluster", {
    Tags: Match.arrayWith([{ Key: "Model", Value: "ec2" }]),
  });
  // As instancias herdam as tags pelo ASG (PropagateAtLaunch).
  t.ec2.hasResourceProperties("AWS::AutoScaling::AutoScalingGroup", {
    Tags: Match.arrayWith([{ Key: "Model", PropagateAtLaunch: true, Value: "ec2" }]),
  });
});

test("base: o ELB de us-east-1 pode gravar os logs de acesso em alb-logs/", () => {
  const policy = JSON.stringify(t.base.findResources("AWS::S3::BucketPolicy"));
  assert.ok(policy.includes("AlbAccessLogs"));
  assert.ok(policy.includes(":iam::127311923021:root"));
  assert.ok(policy.includes("alb-logs/*/AWSLogs/111111111111/*"));
});

test("ec2-intel: c5.large, ASG de 0 a 10, duas tarefas de 1 vCPU por instancia, empacotadas", () => {
  t.intel.hasResourceProperties("AWS::EC2::LaunchTemplate", {
    LaunchTemplateData: Match.objectLike({ InstanceType: "c5.large" }),
  });
  t.intel.hasResourceProperties("AWS::AutoScaling::AutoScalingGroup", { MinSize: "0", MaxSize: "10" });
  t.intel.hasResourceProperties("AWS::ECS::Service", {
    PlacementStrategies: [{ Type: "binpack", Field: "CPU" }],
  });
  const svc = Object.values(t.intel.findResources("AWS::ECS::Service"))[0] as any;
  assert.equal(svc.Properties.PlacementConstraints, undefined, "sem distinctInstances: duas tarefas por instancia");
  t.intel.hasResourceProperties("AWS::ECS::TaskDefinition", {
    ContainerDefinitions: [Match.objectLike({
      Cpu: 1024, MemoryReservation: 1024,
      Environment: Match.arrayWith([{ Name: "MODEL", Value: "ec2-intel" }]),
    })],
  });
  t.intel.hasOutput("TasksPerInstance", { Value: "2" });
});

test("ec2-intel: o teto de tarefas precisa ser multiplo das tarefas por instancia", () => {
  const app = new App();
  const base = new BaseStack(app, "base", { env, config });
  assert.throws(() => new Ec2Stack(app, "x", {
    env, config: { ...config, containers: { ...config.containers, maxTasks: 21 } }, vpc: base.vpc,
    resultsBucket: base.resultsBucket, repository: base.repository, imageTag: "t", loadgenIp: "1.2.3.4",
    model: "ec2-intel", tasksPerInstance: 2,
  }), /multiplo/);
});
