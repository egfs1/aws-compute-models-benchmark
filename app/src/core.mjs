// Logica compartilhada pelos quatro modelos. Os adaptadores (lambda.mjs e server.mjs)
// so traduzem a requisicao de cada plataforma para handle() e a resposta de volta.
import { randomUUID } from "node:crypto";
import { readFileSync } from "node:fs";
import { performance } from "node:perf_hooks";

// Teto de n na URL publica: sqrt(1e15) ~ 31,6 milhoes de iteracoes, algumas dezenas de ms numa vCPU.
const DEFAULT_MAX_N = 1_000_000_000_000_000;

// faas-fact do FaaSdom (Maissen et al., DEBS 2020): testa os divisores de 1 ate floor(sqrt(n)) e devolve todos,
// em ordem, como o codigo Node.js original (aws/src/node/node_factors/index.js). So aritmetica, quase sem alocar
// memoria: o tempo medido e CPU, nao coleta de lixo, e o mesmo n da o mesmo trabalho em todo modelo. O tempo
// cresce com sqrt(n).
//
// Unico desvio do original: o resto vem da divisao (n - floor(n / i) * i), e nao do operador %. Com n acima de
// 2^31 o V8 faz o % de ponto flutuante com a instrucao x87 fprem, que domina o tempo e custa o dobro nos AMD EPYC
// do que nos Intel Xeon, ao contrario do resto do codigo.
// A divisao da o mesmo resultado para todo inteiro seguro: se i divide n, n / i e exato; se nao divide,
// n - floor(n / i) * i nunca da zero.
export function factors(num) {
  const found = [];
  for (let i = 1; i <= Math.floor(Math.sqrt(num)); i += 1) {
    const q = Math.floor(num / i);
    if (num - q * i === 0) {
      found.push(i);
      if (q !== i) found.push(q);
    }
  }
  found.sort((a, b) => a - b);
  return found;
}

// Modelo do processador do ambiente (Lambda e conteineres), para separar os resultados por hardware.
export function cpuModel() {
  try {
    const line = readFileSync("/proc/cpuinfo", "utf8").split(/\r?\n/).find((l) => l.startsWith("model name"));
    return line ? line.split(":")[1].trim() : undefined;
  } catch {
    return undefined;
  }
}

const json = (status, payload, headers = {}) => ({
  status,
  headers: { "content-type": "application/json", ...headers },
  body: JSON.stringify(payload),
});

// Cada ambiente (um ambiente de execucao da Lambda ou um processo de container) cria o seu app ao carregar.
export function createApp({ model, initType, maxN = DEFAULT_MAX_N }) {
  const envId = randomUUID();
  let served = false;

  const measured = (compute) => {
    const coldStart = !served;
    served = true;
    const start = performance.now();
    const payload = compute();
    const handlerMs = (performance.now() - start).toFixed(3);
    return json(200, payload, {
      "x-env-id": envId,
      "x-cold-start": String(coldStart),
      "x-init-type": initType,
      "x-handler-ms": handlerMs,
      "x-model": model,
    });
  };

  function handle({ method, path, query }) {
    if (method !== "GET") return json(405, { error: "method not allowed" }, { allow: "GET" });

    // /health responde sem trabalho e nao conta como primeira requisicao do ambiente.
    if (path === "/health") return json(200, { ok: true });

    // Latencia da plataforma (como o faas-netlatency do FaaSdom). O caminho e /noop porque a HTTP API
    // do API Gateway reserva /ping e /sping para o health check dela: ali o pedido nunca chega na funcao.
    if (path === "/noop") return measured(() => ({ ok: true }));

    if (path === "/cpu") {
      const raw = query.get("n");
      const n = Number(raw);
      if (raw === null || !Number.isSafeInteger(n) || n < 1 || n > maxN) {
        return json(400, { error: `n must be an integer between 1 and ${maxN}` });
      }
      // A contagem vai no corpo para o V8 nao eliminar o laco.
      return measured(() => ({ n, factors: factors(n).length }));
    }

    return json(404, { error: "not found" });
  }

  return { envId, handle };
}

// Uma unica linha ao iniciar, no lugar de log por requisicao.
export function startupLine(app, initType, extra = {}) {
  return JSON.stringify({
    event: "app-start",
    envId: app.envId,
    node: process.version,
    cpu: cpuModel(),
    initType,
    ...extra,
  });
}
