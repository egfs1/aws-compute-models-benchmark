// Sonda do cenario de baixa taxa: cada invocacao faz uma requisicao GET ao alvo, sempre em conexao nova
// (agent: false), e escreve um JSON por linha no proprio log. O EventBridge Scheduler chama a sonda a cada
// 1, 5, 10 ou 20 minutos, um agendamento por alvo. A sonda mede o tempo do cliente (DNS, TCP, TLS e
// resposta) e guarda os cabecalhos do app (x-cold-start, x-env-id, x-init-type) e o apigw-requestid, que
// liga a requisicao ao access log do API Gateway e ao platform.report da funcao alvo.
import https from "node:https";
import { performance } from "node:perf_hooks";

const HEADERS = ["x-cold-start", "x-env-id", "x-init-type", "x-handler-ms", "x-model", "apigw-requestid"];
const TIMEOUT_MS = 35_000;

function request(url) {
  const marks = {};
  const t0 = performance.now();
  return new Promise((resolve) => {
    const req = https.get(
      url,
      { agent: false, timeout: TIMEOUT_MS, headers: { "user-agent": "bench-lowrate", connection: "close" } },
      (res) => {
        marks.firstByte = performance.now();
        let body = "";
        res.setEncoding("utf8");
        res.on("data", (chunk) => (body += chunk));
        res.on("end", () => resolve({ t0, marks, end: performance.now(), status: res.statusCode, headers: res.headers, body }));
      },
    );
    req.on("socket", (socket) => {
      socket.on("lookup", () => (marks.dns = performance.now()));
      socket.on("connect", () => (marks.tcp = performance.now()));
      socket.on("secureConnect", () => (marks.tls = performance.now()));
    });
    req.on("timeout", () => req.destroy(new Error("timeout")));
    req.on("error", (e) => resolve({ t0, marks, end: performance.now(), error: String(e.message ?? e) }));
  });
}

const ms = (a, b) => (a === undefined || b === undefined ? null : Math.round((b - a) * 1000) / 1000);

export async function handler(event) {
  const sent = new Date().toISOString();
  const r = await request(event.url);
  const rec = {
    kind: "lowrate-probe",
    target: event.target,
    interval_min: event.interval_min,
    url: event.url,
    sent,
    status: r.status ?? null,
    error: r.error ?? null,
    dns_ms: ms(r.t0, r.marks.dns),
    connect_ms: ms(r.t0, r.marks.tcp),
    tls_ms: ms(r.t0, r.marks.tls),
    ttfb_ms: ms(r.t0, r.marks.firstByte),
    // Do fim do aperto de mao TLS ao primeiro byte: o que o servidor levou, sem a conexao nova.
    server_ms: ms(r.marks.tls, r.marks.firstByte),
    total_ms: ms(r.t0, r.end),
    headers: Object.fromEntries(HEADERS.map((h) => [h, r.headers?.[h] ?? null])),
  };
  console.log(JSON.stringify(rec));
  return rec;
}
