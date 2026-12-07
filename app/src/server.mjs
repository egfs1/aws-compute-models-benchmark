// Adaptador dos containers (Fargate e EC2): um processo node:http, sem PM2 e sem cluster.
import http from "node:http";
import { createApp, startupLine } from "./core.mjs";

export function createServer(app) {
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, "http://localhost");
    const out = app.handle({ method: req.method, path: url.pathname, query: url.searchParams });
    res.writeHead(out.status, out.headers);
    res.end(out.body);
  });
  // Maior que os 60 s de ociosidade do ALB, para ele nunca reutilizar uma conexao que o processo fechou.
  server.keepAliveTimeout = 65_000;
  server.headersTimeout = 66_000;
  return server;
}

async function ecsTaskId() {
  const base = process.env.ECS_CONTAINER_METADATA_URI_V4;
  if (!base) return undefined;
  try {
    const task = await (await fetch(`${base}/task`)).json();
    return task.TaskARN?.split("/").pop();
  } catch {
    return undefined;
  }
}

// So sobe o servidor quando executado diretamente (os testes importam createServer).
if (import.meta.main) {
  const app = createApp({
    model: process.env.MODEL ?? "container",
    initType: "container",
    maxN: process.env.MAX_N ? Number(process.env.MAX_N) : undefined,
  });
  const server = createServer(app);
  const port = Number(process.env.PORT ?? 8080);

  server.listen(port, async () => {
    console.log(startupLine(app, "container", { port, taskId: await ecsTaskId() }));
  });

  // O ECS manda SIGTERM quando o numero de tarefas diminui: para de aceitar conexoes
  // e termina as requisicoes em andamento antes de sair.
  process.on("SIGTERM", () => {
    server.close(() => process.exit(0));
    server.closeIdleConnections();
  });
}
