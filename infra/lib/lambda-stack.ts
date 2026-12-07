import { CfnOutput, Stack, type StackProps } from "aws-cdk-lib";
import type { Construct } from "constructs";
import { appCode, benchApi, benchFunction } from "./bench-function.ts";
import type { BenchConfig } from "./config.ts";

export interface LambdaStackProps extends StackProps {
  config: BenchConfig;
}

// Lambda sob demanda: uma funcao e uma HTTP API por memoria (piloto de memoria e, depois, as baterias).
export class LambdaStack extends Stack {
  constructor(scope: Construct, id: string, props: LambdaStackProps) {
    super(scope, id, props);
    const { config } = props;
    const code = appCode();

    for (const memoryMb of config.lambda.memoriesMb) {
      const fn = benchFunction(this, {
        config,
        code,
        memoryMb,
        model: "lambda",
        // O executor muda este valor antes de cada teste: a mudanca descarta todos os ambientes de execucao.
        environment: { BENCH_RESET: "0" },
      });
      const api = benchApi(this, config, memoryMb, `${config.project}-lambda-${memoryMb}`, fn);

      new CfnOutput(this, `Function${memoryMb}`, { value: fn.functionName });
      new CfnOutput(this, `Url${memoryMb}`, { value: api.apiEndpoint });
    }
  }
}
