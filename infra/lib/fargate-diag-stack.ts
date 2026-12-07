import { CfnOutput, Stack } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as ecs from "aws-cdk-lib/aws-ecs";
import type { Construct } from "constructs";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { appImage, ContainerFront } from "./container-common.ts";
import type { ContainerStackProps } from "./fargate-stack.ts";

const MONITOR = join(import.meta.dirname, "..", "assets", "fargate-diag-monitor.mjs");

// Diagnóstico das pausas do Fargate. Um serviço com zero tarefas por variante, todos atrás
// do mesmo ALB; o `bench fargate-diag` liga um de cada vez. A imagem é a da bateria: o monitor entra pelo comando do
// contêiner (`node --import`), então a variante sem monitor é igual à da bateria.
export class FargateDiagStack extends Stack {
  constructor(scope: Construct, id: string, props: ContainerStackProps) {
    super(scope, id, props);
    const { config, vpc } = props;
    const port = config.containers.port;

    const front = new ContainerFront(this, "Front", {
      config,
      model: "fargate-diag",
      vpc,
      resultsBucket: props.resultsBucket,
      loadgenIp: props.loadgenIp,
    });
    const cluster = new ecs.Cluster(this, "Cluster", { vpc, containerInsightsV2: ecs.ContainerInsights.DISABLED });
    new CfnOutput(this, "ClusterName", { value: cluster.clusterName });
    const monitor = `data:text/javascript;base64,${readFileSync(MONITOR).toString("base64")}`;

    for (const v of config.fargateDiag.variants) {
      const task = new ecs.FargateTaskDefinition(this, `Task-${v.name}`, {
        cpu: v.cpuUnits,
        memoryLimitMiB: v.memoryMib,
        runtimePlatform: {
          cpuArchitecture: ecs.CpuArchitecture.X86_64,
          operatingSystemFamily: ecs.OperatingSystemFamily.LINUX,
        },
      });
      front.addAppContainer(task, appImage(props.repository, props.imageTag), "fargate", v.monitor ? {
        command: ["node", "--import", monitor, "src/server.mjs"],
        environment: { MODEL: "fargate", PORT: String(port), DIAG_VARIANT: v.name },
      } : {});
      const service = new ecs.FargateService(this, `Service-${v.name}`, {
        cluster,
        taskDefinition: task,
        desiredCount: 0,
        assignPublicIp: true,
        vpcSubnets: { subnetType: ec2.SubnetType.PUBLIC },
        securityGroups: [front.taskSecurityGroup],
        platformVersion: ecs.FargatePlatformVersion.LATEST,
        minHealthyPercent: 100,
        maxHealthyPercent: 200,
        circuitBreaker: { rollback: true },
      });
      front.targetGroup.addTarget(service.loadBalancerTarget({ containerName: "App", containerPort: port }));
      new CfnOutput(this, `ServiceName${v.name}`, { value: service.serviceName });
    }
  }
}
