import { CfnOutput, Stack } from "aws-cdk-lib";
import * as autoscaling from "aws-cdk-lib/aws-autoscaling";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as ecs from "aws-cdk-lib/aws-ecs";
import * as iam from "aws-cdk-lib/aws-iam";
import type { Construct } from "constructs";
import { appImage, ContainerFront } from "./container-common.ts";
import type { ContainerStackProps } from "./fargate-stack.ts";

export interface Ec2StackProps extends ContainerStackProps {
  // ec2: c7a.medium (AMD, sem SMT), uma tarefa por instancia. ec2-intel: Intel com hyperthreading (c5.large,
  // 1 nucleo e 2 threads), uma tarefa de 1 vCPU por thread, para a vCPU ser a mesma meia-nucleo do Fargate.
  model?: "ec2" | "ec2-intel";
  instanceType?: string;
  tasksPerInstance?: number;
  memoryReservationMib?: number;
}

// ECS sobre EC2: Auto Scaling Group sem créditos de CPU com zero instâncias, capacity provider sem escala
// gerenciada e as tarefas em awsvpc como no Fargate. O executor liga as instâncias do bloco de uma vez e,
// entre os testes, muda só o número de tarefas.
export class Ec2Stack extends Stack {
  constructor(scope: Construct, id: string, props: Ec2StackProps) {
    super(scope, id, props);
    const { config, vpc } = props;
    const cfg = config.containers;
    const model = props.model ?? "ec2";
    const instanceType = props.instanceType ?? cfg.ec2InstanceType;
    const tasksPerInstance = props.tasksPerInstance ?? 1;
    const memoryReservationMib = props.memoryReservationMib ?? cfg.ec2MemoryReservationMib;
    if (cfg.maxTasks % tasksPerInstance !== 0) {
      throw new Error(`containers.max_tasks (${cfg.maxTasks}) precisa ser multiplo das tarefas por instancia (${tasksPerInstance})`);
    }

    const front = new ContainerFront(this, "Front", {
      config,
      model,
      vpc,
      resultsBucket: props.resultsBucket,
      loadgenIp: props.loadgenIp,
    });

    const cluster = new ecs.Cluster(this, "Cluster", { vpc, containerInsightsV2: ecs.ContainerInsights.DISABLED });

    // Instâncias sem entrada nenhuma: em awsvpc cada tarefa tem a própria interface, com o security group das tarefas.
    const instanceSg = new ec2.SecurityGroup(this, "InstanceSg", {
      vpc,
      description: "Instancias do ECS: sem entrada; as tarefas tem interface propria",
      allowAllOutbound: true,
    });

    const instanceRole = new iam.Role(this, "InstanceRole", {
      assumedBy: new iam.ServicePrincipal("ec2.amazonaws.com"),
      managedPolicies: [iam.ManagedPolicy.fromAwsManagedPolicyName("service-role/AmazonEC2ContainerServiceforEC2Role")],
    });

    // Launch template explícito: contas novas não criam mais launch configurations.
    const launchTemplate = new ec2.LaunchTemplate(this, "LaunchTemplate", {
      instanceType: new ec2.InstanceType(instanceType),
      // AMI otimizada para ECS (Amazon Linux 2023), resolvida no deploy; o ID vai para os metadados do teste.
      machineImage: ecs.EcsOptimizedImage.amazonLinux2023(ecs.AmiHardwareType.STANDARD),
      userData: ec2.UserData.forLinux(),
      role: instanceRole,
      securityGroup: instanceSg,
      requireImdsv2: true,
      // Monitoramento detalhado: a CPU por instância a cada minuto, e não a cada 5.
      detailedMonitoring: true,
      associatePublicIpAddress: true,
      blockDevices: [
        {
          deviceName: "/dev/xvda",
          volume: ec2.BlockDeviceVolume.ebs(30, { volumeType: ec2.EbsDeviceVolumeType.GP3, encrypted: true }),
        },
      ],
    });

    const asg = new autoscaling.AutoScalingGroup(this, "Asg", {
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PUBLIC },
      launchTemplate,
      minCapacity: 0,
      maxCapacity: cfg.maxTasks / tasksPerInstance,
      // Sem desiredCapacity: um deploy posterior não volta o número que o executor ajustou.
    });

    const capacityProvider = new ecs.AsgCapacityProvider(this, "CapacityProvider", {
      autoScalingGroup: asg,
      // Sem escala gerenciada: a capacidade de cada cenário é fixa e definida pelo executor.
      enableManagedScaling: false,
      enableManagedTerminationProtection: false,
      machineImageType: ecs.MachineImageType.AMAZON_LINUX_2,
    });
    // O CDK cria um gancho de drenagem (Lambda, SNS e lifecycle hook) que espera as tarefas saírem antes
    // de terminar uma instância. No fim do bloco o executor zera as tarefas antes das instâncias, então
    // o gancho termina na hora; ele fica para não depender de uma opção que o CDK tirou da API pública.
    cluster.addAsgCapacityProvider(capacityProvider);

    const task = new ecs.Ec2TaskDefinition(this, "Task", { networkMode: ecs.NetworkMode.AWS_VPC });
    front.addAppContainer(task, appImage(props.repository, props.imageTag), model, {
      // 1 vCPU por tarefa (a instância inteira no ec2, uma thread no ec2-intel); memória como reserva.
      cpu: cfg.cpuUnits,
      memoryReservationMiB: memoryReservationMib,
    });

    const service = new ecs.Ec2Service(this, "Service", {
      cluster,
      taskDefinition: task,
      desiredCount: 0,
      vpcSubnets: { subnetType: ec2.SubnetType.PUBLIC },
      securityGroups: [front.taskSecurityGroup],
      capacityProviderStrategies: [{ capacityProvider: capacityProvider.capacityProviderName, weight: 1 }],
      // ec2: uma tarefa por instância, a mesma unidade de 1 vCPU da tarefa do Fargate. ec2-intel: as instâncias
      // são enchidas (binpack por CPU), e a reserva de CPU e memória limita cada uma a tasksPerInstance tarefas.
      ...(tasksPerInstance === 1
        ? { placementConstraints: [ecs.PlacementConstraint.distinctInstances()] }
        : { placementStrategies: [ecs.PlacementStrategy.packedByCpu()] }),
      minHealthyPercent: 100,
      maxHealthyPercent: 200,
      // Um deploy com imagem quebrada falha em minutos e volta a versao anterior, em vez de esperar ate 3 h.
      circuitBreaker: { rollback: true },
    });
    front.targetGroup.addTarget(service.loadBalancerTarget({ containerName: "App", containerPort: cfg.port }));

    new CfnOutput(this, "ClusterName", { value: cluster.clusterName });
    new CfnOutput(this, "ServiceName", { value: service.serviceName });
    new CfnOutput(this, "AsgName", { value: asg.autoScalingGroupName });
    new CfnOutput(this, "TasksPerInstance", { value: String(tasksPerInstance) });
  }
}
