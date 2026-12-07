import { ArnFormat, CfnOutput, Duration, Stack, type StackProps } from "aws-cdk-lib";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as events from "aws-cdk-lib/aws-events";
import * as targets from "aws-cdk-lib/aws-events-targets";
import * as iam from "aws-cdk-lib/aws-iam";
import type * as s3 from "aws-cdk-lib/aws-s3";
import * as s3assets from "aws-cdk-lib/aws-s3-assets";
import * as scheduler from "aws-cdk-lib/aws-scheduler";
import * as sns from "aws-cdk-lib/aws-sns";
import * as subscriptions from "aws-cdk-lib/aws-sns-subscriptions";
import type { Construct } from "constructs";
import { join } from "node:path";
import type { BenchConfig } from "./config.ts";
import { STACKS } from "./names.ts";

export interface LoadgenStackProps extends StackProps {
  config: BenchConfig;
  vpc: ec2.IVpc;
  resultsBucket: s3.IBucket;
  // Versão do repositório (git describe), gravada no gerador e nos metadados de cada teste.
  version: string;
}

const REPO_ROOT = join(import.meta.dirname, "..", "..");

const DAY_MIN = 24 * 60;

// "HH:MM" mais um deslocamento em minutos, dando a volta no dia.
export function shiftTime(hhmm: string, deltaMin: number): { hour: number; minute: number } {
  const match = /^(\d{2}):(\d{2})$/.exec(hhmm);
  if (!match) throw new Error(`horario invalido: ${hhmm} (use HH:MM)`);
  const total = (((Number(match[1]) * 60 + Number(match[2]) + deltaMin) % DAY_MIN) + DAY_MIN) % DAY_MIN;
  return { hour: Math.floor(total / 60), minute: total % 60 };
}

function dailyCron(hhmm: string, deltaMin = 0): string {
  const { hour, minute } = shiftTime(hhmm, deltaMin);
  return `cron(${minute} ${hour} * * ? *)`;
}

function minutesOf(hhmm: string): number {
  const { hour, minute } = shiftTime(hhmm, 0);
  return hour * 60 + minute;
}

// Converte um horario local (data AAAA-MM-DD + minutos desde a meia-noite) no fuso dado para ISO em UTC,
// que e como o EventBridge Scheduler recebe o EndDate.
export function localToUtcIso(date: string, minutes: number, timeZone: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(date);
  if (!match) throw new Error(`data invalida: ${date} (use AAAA-MM-DD)`);
  const asUtc = Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]), 0, minutes);
  const name = new Intl.DateTimeFormat("en-US", { timeZone, timeZoneName: "longOffset" })
    .formatToParts(new Date(asUtc))
    .find((p) => p.type === "timeZoneName")?.value;
  const off = /GMT(?:([+-])(\d{2}):(\d{2}))?/.exec(name ?? "");
  if (!off) throw new Error(`fuso desconhecido: ${timeZone}`);
  const offsetMin = off[1] ? (off[1] === "-" ? -1 : 1) * (Number(off[2]) * 60 + Number(off[3])) : 0;
  // O Scheduler exige o formato com milissegundos (yyyy-MM-ddTHH:mm:ss.SSSZ).
  return new Date(asUtc - offsetMin * 60_000).toISOString();
}

function nextDay(date: string): string {
  const d = new Date(`${date}T00:00:00Z`);
  if (Number.isNaN(d.getTime())) throw new Error(`data invalida: ${date} (use AAAA-MM-DD)`);
  return new Date(d.getTime() + 86_400_000).toISOString().slice(0, 10);
}

// Gerador de carga: instância sem SSH, acessada só pelo SSM, com IP elástico (os ALBs só aceitam esse
// endereço), papel IAM limitado aos recursos do experimento e agendamentos das janelas de teste.
export class LoadgenStack extends Stack {
  readonly instance: ec2.Instance;
  readonly publicIp: string;

  constructor(scope: Construct, id: string, props: LoadgenStackProps) {
    super(scope, id, props);
    const { config, vpc, resultsBucket, version } = props;
    const cfg = config.loadgen;

    // As janelas não podem se sobrepor: dois `bench run` ao mesmo tempo disputariam o gerador.
    const windows = [...cfg.windows].sort((a, b) => minutesOf(a.start) - minutesOf(b.start));
    for (let i = 1; i < windows.length; i++) {
      const prevEnd = minutesOf(windows[i - 1].start) + cfg.windowTimeoutH * 60;
      if (prevEnd > minutesOf(windows[i].start)) {
        throw new Error(`a janela ${windows[i - 1].name} (${cfg.windowTimeoutH} h) invade a janela ${windows[i].name}`);
      }
    }
    // O desligamento depois da ultima janela tambem nao pode passar da hora de ligar no dia seguinte.
    const firstOn = minutesOf(windows[0].start) - cfg.startLeadMin;
    const lastOff = minutesOf(windows[windows.length - 1].start) + cfg.windowTimeoutH * 60 + cfg.startLeadMin;
    if (lastOff >= firstOn + DAY_MIN) {
      throw new Error(`o desligamento depois da janela ${windows[windows.length - 1].name} invade o dia seguinte`);
    }
    // Agendamentos ligados precisam de um ultimo dia, para nao repetirem todo dia sem ninguem ver.
    if (cfg.schedulesEnabled && !cfg.scheduleUntil) {
      throw new Error("loadgen.schedule_until e obrigatorio com loadgen.schedules_enabled");
    }

    // Nenhuma porta de entrada: o SSM funciona só com saída.
    const securityGroup = new ec2.SecurityGroup(this, "Sg", {
      vpc,
      description: "Gerador de carga: sem entrada, tudo pelo SSM",
      allowAllOutbound: true,
    });

    const role = new iam.Role(this, "Role", {
      assumedBy: new iam.ServicePrincipal("ec2.amazonaws.com"),
      description: "Gerador de carga: ajusta a capacidade dos modelos, coleta e grava resultados",
    });
    this.grantExecutor(role);
    resultsBucket.grantReadWrite(role);

    // O bench e o experiment.yaml vão como assets: mudar qualquer um deles troca a instância.
    const benchCode = new s3assets.Asset(this, "BenchCode", {
      path: join(REPO_ROOT, "bench"),
      exclude: ["tests", "**/__pycache__", "*.egg-info", "build", ".pytest_cache"],
    });
    const benchConfig = new s3assets.Asset(this, "BenchConfig", { path: join(REPO_ROOT, "config", "experiment.yaml") });
    benchCode.grantRead(role);
    benchConfig.grantRead(role);

    // set -e: qualquer falha encerra o script, e o trap manda o sinal de falha ao CloudFormation.
    const userData = ec2.UserData.forLinux();
    userData.addCommands(
      "set -euo pipefail",
      "dnf install -y aws-cfn-bootstrap git gcc make openssl-devel zlib-devel python3.11 python3.11-pip unzip",
      // O wrk2 abre até bench.wrk2.max_connections conexões; o SSM roda o bench com os limites do agente.
      "mkdir -p /etc/systemd/system/amazon-ssm-agent.service.d",
      "printf '[Service]\\nLimitNOFILE=65536\\n' > /etc/systemd/system/amazon-ssm-agent.service.d/limits.conf",
      "systemctl daemon-reload",
      "systemctl restart amazon-ssm-agent",
      // wrk2 num commit fixo. A compilação no Amazon Linux 2023 (OpenSSL 3) é um item do piloto:
      // se falhar, o sinal de falha desfaz o deploy.
      `for i in 1 2 3 4 5; do git clone ${cfg.wrk2.repo} /opt/wrk2-src && break; rm -rf /opt/wrk2-src; sleep 10; done`,
      "cd /opt/wrk2-src",
      `git checkout --detach ${cfg.wrk2.commit}`,
      // Patch de fase. No original, as conexões de uma thread começam só 5 ms
      // defasadas e cada uma segue o próprio ritmo: a taxa média sai certa, mas as requisições chegam em
      // rajadas de C, e um servidor de um processo só (os contêineres) enfileira a rajada. A conexão i passa
      // a começar em i / R depois do início da thread, e as requisições ficam espalhadas por igual. Os grep
      // derrubam o deploy se o patch não se aplicar.
      String.raw`sed -i 's|^\(\s*\)c->caught_up  = true;|&\n\1c->thread_start = (uint64_t) (i * (1000000.0 / thread->throughput));|' src/wrk.c`,
      String.raw`sed -i 's|c->thread_start = time_us();|c->thread_start = c->thread->start + c->thread_start;|' src/wrk.c`,
      "grep -q 'c->thread->start + c->thread_start' src/wrk.c",
      "grep -q '1000000.0 / thread->throughput' src/wrk.c",
      // Timeout so de requisicao em voo. O original conta a cada 2 s toda conexao cujo ultimo envio passou do
      // limite, mesmo sem nada pendente; com o patch de fase, as conexoes que ainda nao comecaram (start = 0)
      // viravam "timeouts" falsos.
      String.raw`sed -i 's|if (maxAge > c->start) {|if (c->has_pending \&\& maxAge > c->start) {|' src/wrk.c`,
      "grep -q 'c->has_pending && maxAge > c->start' src/wrk.c",
      // Sem -j: o Makefile do wrk2 compila o LuaJIT embutido, e a ordem serial é a testada pelo projeto.
      "make",
      "install -m 0755 wrk /usr/local/bin/wrk2",
      // O executor grava o commit (com a marca do patch) nos metadados de cada teste.
      `echo ${cfg.wrk2.commit}+fase > /usr/local/share/wrk2.commit`,
      // Ferramenta bench num venv próprio, com as dependências fixadas em bench/requirements.txt.
      `aws s3 cp ${benchCode.s3ObjectUrl} /tmp/bench.zip`,
      "mkdir -p /opt/bench/src",
      "unzip -q -o /tmp/bench.zip -d /opt/bench/src",
      `aws s3 cp ${benchConfig.s3ObjectUrl} /opt/bench/experiment.yaml`,
      "python3.11 -m venv /opt/bench/venv",
      "/opt/bench/venv/bin/pip install --no-cache-dir -r /opt/bench/src/requirements.txt",
      "/opt/bench/venv/bin/pip install --no-cache-dir --no-deps /opt/bench/src",
      "ln -sf /opt/bench/venv/bin/bench /usr/local/bin/bench",
      `echo ${version} > /opt/bench/COMMIT`,
      // Confere a instalação e a leitura da configuração antes de mandar o sinal de pronto.
      "/usr/local/bin/bench plan --profile ensaio-lambda --window manual --date 2000-01-01 > /dev/null",
    );

    this.instance = new ec2.Instance(this, "Instance", {
      vpc,
      vpcSubnets: { subnetType: ec2.SubnetType.PUBLIC },
      instanceType: new ec2.InstanceType(cfg.instanceType),
      machineImage: ec2.MachineImage.latestAmazonLinux2023({ cpuType: ec2.AmazonLinuxCpuType.X86_64 }),
      securityGroup,
      role,
      requireImdsv2: true,
      ssmSessionPermissions: true,
      userData,
      // Mudar o user data (commit do wrk2, versão do bench) troca a instância: cada versão nasce limpa.
      userDataCausesReplacement: true,
      // O deploy só termina quando o wrk2 estiver compilado.
      resourceSignalTimeout: Duration.minutes(cfg.bootTimeoutMin),
      blockDevices: [
        {
          deviceName: "/dev/xvda",
          volume: ec2.BlockDeviceVolume.ebs(cfg.volumeGb, { volumeType: ec2.EbsDeviceVolumeType.GP3, encrypted: true }),
        },
      ],
    });
    userData.addSignalOnExitCommand(this.instance);

    // O IP elástico fica fixo mesmo quando a instância é trocada. A associação só acontece depois do
    // sinal de pronto, então a rede não muda no meio do boot (até lá vale o IP público automático).
    const eip = new ec2.CfnEIP(this, "Eip", { domain: "vpc" });
    new ec2.CfnEIPAssociation(this, "EipAssociation", {
      allocationId: eip.attrAllocationId,
      instanceId: this.instance.instanceId,
    });
    this.publicIp = eip.attrPublicIp;

    this.addSchedules(config, windows, resultsBucket);
    const alerts = this.addAlerts(config, role, resultsBucket);

    new CfnOutput(this, "InstanceId", { value: this.instance.instanceId });
    new CfnOutput(this, "PublicIp", { value: this.publicIp });
    new CfnOutput(this, "AlertTopicArn", { value: alerts.topicArn });
  }

  // Avisos por e-mail, para quem nao esta olhando quando a janela roda. O bench publica o resumo de cada
  // janela no fim (testes validos e invalidos); esta regra cobre o que o bench nao consegue avisar: o comando
  // do SSM que falha, estoura o limite da janela ou e cancelado. O e-mail e o mesmo dos alertas do orcamento,
  // e a inscricao so vale depois de confirmada pelo link que a AWS manda.
  private addAlerts(config: BenchConfig, role: iam.Role, resultsBucket: s3.IBucket): sns.Topic {
    const cfg = config.loadgen;
    const topic = new sns.Topic(this, "Alerts", { displayName: "bench" });
    topic.addSubscription(new subscriptions.EmailSubscription(config.alertEmail));
    topic.grantPublish(role);

    const field = (path: string) => events.EventField.fromPath(path);
    new events.Rule(this, "CommandAlert", {
      description: "Avisa por e-mail quando um comando do SSM no gerador falha, estoura o limite ou e cancelado",
      eventPattern: {
        source: ["aws.ssm"],
        detailType: ["EC2 Command Invocation Status-change Notification"],
        detail: { "instance-id": [this.instance.instanceId], status: ["Failed", "TimedOut", "Cancelled"] },
      },
      targets: [
        new targets.SnsTopic(topic, {
          // O EventBridge so aceita modelo em JSON, e o texto chega ao e-mail como string JSON: entre aspas e
          // sem quebra de linha. Por isso uma frase so; as explicacoes longas vem do bench, que tambem avisa
          // quando para com erro. No texto, <...> e variavel do EventBridge: so campos do evento entre sinais.
          message: events.RuleTargetInput.fromText(
            `Falha no gerador de carga: o comando ${field("$.detail.command-id")} parou com status ` +
              `${field("$.detail.status")} (Failed = erro no bench; TimedOut = passou do limite de ` +
              `${cfg.windowTimeoutH} horas; Cancelled = alguém cancelou). Os testes concluídos ficaram salvos. ` +
              "Veja a saída desse comando no bucket de resultados.",
          ),
        }),
      ],
    });
    return topic;
  }

  // O que o executor e a coleta fazem pela API. Ações de escrita ficam presas aos recursos das stacks
  // de modelo pelo prefixo do nome; leituras sem permissão por recurso na AWS ficam em "*".
  private grantExecutor(role: iam.Role) {
    const arn = (service: string, resource: string, resourceName: string, sep = ArnFormat.SLASH_RESOURCE_NAME) =>
      this.formatArn({ service, resource, resourceName, arnFormat: sep });

    // Lambda e Lambda com PC: reinício pela variável de ambiente e PC no alias.
    const functions = arn("lambda", "function", `${STACKS.lambda}-*`, ArnFormat.COLON_RESOURCE_NAME);
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: "LambdaCapacity",
        actions: [
          "lambda:GetFunction",
          "lambda:GetFunctionConfiguration",
          "lambda:UpdateFunctionConfiguration",
          "lambda:GetAlias",
          "lambda:GetProvisionedConcurrencyConfig",
          "lambda:PutProvisionedConcurrencyConfig",
          "lambda:DeleteProvisionedConcurrencyConfig",
        ],
        resources: [functions],
      }),
    );

    // Fargate e EC2: número de tarefas e de instâncias.
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: "ContainerCapacity",
        actions: ["ecs:UpdateService"],
        resources: [STACKS.fargate, STACKS.ec2, STACKS.ec2Intel].map((s) => arn("ecs", "service", `${s}-*`)),
      }),
    );
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: "Ec2Capacity",
        actions: ["autoscaling:SetDesiredCapacity", "autoscaling:UpdateAutoScalingGroup"],
        resources: [STACKS.ec2, STACKS.ec2Intel].map((s) =>
          arn("autoscaling", "autoScalingGroup", `*:autoScalingGroupName/${s}-*`, ArnFormat.COLON_RESOURCE_NAME),
        ),
      }),
    );

    // Saídas das stacks (nomes das funções, URLs, serviços).
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: "StackOutputs",
        actions: ["cloudformation:DescribeStacks"],
        resources: Object.values(STACKS).map((s) => arn("cloudformation", "stack", `${s}/*`)),
      }),
    );

    // Coleta: logs das stacks de modelo.
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: "CollectLogs",
        actions: ["logs:FilterLogEvents", "logs:GetLogEvents"],
        resources: [STACKS.lambda, STACKS.fargate, STACKS.ec2, STACKS.ec2Intel].map((s) =>
          arn("logs", "log-group", `${s}-*`, ArnFormat.COLON_RESOURCE_NAME),
        ),
      }),
    );

    // Leituras que a AWS não restringe por recurso: métricas, descrições e cotas.
    role.addToPolicy(
      new iam.PolicyStatement({
        sid: "ReadOnly",
        actions: [
          "cloudwatch:GetMetricData",
          "cloudwatch:ListMetrics",
          "logs:DescribeLogGroups",
          "lambda:GetAccountSettings",
          "ecs:DescribeServices",
          "ecs:DescribeTasks",
          "ecs:DescribeClusters",
          "ecs:DescribeContainerInstances",
          "ecs:ListTasks",
          "ecs:ListContainerInstances",
          "autoscaling:DescribeAutoScalingGroups",
          "elasticloadbalancing:DescribeTargetHealth",
          "elasticloadbalancing:DescribeTargetGroups",
          "elasticloadbalancing:DescribeLoadBalancers",
          "ec2:DescribeInstances",
          "ec2:DescribeImages",
        ],
        resources: ["*"],
      }),
    );
  }

  // Uma execução por janela (manhã, tarde e noite, no fuso de Recife), pelo SSM. A instância é ligada
  // antes de cada janela e desligada depois do limite da última, porque cobra por hora ligada.
  // Os agendamentos nascem desligados (loadgen.schedules_enabled) e só valem durante a bateria.
  private addSchedules(config: BenchConfig, windows: BenchConfig["loadgen"]["windows"], resultsBucket: s3.IBucket) {
    const cfg = config.loadgen;
    const instanceArn = this.formatArn({ service: "ec2", resource: "instance", resourceName: this.instance.instanceId });

    // O grupo carrega as tags; os agendamentos em si não aceitam tags.
    const group = new scheduler.CfnScheduleGroup(this, "Schedules", { name: config.project });

    const role = new iam.Role(this, "SchedulerRole", {
      assumedBy: new iam.ServicePrincipal("scheduler.amazonaws.com", {
        conditions: { StringEquals: { "aws:SourceAccount": this.account } },
      }),
      description: "Agendamentos do gerador: liga, desliga e dispara o bench pelo SSM",
    });
    role.addToPolicy(
      new iam.PolicyStatement({
        actions: ["ssm:SendCommand"],
        resources: [
          instanceArn,
          this.formatArn({ service: "ssm", account: "", resource: "document", resourceName: "AWS-RunShellScript" }),
        ],
      }),
    );
    role.addToPolicy(
      new iam.PolicyStatement({ actions: ["ec2:StartInstances", "ec2:StopInstances"], resources: [instanceArn] }),
    );

    const state = cfg.schedulesEnabled ? "ENABLED" : "DISABLED";
    // Fim dos agendamentos: um minuto antes de ligar no dia seguinte ao ultimo dia. Assim o desligamento
    // da ultima janela (que pode passar da meia-noite) ainda roda, e o dia seguinte nao comeca.
    const endDate = cfg.scheduleUntil
      ? localToUtcIso(nextDay(cfg.scheduleUntil), minutesOf(windows[0].start) - cfg.startLeadMin - 1, cfg.timezone)
      : undefined;
    const retryPolicy = { maximumRetryAttempts: 3, maximumEventAgeInSeconds: 900 };
    const schedule = (id: string, description: string, expression: string, target: string, input: object) =>
      new scheduler.CfnSchedule(this, id, {
        name: id,
        groupName: group.ref,
        description,
        state,
        flexibleTimeWindow: { mode: "OFF" },
        scheduleExpression: expression,
        scheduleExpressionTimezone: cfg.timezone,
        endDate,
        target: { arn: target, roleArn: role.roleArn, input: this.toJsonString(input), retryPolicy },
      });

    for (const w of windows) {
      schedule(`start-${w.name}`, `Liga o gerador antes da janela ${w.name}`, dailyCron(w.start, -cfg.startLeadMin),
        "arn:aws:scheduler:::aws-sdk:ec2:startInstances", { InstanceIds: [this.instance.instanceId] });

      schedule(`run-${w.name}`, `Roda a janela ${w.name}`, dailyCron(w.start), "arn:aws:scheduler:::aws-sdk:ssm:sendCommand", {
        DocumentName: "AWS-RunShellScript",
        InstanceIds: [this.instance.instanceId],
        Comment: `bench run --profile ${cfg.scheduleProfile} --window ${w.name}`,
        // Tempo para o comando começar; o limite da janela é o executionTimeout.
        TimeoutSeconds: 600,
        Parameters: {
          commands: [`/usr/local/bin/bench run --profile ${cfg.scheduleProfile} --window ${w.name}`],
          executionTimeout: [String(cfg.windowTimeoutH * 3600)],
        },
        OutputS3BucketName: resultsBucket.bucketName,
        OutputS3KeyPrefix: `ssm/${w.name}`,
      });
    }

    const last = windows[windows.length - 1];
    schedule("stop", "Desliga o gerador depois do limite da ultima janela", dailyCron(last.start, cfg.windowTimeoutH * 60 + cfg.startLeadMin),
      "arn:aws:scheduler:::aws-sdk:ec2:stopInstances", { InstanceIds: [this.instance.instanceId] });
  }
}
