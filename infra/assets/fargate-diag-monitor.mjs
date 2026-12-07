// Monitor do diagnostico das pausas do Fargate. Carregado com `node --import` antes do servidor da bateria, sem
// mudar a imagem. Uma thread separada acorda a cada 100 ms e imprime, por segundo, quanto ela e a thread principal
// atrasaram e os contadores do kernel que separam as causas possiveis:
// - throttled: o limite de CPU do cgroup segurou a tarefa;
// - steal: o host tirou a vCPU da maquina virtual;
// - CPU total menos self: CPU gasta na maquina virtual fora deste processo (agente da plataforma, rede, kernel);
// - idle com run_delay alto: havia CPU livre na maquina, mas o processo nao podia rodar (cota de um cgroup acima).
import { Worker } from "node:worker_threads";

const beat = new BigInt64Array(new SharedArrayBuffer(8));
const tick = () => Atomics.store(beat, 0, process.hrtime.bigint());
tick();
setInterval(tick, 20).unref();

const code = String.raw`
const fs = require("node:fs");
const { workerData } = require("node:worker_threads");
const beat = new BigInt64Array(workerData.beat);
const STEP_MS = 100;
const read = (p) => { try { return fs.readFileSync(p, "utf8"); } catch { return null; } };
const first = (...ps) => ps.find((p) => read(p) !== null) ?? null;
const CG = first("/sys/fs/cgroup/cpu.stat", "/sys/fs/cgroup/cpu/cpu.stat", "/sys/fs/cgroup/cpu,cpuacct/cpu.stat");
const MAIN = "/proc/self/task/" + process.pid + "/schedstat";
// Escrita direta: o console.log de um worker passa pela thread principal, que e a que trava.
const out = (o) => { try { fs.writeSync(1, JSON.stringify(o) + "\n"); } catch {} };
const kv = (t) => Object.fromEntries((t ?? "").trim().split("\n").map((l) => l.split(" "))
  .filter((x) => x.length === 2).map(([k, v]) => [k, Number(v)]));
const psi = (what) => Number((/some .*total=(\d+)/.exec(read("/proc/pressure/" + what) ?? "") ?? [])[1] ?? 0);

function snap() {
  const stat = (read("/proc/stat") ?? "cpu 0 0 0 0 0 0 0 0").split("\n");
  // user nice system idle iowait irq softirq steal, em jiffies de 10 ms, somados nas vCPUs da maquina.
  const j = stat[0].trim().split(/\s+/).slice(1, 9).map(Number);
  const self = (read("/proc/self/stat") ?? "").split(") ").pop().split(" ");
  const main = (read(MAIN) ?? "0 0 0").trim().split(" ").map(Number);
  const mine = (read("/proc/thread-self/schedstat") ?? "0 0 0").trim().split(" ").map(Number);
  const cg = kv(CG && read(CG));
  return {
    user: j[0] + j[1], sys: j[2], idle: j[3], iowait: j[4], irq: j[5] + j[6], steal: j[7],
    self: (Number(self[11]) || 0) + (Number(self[12]) || 0),
    main_run_us: main[0] / 1e3, main_delay_us: main[1] / 1e3, mon_delay_us: mine[1] / 1e3,
    throttled_n: cg.nr_throttled ?? 0, throttled_us: cg.throttled_usec ?? (cg.throttled_time ?? 0) / 1e3,
    psi_cpu_us: psi("cpu"), psi_mem_us: psi("memory"), psi_io_us: psi("io"),
    ctxt: Number((stat.find((l) => l.startsWith("ctxt ")) ?? "ctxt 0").split(" ")[1]),
  };
}

const diff = (a, b) => Object.fromEntries(Object.keys(a).map((k) => [k, Math.round(b[k] - a[k])]));

const info = read("/proc/cpuinfo") ?? "";
const base = {
  diag: "start", t: Date.now(), pid: process.pid, variant: process.env.DIAG_VARIANT,
  vcpus_seen: (info.match(/^processor/gm) ?? []).length, cpu_model: (/model name\s*:\s*(.+)/.exec(info) ?? [])[1],
  cgroup_file: CG, cgroup_stat: CG && read(CG).trim().split("\n"),
  cpu_max: (read("/sys/fs/cgroup/cpu.max") ?? read("/sys/fs/cgroup/cpu/cpu.cfs_quota_us"))?.trim() ?? null,
  cgroup: read("/proc/self/cgroup")?.trim().split("\n").slice(0, 3), psi: read("/proc/pressure/cpu") !== null,
  schedstat: read(MAIN) !== null, kernel: read("/proc/version")?.slice(0, 80),
};
const meta = process.env.ECS_CONTAINER_METADATA_URI_V4;
(meta ? fetch(meta + "/task").then((r) => r.json()) : Promise.resolve({})).catch(() => ({})).then((t) => {
  const nets = Object.values(require("node:os").networkInterfaces()).flat().filter((n) => n.family === "IPv4" && !n.internal);
  out({ ...base, task: t.TaskARN?.split("/").pop(), az: t.AvailabilityZone, limits: t.Limits, ips: nets.map((n) => n.address) });
});

let last = process.hrtime.bigint(), prev = snap(), secStart = prev, sec = Math.floor(Date.now() / 1000), worst = 0, lag = 0;
setInterval(() => {
  const now = process.hrtime.bigint(), wall = Date.now();
  const drift = Number(now - last) / 1e6 - STEP_MS;
  const behind = Math.max(0, Number(now - Atomics.load(beat, 0)) / 1e6);
  last = now;
  const s = snap();
  worst = Math.max(worst, drift);
  lag = Math.max(lag, behind);
  if (drift > 100 || behind > 250) out({ diag: "ev", t: wall, drift: Math.round(drift), main_lag: Math.round(behind), ...diff(prev, s) });
  prev = s;
  const cur = Math.floor(wall / 1000);
  if (cur !== sec) {
    out({ diag: "s", t: wall, drift: Math.round(worst), main_lag: Math.round(lag), ...diff(secStart, s) });
    sec = cur; secStart = s; worst = 0; lag = 0;
  }
}, STEP_MS);
`;

new Worker(code, { eval: true, workerData: { beat: beat.buffer } }).unref();
