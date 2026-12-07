import { readFileSync, existsSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { parse } from "yaml";

const configDir = join(dirname(fileURLToPath(import.meta.url)), "..", "..", "config");

export interface BenchConfig {
  project: string;
  region: string;
  budget: { usd: number; alertPercents: number[]; forecastAlertPercent: number };
  lambda: {
    memoriesMb: number[];
    timeoutS: number;
    apiRateLimit: number;
    apiBurstLimit: number;
    logRetentionDays: number;
  };
  lambdaPc: { memoriesMb: number[]; aliasName: string; provisionedConcurrency: number };
  containers: {
    port: number;
    cpuUnits: number;
    fargateMemoryMib: number;
    ec2InstanceType: string;
    ec2MemoryReservationMib: number;
    // Segundo EC2, Intel com hyperthreading: varias tarefas de 1 vCPU (uma thread) por instancia.
    ec2Intel: { enabled: boolean; instanceType: string; tasksPerInstance: number; memoryReservationMib: number };
    maxTasks: number;
    healthCheck: { path: string; intervalS: number; timeoutS: number; healthyThreshold: number; unhealthyThreshold: number };
    deregistrationDelayS: number;
    logRetentionDays: number;
  };
  loadgen: {
    instanceType: string;
    volumeGb: number;
    bootTimeoutMin: number;
    wrk2: { repo: string; commit: string };
    timezone: string;
    windows: { name: string; start: string }[];
    windowTimeoutH: number;
    startLeadMin: number;
    schedulesEnabled: boolean;
    scheduleProfile: string;
    // Ultimo dia (AAAA-MM-DD, no fuso do gerador) em que os agendamentos rodam; obrigatorio quando ligados.
    scheduleUntil?: string;
  };
  // Cenario de baixa taxa (cold start em funcao do tempo parado). start no fuso do gerador (AAAA-MM-DDTHH:MM).
  lowrate: {
    enabled: boolean;
    memoryMb: number;
    intervalsMin: number[];
    pcIntervalMin: number;
    pcConcurrency: number;
    start: string;
    hours: number;
    path: string;
  };
  // Diagnostico das pausas do Fargate: um servico por variante de tamanho de tarefa.
  fargateDiag: { enabled: boolean; variants: { name: string; cpuUnits: number; memoryMib: number; monitor: boolean }[] };
  costExport: { name: string; prefix: string };
  alertEmail: string;
}

function readYaml(name: string): Record<string, any> | undefined {
  const path = join(configDir, name);
  return existsSync(path) ? parse(readFileSync(path, "utf8")) : undefined;
}

// experiment.yaml vem do Git; o e-mail dos alertas vem de BENCH_ALERT_EMAIL ou de config/local.yaml.
export function loadConfig(): BenchConfig {
  const exp = readYaml("experiment.yaml");
  if (!exp) throw new Error(`config/experiment.yaml nao encontrado em ${configDir}`);

  const alertEmail = process.env.BENCH_ALERT_EMAIL ?? readYaml("local.yaml")?.alert_email;
  if (!alertEmail) {
    throw new Error("Defina BENCH_ALERT_EMAIL ou alert_email em config/local.yaml (veja config/local.example.yaml)");
  }

  return {
    project: exp.project,
    region: exp.region,
    budget: {
      usd: exp.budget.usd,
      alertPercents: exp.budget.alert_percents,
      forecastAlertPercent: exp.budget.forecast_alert_percent,
    },
    lambda: {
      memoriesMb: exp.lambda.memories_mb,
      timeoutS: exp.lambda.timeout_s,
      apiRateLimit: exp.lambda.api_rate_limit,
      apiBurstLimit: exp.lambda.api_burst_limit,
      logRetentionDays: exp.lambda.log_retention_days,
    },
    lambdaPc: {
      memoriesMb: exp.lambda_pc.memories_mb ?? [],
      aliasName: exp.lambda_pc.alias_name,
      provisionedConcurrency: exp.lambda_pc.provisioned_concurrency,
    },
    containers: {
      port: exp.containers.port,
      cpuUnits: exp.containers.cpu_units,
      fargateMemoryMib: exp.containers.fargate_memory_mib,
      ec2InstanceType: exp.containers.ec2_instance_type,
      ec2MemoryReservationMib: exp.containers.ec2_memory_reservation_mib,
      ec2Intel: {
        enabled: exp.containers.ec2_intel.enabled === true,
        instanceType: exp.containers.ec2_intel.instance_type,
        tasksPerInstance: exp.containers.ec2_intel.tasks_per_instance,
        memoryReservationMib: exp.containers.ec2_intel.memory_reservation_mib,
      },
      maxTasks: exp.containers.max_tasks,
      healthCheck: {
        path: exp.containers.health_check.path,
        intervalS: exp.containers.health_check.interval_s,
        timeoutS: exp.containers.health_check.timeout_s,
        healthyThreshold: exp.containers.health_check.healthy_threshold,
        unhealthyThreshold: exp.containers.health_check.unhealthy_threshold,
      },
      deregistrationDelayS: exp.containers.deregistration_delay_s,
      logRetentionDays: exp.containers.log_retention_days,
    },
    loadgen: {
      instanceType: exp.loadgen.instance_type,
      volumeGb: exp.loadgen.volume_gb,
      bootTimeoutMin: exp.loadgen.boot_timeout_min,
      wrk2: { repo: exp.loadgen.wrk2.repo, commit: exp.loadgen.wrk2.commit },
      timezone: exp.loadgen.timezone,
      windows: exp.loadgen.windows,
      windowTimeoutH: exp.loadgen.window_timeout_h,
      startLeadMin: exp.loadgen.start_lead_min,
      schedulesEnabled: exp.loadgen.schedules_enabled === true,
      scheduleProfile: exp.loadgen.schedule_profile,
      scheduleUntil: dateText(exp.loadgen.schedule_until),
    },
    lowrate: {
      enabled: exp.lowrate?.enabled === true,
      memoryMb: exp.lowrate?.memory_mb,
      intervalsMin: exp.lowrate?.intervals_min ?? [],
      pcIntervalMin: exp.lowrate?.pc_interval_min,
      pcConcurrency: exp.lowrate?.pc_concurrency,
      start: String(exp.lowrate?.start ?? ""),
      hours: exp.lowrate?.hours,
      path: exp.lowrate?.path ?? "/noop",
    },
    fargateDiag: {
      enabled: exp.fargate_diag?.enabled === true,
      variants: Object.entries<any>(exp.fargate_diag?.variants ?? {}).map(([name, v]) => ({
        name, cpuUnits: v.cpu_units, memoryMib: v.memory_mib, monitor: v.monitor === true,
      })),
    },
    costExport: { name: exp.cost_export.name, prefix: exp.cost_export.prefix },
    alertEmail,
  };
}

// O YAML le uma data sem aspas como Date; aceita os dois jeitos e devolve AAAA-MM-DD.
function dateText(value: unknown): string | undefined {
  if (value === undefined || value === null || value === "") return undefined;
  if (value instanceof Date) return value.toISOString().slice(0, 10);
  return String(value);
}
