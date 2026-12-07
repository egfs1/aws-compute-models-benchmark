import { CfnOutput, RemovalPolicy, Stack, type StackProps } from "aws-cdk-lib";
import * as bcm from "aws-cdk-lib/aws-bcmdataexports";
import * as budgets from "aws-cdk-lib/aws-budgets";
import * as ec2 from "aws-cdk-lib/aws-ec2";
import * as ecr from "aws-cdk-lib/aws-ecr";
import * as iam from "aws-cdk-lib/aws-iam";
import * as s3 from "aws-cdk-lib/aws-s3";
import type { Construct } from "constructs";
import type { BenchConfig } from "./config.ts";

export interface BaseStackProps extends StackProps {
  config: BenchConfig;
}

// Conta que entrega os logs de acesso do ELB em us-east-1, e o prefixo deles no bucket de resultados.
export const ELB_ACCOUNT_US_EAST_1 = "127311923021";
export const ALB_LOG_PREFIX = "alb-logs";
// Prefixo onde o `bench archive` exporta os grupos de log inteiros (CloudWatch Logs -> S3).
export const LOG_ARCHIVE_PREFIX = "logs-archive";

// Colunas lidas pela analise de custo observado. line_item_resource_id so existe com INCLUDE_RESOURCES=TRUE.
export const CUR_COLUMNS = [
  "identity_line_item_id",
  "bill_billing_period_start_date",
  "line_item_usage_account_id",
  "line_item_line_item_type",
  "line_item_usage_start_date",
  "line_item_usage_end_date",
  "line_item_product_code",
  "line_item_usage_type",
  "line_item_operation",
  "line_item_resource_id",
  "line_item_usage_amount",
  "line_item_unblended_cost",
  "line_item_line_item_description",
  "product_region_code",
  "pricing_unit",
  "pricing_public_on_demand_rate",
  "pricing_public_on_demand_cost",
  "resource_tags",
];

// Recursos compartilhados por todos os modelos. Fica no ar durante o projeto inteiro.
export class BaseStack extends Stack {
  readonly vpc: ec2.Vpc;
  readonly resultsBucket: s3.Bucket;
  readonly costBucket: s3.Bucket;
  readonly repository: ecr.Repository;

  constructor(scope: Construct, id: string, props: BaseStackProps) {
    super(scope, id, props);
    const { config } = props;

    // Sem NAT Gateway: ele cobra por hora e por GB e entraria no custo dos contêineres sem fazer parte do modelo.
    // Tarefas e instâncias usam IP público; os security groups (nas stacks de cada modelo) só aceitam o ALB.
    this.vpc = new ec2.Vpc(this, "Vpc", {
      maxAzs: 2,
      natGateways: 0,
      subnetConfiguration: [{ name: "public", subnetType: ec2.SubnetType.PUBLIC, cidrMask: 24 }],
    });

    const bucketDefaults: s3.BucketProps = {
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      encryption: s3.BucketEncryption.S3_MANAGED,
      enforceSSL: true,
      removalPolicy: RemovalPolicy.RETAIN,
    };

    // Os dois buckets ficam de propósito depois do destroy: o dado bruto é o produto do experimento.
    this.resultsBucket = new s3.Bucket(this, "Results", bucketDefaults);
    this.costBucket = new s3.Bucket(this, "Cost", bucketDefaults);

    // Logs de acesso dos ALBs (stacks fargate e ec2) em alb-logs/<modelo>/ no bucket de resultados.
    // Em us-east-1 quem entrega é a conta do Elastic Load Balancing na região (documentação da AWS).
    this.resultsBucket.addToResourcePolicy(
      new iam.PolicyStatement({
        sid: "AlbAccessLogs",
        principals: [new iam.AccountPrincipal(ELB_ACCOUNT_US_EAST_1)],
        actions: ["s3:PutObject"],
        resources: [this.resultsBucket.arnForObjects(`${ALB_LOG_PREFIX}/*/AWSLogs/${this.account}/*`)],
      }),
    );

    // Exportação dos grupos de log (bench archive) para logs-archive/ no bucket de resultados. Os grupos da Lambda
    // e dos contêineres somem com as stacks; o arquivo no bucket (RETAIN) guarda o dado bruto. Política documentada
    // da exportação do CloudWatch Logs para S3, restrita a esta conta e a grupos de log desta região.
    const logsPrincipal = new iam.ServicePrincipal(`logs.${this.region}.amazonaws.com`);
    const logsSource = {
      StringEquals: { "aws:SourceAccount": this.account },
      ArnLike: { "aws:SourceArn": `arn:aws:logs:${this.region}:${this.account}:log-group:*` },
    };
    this.resultsBucket.addToResourcePolicy(
      new iam.PolicyStatement({
        sid: "LogsExportAcl",
        principals: [logsPrincipal],
        actions: ["s3:GetBucketAcl"],
        resources: [this.resultsBucket.bucketArn],
        conditions: logsSource,
      }),
    );
    this.resultsBucket.addToResourcePolicy(
      new iam.PolicyStatement({
        sid: "LogsExportWrite",
        principals: [logsPrincipal],
        actions: ["s3:PutObject"],
        resources: [this.resultsBucket.arnForObjects(`${LOG_ARCHIVE_PREFIX}/*`)],
        conditions: {
          ...logsSource,
          StringEquals: { ...logsSource.StringEquals, "s3:x-amz-acl": "bucket-owner-full-control" },
        },
      }),
    );

    // Política documentada para entregas do Data Exports / CUR.
    // Partição fixa em "aws": o experimento roda só em us-east-1 (this.partition viraria um token no template).
    const costArnPattern = [
      `arn:aws:cur:${this.region}:${this.account}:definition/*`,
      `arn:aws:bcm-data-exports:${this.region}:${this.account}:export/*`,
    ];
    this.costBucket.addToResourcePolicy(
      new iam.PolicyStatement({
        sid: "EnableAWSDataExportsToWriteToS3AndCheckPolicy",
        principals: [
          new iam.ServicePrincipal("billingreports.amazonaws.com"),
          new iam.ServicePrincipal("bcm-data-exports.amazonaws.com"),
        ],
        actions: ["s3:PutObject", "s3:GetBucketPolicy"],
        resources: [this.costBucket.bucketArn, this.costBucket.arnForObjects("*")],
        conditions: {
          StringLike: { "aws:SourceAccount": this.account, "aws:SourceArn": costArnPattern },
        },
      }),
    );

    const costExport = new bcm.CfnExport(this, "CostExport", {
      export: {
        name: config.costExport.name,
        description: "CUR 2.0 horaria com recursos e tags, para o custo observado",
        dataQuery: {
          queryStatement: `SELECT ${CUR_COLUMNS.join(", ")} FROM COST_AND_USAGE_REPORT`,
          tableConfigurations: {
            COST_AND_USAGE_REPORT: {
              TIME_GRANULARITY: "HOURLY",
              INCLUDE_RESOURCES: "TRUE",
              INCLUDE_MANUAL_DISCOUNT_COMPATIBILITY: "FALSE",
              INCLUDE_SPLIT_COST_ALLOCATION_DATA: "FALSE",
            },
          },
        },
        destinationConfigurations: {
          s3Destination: {
            s3Bucket: this.costBucket.bucketName,
            s3Prefix: config.costExport.prefix,
            s3Region: this.region,
            s3OutputConfigurations: {
              outputType: "CUSTOM",
              format: "PARQUET",
              compression: "PARQUET",
              overwrite: "OVERWRITE_REPORT",
            },
          },
        },
        refreshCadence: { frequency: "SYNCHRONOUS" },
      },
    });
    // A AWS valida a política do bucket ao criar a exportação.
    costExport.node.addDependency(this.costBucket.policy!);

    const { budget } = config;
    const subscribers = [{ subscriptionType: "EMAIL", address: config.alertEmail }];
    new budgets.CfnBudget(this, "Budget", {
      budget: {
        budgetName: `bench-${budget.usd}usd`,
        budgetType: "COST",
        timeUnit: "MONTHLY",
        budgetLimit: { amount: budget.usd, unit: "USD" },
      },
      notificationsWithSubscribers: [
        ...budget.alertPercents.map((threshold) => ({
          notification: {
            notificationType: "ACTUAL",
            comparisonOperator: "GREATER_THAN",
            thresholdType: "PERCENTAGE",
            threshold,
          },
          subscribers,
        })),
        {
          notification: {
            notificationType: "FORECASTED",
            comparisonOperator: "GREATER_THAN",
            thresholdType: "PERCENTAGE",
            threshold: budget.forecastAlertPercent,
          },
          subscribers,
        },
      ],
    });

    // Uma imagem por versão do app, sem sobrescrever tags. O `make image` constrói e envia.
    // Some junto com a stack (diferente dos buckets), com as imagens dentro.
    this.repository = new ecr.Repository(this, "Repository", {
      repositoryName: config.project,
      imageTagMutability: ecr.TagMutability.IMMUTABLE,
      removalPolicy: RemovalPolicy.DESTROY,
      emptyOnDelete: true,
      lifecycleRules: [{ maxImageCount: 10 }],
    });

    new CfnOutput(this, "ResultsBucketName", { value: this.resultsBucket.bucketName });
    new CfnOutput(this, "CostBucketName", { value: this.costBucket.bucketName });
    new CfnOutput(this, "RepositoryUri", { value: this.repository.repositoryUri });
  }
}
