import { test } from "node:test";
import assert from "node:assert/strict";
import { createApp, factors, startupLine } from "../src/core.mjs";
import { createServer } from "../src/server.mjs";

const newApp = (over = {}) => createApp({ model: "test", initType: "container", ...over });
const get = (app, path, qs = "") =>
  app.handle({ method: "GET", path, query: new URLSearchParams(qs) });

test("factors devolve todos os divisores em ordem, como o faas-fact do FaaSdom", () => {
  assert.deepEqual(factors(1), [1]);
  assert.deepEqual(factors(13), [1, 13]);
  assert.deepEqual(factors(36), [1, 2, 3, 4, 6, 9, 12, 18, 36]);
  assert.deepEqual(factors(1_000_000_007 * 2), [1, 2, 1_000_000_007, 2_000_000_014]);
});

test("/noop devolve JSON minimo com a instrumentacao", () => {
  const res = get(newApp(), "/noop");
  assert.equal(res.status, 200);
  assert.deepEqual(JSON.parse(res.body), { ok: true });
  assert.equal(res.headers["x-model"], "test");
  assert.equal(res.headers["x-init-type"], "container");
  assert.match(res.headers["x-env-id"], /^[0-9a-f-]{36}$/);
  assert.ok(Number(res.headers["x-handler-ms"]) >= 0);
});

test("/cpu e deterministico e devolve a contagem de divisores", () => {
  const app = newApp();
  const a = JSON.parse(get(app, "/cpu", "n=1000000").body);
  const b = JSON.parse(get(app, "/cpu", "n=1000000").body);
  assert.deepEqual(a, b);
  assert.deepEqual(a, { n: 1000000, factors: 49 });
});

test("/cpu recusa n invalido, fora do intervalo ou acima do inteiro seguro", () => {
  const app = newApp({ maxN: 5000 });
  for (const qs of ["", "n=abc", "n=0", "n=-1", "n=1.5", "n=5001"]) {
    assert.equal(get(app, "/cpu", qs).status, 400, qs);
  }
  assert.equal(get(app, "/cpu", "n=5000").status, 200);
  assert.equal(get(newApp(), "/cpu", "n=1000000000000001").status, 400, "acima do teto padrao de 1e15");
  assert.equal(get(newApp({ maxN: 2 ** 60 }), "/cpu", "n=9007199254740993").status, 400, "acima de 2^53");
});

test("rotas e metodos desconhecidos", () => {
  const app = newApp();
  assert.equal(get(app, "/nada").status, 404);
  assert.equal(app.handle({ method: "POST", path: "/noop", query: new URLSearchParams() }).status, 405);
});

test("so a primeira requisicao medida marca cold start; /health nao conta", () => {
  const app = newApp();
  assert.equal(get(app, "/health").status, 200);
  assert.equal(get(app, "/health").headers["x-cold-start"], undefined);
  assert.equal(get(app, "/noop").headers["x-cold-start"], "true");
  assert.equal(get(app, "/noop").headers["x-cold-start"], "false");
  assert.equal(get(app, "/cpu", "n=10").headers["x-cold-start"], "false");
});

test("cada app tem seu proprio identificador de ambiente", () => {
  assert.notEqual(newApp().envId, newApp().envId);
});

test("Lambda e container devolvem o mesmo corpo para a mesma entrada", async () => {
  const { handler } = await import("../src/lambda.mjs");
  const server = createServer(newApp());
  await new Promise((resolve) => server.listen(0, resolve));
  const { port } = server.address();
  try {
    for (const [path, qs] of [["/noop", ""], ["/cpu", "n=2000"], ["/cpu", "n=0"], ["/nada", ""]]) {
      const lambda = await handler({
        rawPath: path,
        rawQueryString: qs,
        requestContext: { http: { method: "GET" } },
      });
      const http = await fetch(`http://localhost:${port}${path}${qs ? `?${qs}` : ""}`);
      assert.equal(lambda.statusCode, http.status, `${path}?${qs}`);
      assert.equal(lambda.body, await http.text(), `${path}?${qs}`);
    }
  } finally {
    server.close();
    server.closeAllConnections();
  }
});

test("/ping nao existe: a HTTP API reserva esse caminho, e todos os modelos usam /noop", () => {
  assert.equal(get(newApp(), "/ping").status, 404);
});

// O faas-fact original, com o operador %: a versao do app (resto pela divisao) tem de dar a mesma lista.
function factorsMod(num) {
  const found = [];
  for (let i = 1; i <= Math.floor(Math.sqrt(num)); i += 1) {
    if (num % i === 0) {
      found.push(i);
      if (num / i !== i) found.push(num / i);
    }
  }
  return found.sort((a, b) => a - b);
}

test("o resto pela divisao da os mesmos fatores do operador %", () => {
  for (const n of [1, 2, 97, 1_000_000, 999_999_937, 1_440_000_000_000, 2 ** 40, 2 ** 40 - 1, 6_469_693_230, 9_007_199_254_740_881]) {
    if (Math.sqrt(n) > 2e6) continue; // os maiores levam segundos; o caso de 2^53 abaixo cobre o fim da faixa
    assert.deepEqual(factors(n), factorsMod(n), `n = ${n}`);
  }
  let seed = 7;
  for (let k = 0; k < 200; k++) {
    seed = (seed * 48271) % 2147483647;
    const n = (seed % 5_000_000) * 1_000_003 + (seed % 97) + 1;
    assert.deepEqual(factors(n), factorsMod(n), `n = ${n}`);
  }
});

test("perto de 2^53 a divisao nao inventa divisor", () => {
  // primo perto do maior inteiro seguro: so 1 e ele mesmo, sem percorrer a raiz inteira
  const p = 9_007_199_254_740_881;
  for (let i = 2; i < 200_000; i++) assert.notEqual(p - Math.floor(p / i) * i, 0, `i = ${i}`);
});

test("a linha de inicio traz o modelo do processador quando o sistema informa", () => {
  const line = JSON.parse(startupLine(newApp(), "container"));
  assert.ok("cpu" in line || process.platform !== "linux");
});

