// Nomes das stacks. O CDK gera o nome físico dos recursos com o nome da stack na frente
// (por exemplo, lambda-Fn128...), e o papel do gerador usa esses prefixos para limitar as permissões.
export const STACKS = {
  base: "base",
  loadgen: "loadgen",
  lambda: "lambda",
  lambdaPc: "lambda-pc",
  fargate: "fargate",
  ec2: "ec2",
  ec2Intel: "ec2-intel",
  lowrate: "lowrate",
  fargateDiag: "fargate-diag",
} as const;
