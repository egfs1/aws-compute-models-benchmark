import { CfnOutput, Duration, RemovalPolicy } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import type * as ecr from "aws-cdk-lib/aws-ecr";
import * as ecs from "aws-cdk-lib/aws-ecs";
import * as elbv2 from "aws-cdk-lib/aws-elasticloadbalancingv2";
import * as logs from "aws-cdk-lib/aws-logs";
import type * as s3 from "aws-cdk-lib/aws-s3";
import { Construct } from "constructs";
import { ALB_LOG_PREFIX } from "./base-stack.ts";
import type { BenchConfig } from "./config.ts";

const RETENTION: Record<number, logs.RetentionDays> = {
  7: logs.RetentionDays.ONE_WEEK,
  14: logs.RetentionDays.TWO_WEEKS,
  30: logs.RetentionDays.ONE_MONTH,
  60: logs.RetentionDays.TWO_MONTHS,
  90: logs.RetentionDays.THREE_MONTHS,
};

export interface ContainerFrontProps {
  config: BenchConfig;
  model: "fargate" | "ec2" | "ec2-intel" | "fargate-diag";
  vpc: ec2.IVpc;
  resultsBucket: s3.IBucket;
  // IP elástico do gerador: o único endereço que o ALB aceita.
  loadgenIp: string;
}

// O que Fargate e EC2 têm igual: ALB só para o gerador, target group com checagem rápida, security
// group das tarefas (só o ALB entra), grupo de log do contêiner e logs de acesso do ALB no S3.
export class ContainerFront extends Construct {
  readonly alb: elbv2.ApplicationLoadBalancer;
  readonly targetGroup: elbv2.ApplicationTargetGroup;
  readonly taskSecurityGroup: ec2.SecurityGroup;
  readonly logGroup: logs.LogGroup;
  readonly port: number;

  constructor(scope: Construct, id: string, props: ContainerFrontProps) {
    super(scope, id);
    const { config, vpc, model } = props;
    const cfg = config.containers;
    this.port = cfg.port;
    const retention = RETENTION[cfg.logRetentionDays];
    if (!retention) throw new Error(`containers.log_retention_days deve ser um de ${Object.keys(RETENTION).join(", ")}`);

    const albSg = new ec2.SecurityGroup(this, "AlbSg", {
      vpc,
      description: `ALB do ${model}: so o gerador de carga entra`,
      allowAllOutbound: false,
    });
    albSg.addIngressRule(ec2.Peer.ipv4(`${props.loadgenIp}/32`), ec2.Port.tcp(80), "gerador de carga");

    this.alb = new elbv2.ApplicationLoadBalancer(this, "Alb", {
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PUBLIC },
      internetFacing: true,
      securityGroup: albSg,
      // Menor que o keepAliveTimeout de 65 s do servidor: o ALB nunca reutiliza uma conexão que o Node fechou.
      idleTimeout: Duration.seconds(60),
    });
    // Política de entrega na base (prefixo alb-logs/); a coleta copia os arquivos da janela de cada teste.
    this.alb.setAttribute("access_logs.s3.enabled", "true");
    this.alb.setAttribute("access_logs.s3.bucket", props.resultsBucket.bucketName);
    this.alb.setAttribute("access_logs.s3.prefix", `${ALB_LOG_PREFIX}/${model}`);

    const hc = cfg.healthCheck;
    this.targetGroup = new elbv2.ApplicationTargetGroup(this, "Tg", {
      vpc,
      port: cfg.port,
      protocol: elbv2.ApplicationProtocol.HTTP,
      targetType: elbv2.TargetType.IP,
      // Padrões da AWS: 30 s, 5 checagens e 300 s de drenagem, o que faria cada troca levar minutos.
      healthCheck: {
        path: hc.path,
        interval: Duration.seconds(hc.intervalS),
        timeout: Duration.seconds(hc.timeoutS),
        healthyThresholdCount: hc.healthyThreshold,
        unhealthyThresholdCount: hc.unhealthyThreshold,
        healthyHttpCodes: "200",
      },
      deregistrationDelay: Duration.seconds(cfg.deregistrationDelayS),
    });
    // HTTP: o ALB não tem certificado sem um domínio. Limitação registrada (a HTTP API da Lambda é HTTPS).
    this.alb.addListener("Http", { port: 80, open: false, defaultTargetGroups: [this.targetGroup] });

    // Tarefas com IP público só para baixar a imagem sem NAT; a entrada vem só do ALB (regra criada
    // pelo CDK quando o serviço entra no target group).
    this.taskSecurityGroup = new ec2.SecurityGroup(this, "TaskSg", {
      vpc,
      description: `Tarefas do ${model}: so o ALB entra`,
      allowAllOutbound: true,
    });

    this.logGroup = new logs.LogGroup(this, "Logs", { retention, removalPolicy: RemovalPolicy.DESTROY });

    new CfnOutput(scope, "Url", { value: `http://${this.alb.loadBalancerDnsName}` });
    new CfnOutput(scope, "LoadBalancerFullName", { value: this.alb.loadBalancerFullName });
    new CfnOutput(scope, "TargetGroupArn", { value: this.targetGroup.targetGroupArn });
    new CfnOutput(scope, "TargetGroupFullName", { value: this.targetGroup.targetGroupFullName });
    new CfnOutput(scope, "LogGroup", { value: this.logGroup.logGroupName });
  }

  // Contêiner do app: a mesma imagem nos dois modelos, só MODEL muda.
  addAppContainer(task: ecs.TaskDefinition, image: ecs.ContainerImage, model: string, extra: Partial<ecs.ContainerDefinitionOptions> = {}) {
    return task.addContainer("App", {
      image,
      portMappings: [{ containerPort: this.port }],
      environment: { MODEL: model, PORT: String(this.port) },
      logging: ecs.LogDrivers.awsLogs({ streamPrefix: "app", logGroup: this.logGroup }),
      // Desligamento limpo: o app termina as requisições em andamento ao receber SIGTERM.
      stopTimeout: Duration.seconds(30),
      ...extra,
    });
  }
}

export function appImage(repository: ecr.IRepository, tag: string): ecs.ContainerImage {
  return ecs.ContainerImage.fromEcrRepository(repository, tag);
}
