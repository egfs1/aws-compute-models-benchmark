import type { BenchConfig } from "../lib/config.ts";

export const config: BenchConfig = {
  project: "aws-compute-models-benchmark",
  region: "us-east-1",
  budget: { usd: 100, alertPercents: [50, 80, 100], forecastAlertPercent: 100 },
  lambda: { memoriesMb: [128, 1769], timeoutS: 30, apiRateLimit: 1000, apiBurstLimit: 2000, logRetentionDays: 30 },
  lambdaPc: { memoriesMb: [1769], aliasName: "live", provisionedConcurrency: 22 },
  containers: {
    port: 8080,
    cpuUnits: 1024,
    fargateMemoryMib: 2048,
    ec2InstanceType: "c7a.medium",
    ec2MemoryReservationMib: 1024,
    ec2Intel: { enabled: false, instanceType: "c5.large", tasksPerInstance: 2, memoryReservationMib: 1024 },
    maxTasks: 20,
    healthCheck: { path: "/health", intervalS: 5, timeoutS: 4, healthyThreshold: 2, unhealthyThreshold: 2 },
    deregistrationDelayS: 10,
    logRetentionDays: 30,
  },
  loadgen: {
    instanceType: "c7a.large",
    volumeGb: 16,
    bootTimeoutMin: 20,
    wrk2: { repo: "https://github.com/giltene/wrk2.git", commit: "44a94c17d8e6a0bac8559b53da76848e430cb7a7" },
    timezone: "America/Recife",
    windows: [
      { name: "manha", start: "06:00" },
      { name: "tarde", start: "12:00" },
      { name: "noite", start: "18:00" },
    ],
    windowTimeoutH: 6,
    startLeadMin: 15,
    schedulesEnabled: false,
    scheduleProfile: "bateria",
  },
  lowrate: {
    enabled: false, memoryMb: 1769, intervalsMin: [1, 5, 10, 20], pcIntervalMin: 20, pcConcurrency: 1,
    start: "2026-11-18T06:00", hours: 48, path: "/noop",
  },
  fargateDiag: {
    enabled: false,
    variants: [
      { name: "v1", cpuUnits: 1024, memoryMib: 2048, monitor: false },
      { name: "v1m", cpuUnits: 1024, memoryMib: 2048, monitor: true },
      { name: "v2m", cpuUnits: 2048, memoryMib: 4096, monitor: true },
    ],
  },
  costExport: { name: "bench-cur2", prefix: "cur2" },
  alertEmail: "teste@example.com",
};

export const env = { account: "111111111111", region: "us-east-1" };
