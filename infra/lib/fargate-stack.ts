import { CfnOutput, Stack, type StackProps } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import type * as ecr from "aws-cdk-lib/aws-ecr";
import * as ecs from "aws-cdk-lib/aws-ecs";
import type * as s3 from "aws-cdk-lib/aws-s3";
import type { Construct } from "constructs";
import type { BenchConfig } from "./config.ts";
import { appImage, ContainerFront } from "./container-common.ts";

export interface ContainerStackProps extends StackProps {
  config: BenchConfig;
  vpc: ec2.IVpc;
  resultsBucket: s3.IBucket;
  repository: ecr.IRepository;
  imageTag: string;
  loadgenIp: string;
}

// Fargate: cluster, tarefa de 1 vCPU e 2 GB, serviço com zero tarefas atrás do ALB.
// O executor muda o número de tarefas por API em cada cenário.
export class FargateStack extends Stack {
  constructor(scope: Construct, id: string, props: ContainerStackProps) {
    super(scope, id, props);
    const { config, vpc } = props;
    const cfg = config.containers;

    const front = new ContainerFront(this, "Front", {
      config,
      model: "fargate",
      vpc,
      resultsBucket: props.resultsBucket,
      loadgenIp: props.loadgenIp,
    });

    // Sem Container Insights: as métricas padrão do serviço (CPU e memória por minuto) bastam e não cobram à parte.
    const cluster = new ecs.Cluster(this, "Cluster", { vpc, containerInsightsV2: ecs.ContainerInsights.DISABLED });

    const task = new ecs.FargateTaskDefinition(this, "Task", {
      cpu: cfg.cpuUnits,
      memoryLimitMiB: cfg.fargateMemoryMib,
      runtimePlatform: {
        cpuArchitecture: ecs.CpuArchitecture.X86_64,
        operatingSystemFamily: ecs.OperatingSystemFamily.LINUX,
      },
    });
    front.addAppContainer(task, appImage(props.repository, props.imageTag), "fargate");

    const service = new ecs.FargateService(this, "Service", {
      cluster,
      taskDefinition: task,
      // Nasce sem tarefas; um deploy posterior não mexe no número que o executor ajustou (o template não muda).
      desiredCount: 0,
      // IP público só para baixar a imagem do ECR sem NAT.
      assignPublicIp: true,
      vpcSubnets: { subnetType: ec2.SubnetType.PUBLIC },
      securityGroups: [front.taskSecurityGroup],
      platformVersion: ecs.FargatePlatformVersion.LATEST,
      minHealthyPercent: 100,
      maxHealthyPercent: 200,
      // Um deploy com imagem quebrada falha em minutos e volta a versao anterior, em vez de esperar ate 3 h.
      circuitBreaker: { rollback: true },
    });
    front.targetGroup.addTarget(service.loadBalancerTarget({ containerName: "App", containerPort: cfg.port }));

    new CfnOutput(this, "ClusterName", { value: cluster.clusterName });
    new CfnOutput(this, "ServiceName", { value: service.serviceName });
  }
}
