import { CfnOutput, Duration, RemovalPolicy } from "aws-cdk-lib";
import * as apigwv2 from "aws-cdk-lib/aws-apigatewayv2";
import { HttpLambdaIntegration } from "aws-cdk-lib/aws-apigatewayv2-integrations";
import * as lambda from "aws-cdk-lib/aws-lambda";
import * as logs from "aws-cdk-lib/aws-logs";
import type { Construct } from "constructs";
import { join } from "node:path";
import type { BenchConfig } from "./config.ts";

const RETENTION: Record<number, logs.RetentionDays> = {
  7: logs.RetentionDays.ONE_WEEK,
  14: logs.RetentionDays.TWO_WEEKS,
  30: logs.RetentionDays.ONE_MONTH,
  60: logs.RetentionDays.TWO_MONTHS,
  90: logs.RetentionDays.THREE_MONTHS,
};

// Retencao dos grupos de log das Lambdas e dos access logs, validada contra os valores do CloudWatch.
function retentionOf(config: BenchConfig): logs.RetentionDays {
  const retention = RETENTION[config.lambda.logRetentionDays];
  if (!retention) throw new Error(`lambda.log_retention_days deve ser um de ${Object.keys(RETENTION).join(", ")}`);
  return retention;
}

// Campos do access log do HTTP API, um JSON por requisicao. A coleta separa a latencia do API Gateway
// (responseLatency) da latencia da integracao (integrationLatency) e liga cada linha ao platform.report
// da Lambda pelo integrationRequestId, que e o requestId da invocacao.
export const ACCESS_LOG_FIELDS: Record<string, string> = {
  requestId: "$context.requestId",
  requestTimeEpoch: "$context.requestTimeEpoch",
  httpMethod: "$context.httpMethod",
  path: "$context.path",
  routeKey: "$context.routeKey",
  protocol: "$context.protocol",
  sourceIp: "$context.identity.sourceIp",
  status: "$context.status",
  responseLength: "$context.responseLength",
  responseLatency: "$context.responseLatency",
  integrationLatency: "$context.integrationLatency",
  integrationStatus: "$context.integrationStatus",
  integrationRequestId: "$context.integration.requestId",
  integrationError: "$context.integrationErrorMessage",
  error: "$context.error.message",
};

// O mesmo src/ da aplicacao que vira a imagem dos conteineres; o zip e gerado pelo CDK.
export function appCode(): lambda.Code {
  return lambda.Code.fromAsset(join(import.meta.dirname, "..", "..", "app", "src"));
}

export interface BenchFunctionProps {
  config: BenchConfig;
  code: lambda.Code;
  memoryMb: number;
  model: "lambda" | "lambda-pc";
  environment?: Record<string, string>;
}

// Funcao da API com a configuracao comum a Lambda e a Lambda com PC: Node 24, x86_64,
// sem concorrencia reservada, log em JSON e grupo de log proprio que some com a stack.
// Os IDs logicos (Logs<memoria> e Fn<memoria>) nao mudam, para nao substituir o que ja existe.
export function benchFunction(scope: Construct, props: BenchFunctionProps): lambda.Function {
  const { config, memoryMb } = props;
  const cfg = config.lambda;

  const logGroup = new logs.LogGroup(scope, `Logs${memoryMb}`, {
    retention: retentionOf(config),
    removalPolicy: RemovalPolicy.DESTROY,
  });

  return new lambda.Function(scope, `Fn${memoryMb}`, {
    runtime: lambda.Runtime.NODEJS_24_X,
    architecture: lambda.Architecture.X86_64,
    handler: "lambda.handler",
    code: props.code,
    memorySize: memoryMb,
    timeout: Duration.seconds(cfg.timeoutS),
    // JSON para o platform.report de cada invocacao vir estruturado.
    loggingFormat: lambda.LoggingFormat.JSON,
    logGroup,
    environment: { MODEL: props.model, ...props.environment },
  });
}

// HTTP API (payload 2.0) com o limite de taxa do estagio padrao e access log em grupo proprio.
// O HTTP API nao aceita politica de recurso: o limite, acima do maior cenario, restringe o estrago
// de quem descobrir a URL.
export function benchApi(
  scope: Construct,
  config: BenchConfig,
  memoryMb: number,
  apiName: string,
  target: lambda.IFunction,
): apigwv2.HttpApi {
  const api = new apigwv2.HttpApi(scope, `Api${memoryMb}`, {
    apiName,
    defaultIntegration: new HttpLambdaIntegration(`Integration${memoryMb}`, target),
  });
  // Grupo criado aqui para sumir com a stack, com a mesma retencao dos logs da funcao. O nome gerado
  // comeca pelo nome da stack, que e o prefixo que o papel do gerador pode ler.
  const accessLogs = new logs.LogGroup(scope, `AccessLogs${memoryMb}`, {
    retention: retentionOf(config),
    removalPolicy: RemovalPolicy.DESTROY,
  });

  const stage = api.defaultStage!.node.defaultChild as apigwv2.CfnStage;
  stage.defaultRouteSettings = {
    throttlingRateLimit: config.lambda.apiRateLimit,
    throttlingBurstLimit: config.lambda.apiBurstLimit,
  };
  stage.accessLogSettings = {
    destinationArn: accessLogs.logGroupArn,
    format: JSON.stringify(ACCESS_LOG_FIELDS),
  };
  // A coleta (bench collect) encontra o grupo pela saida da stack.
  new CfnOutput(scope, `AccessLogGroup${memoryMb}`, { value: accessLogs.logGroupName });
  return api;
}
