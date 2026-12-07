import { CfnOutput, Stack, type StackProps } from "aws-cdk-lib";
import * as lambda from "aws-cdk-lib/aws-lambda";
import type { Construct } from "constructs";
import { appCode, benchApi, benchFunction } from "./bench-function.ts";
import type { BenchConfig } from "./config.ts";

export interface LambdaPcStackProps extends StackProps {
  config: BenchConfig;
}

// Lambda com Provisioned Concurrency: funcao propria, versao publicada, alias "live" e uma HTTP API
// que chama o alias. O alias nasce sem PC; o executor aplica o N no inicio do bloco e o remove no fim,
// porque o PC cobra por hora configurada mesmo sem trafego.
export class LambdaPcStack extends Stack {
  constructor(scope: Construct, id: string, props: LambdaPcStackProps) {
    super(scope, id, props);
    const { config } = props;
    const cfg = config.lambdaPc;
    if (cfg.memoriesMb.length === 0) {
      throw new Error("lambda_pc.memories_mb esta vazio: a stack lambda-pc so existe depois do piloto de memoria");
    }
    const code = appCode();

    for (const memoryMb of cfg.memoriesMb) {
      // Funcao separada da stack lambda: o BENCH_RESET de la nao toca o PC, e a tag Model=lambda-pc
      // separa o custo. Sem BENCH_RESET aqui: o PC nao e zerado entre testes.
      const fn = benchFunction(this, { config, code, memoryMb, model: "lambda-pc" });

      // PC nao funciona no $LATEST. currentVersion publica uma versao nova a cada mudanca de codigo ou
      // configuracao, e o alias passa a apontar para ela.
      const alias = new lambda.Alias(this, `Live${memoryMb}`, {
        aliasName: cfg.aliasName,
        version: fn.currentVersion,
      });

      const api = benchApi(this, config, memoryMb, `${config.project}-lambda-pc-${memoryMb}`, alias);

      new CfnOutput(this, `Function${memoryMb}`, { value: fn.functionName });
      new CfnOutput(this, `Alias${memoryMb}`, { value: cfg.aliasName });
      new CfnOutput(this, `Version${memoryMb}`, { value: fn.currentVersion.version });
      new CfnOutput(this, `Url${memoryMb}`, { value: api.apiEndpoint });
    }
  }
}
