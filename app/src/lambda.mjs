// Adaptador da Lambda: le o evento 2.0 do HTTP API.
import { createApp, startupLine } from "./core.mjs";

const initType = process.env.AWS_LAMBDA_INITIALIZATION_TYPE ?? "on-demand";
const app = createApp({
  model: process.env.MODEL ?? "lambda",
  initType,
  maxN: process.env.MAX_N ? Number(process.env.MAX_N) : undefined,
});

console.log(startupLine(app, initType));

export async function handler(event) {
  const res = app.handle({
    method: event.requestContext.http.method,
    path: event.rawPath,
    query: new URLSearchParams(event.rawQueryString ?? ""),
  });
  return { statusCode: res.status, headers: res.headers, body: res.body };
}
