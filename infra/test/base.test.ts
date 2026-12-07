import { test } from "node:test";
import assert from "node:assert/strict";
import { App, Tags } from "aws-cdk-lib";
import { Match, Template } from "aws-cdk-lib/assertions";
import { BaseStack } from "../lib/base-stack.ts";
import { config, env } from "./fixtures.ts";

function synth() {
  const app = new App();
  Tags.of(app).add("Project", config.project);
  const stack = new BaseStack(app, "base", { env, config });
  Tags.of(stack).add("Model", "shared");
  return Template.fromStack(stack);
}

const t = synth();

test("VPC com 2 zonas, so sub-redes publicas e sem NAT", () => {
  t.resourceCountIs("AWS::EC2::Subnet", 2);
  t.resourceCountIs("AWS::EC2::NatGateway", 0);
  t.resourceCountIs("AWS::EC2::InternetGateway", 1);
  t.allResourcesProperties("AWS::EC2::Subnet", { MapPublicIpOnLaunch: true });
});

test("buckets de resultados e de custos ficam depois do destroy e sao privados", () => {
  const buckets = t.findResources("AWS::S3::Bucket");
  assert.equal(Object.keys(buckets).length, 2);
  for (const b of Object.values(buckets)) {
    assert.equal(b.DeletionPolicy, "Retain");
    assert.equal(b.Properties.PublicAccessBlockConfiguration.BlockPublicPolicy, true);
  }
});

test("o bucket de custos aceita as entregas do Data Exports apenas desta conta", () => {
  t.hasResourceProperties("AWS::S3::BucketPolicy", {
    PolicyDocument: {
      Statement: Match.arrayWith([
        Match.objectLike({
          Principal: { Service: ["billingreports.amazonaws.com", "bcm-data-exports.amazonaws.com"] },
          Action: ["s3:PutObject", "s3:GetBucketPolicy"],
          Condition: {
            StringLike: {
              "aws:SourceAccount": "111111111111",
              "aws:SourceArn": [
                "arn:aws:cur:us-east-1:111111111111:definition/*",
                "arn:aws:bcm-data-exports:us-east-1:111111111111:export/*",
              ],
            },
          },
        }),
      ]),
    },
  });
});

test("exportacao CUR 2.0 horaria, com recursos, em Parquet", () => {
  t.hasResourceProperties("AWS::BCMDataExports::Export", {
    Export: {
      DataQuery: {
        QueryStatement: Match.stringLikeRegexp("line_item_resource_id.*resource_tags.*FROM COST_AND_USAGE_REPORT"),
        TableConfigurations: {
          COST_AND_USAGE_REPORT: Match.objectLike({ TIME_GRANULARITY: "HOURLY", INCLUDE_RESOURCES: "TRUE" }),
        },
      },
      DestinationConfigurations: {
        S3Destination: Match.objectLike({
          S3Prefix: "cur2",
          S3Region: "us-east-1",
          S3OutputConfigurations: Match.objectLike({ Format: "PARQUET", Compression: "PARQUET" }),
        }),
      },
    },
  });
});

test("orcamento de US$ 100 com alertas em 50, 80 e 100% e previsao", () => {
  t.hasResourceProperties("AWS::Budgets::Budget", {
    Budget: Match.objectLike({ BudgetLimit: { Amount: 100, Unit: "USD" }, TimeUnit: "MONTHLY" }),
  });
  const budget = Object.values(t.findResources("AWS::Budgets::Budget"))[0];
  const notes = budget.Properties.NotificationsWithSubscribers.map(
    (n: any) => `${n.Notification.NotificationType}:${n.Notification.Threshold}`,
  );
  assert.deepEqual(notes, ["ACTUAL:50", "ACTUAL:80", "ACTUAL:100", "FORECASTED:100"]);
});

test("repositorio ECR com tags imutaveis que some com a stack", () => {
  t.hasResourceProperties("AWS::ECR::Repository", {
    RepositoryName: config.project,
    ImageTagMutability: "IMMUTABLE",
  });
  const repo = Object.values(t.findResources("AWS::ECR::Repository"))[0];
  assert.equal(repo.DeletionPolicy, "Delete");
});

test("VPC carrega as tags Project e Model", () => {
  t.hasResourceProperties("AWS::EC2::VPC", {
    Tags: Match.arrayWith([
      // o CDK ordena as tags por chave
      { Key: "Model", Value: "shared" },
      { Key: "Project", Value: config.project },
    ]),
  });
});

test("o bucket de resultados aceita a exportacao do CloudWatch Logs so em logs-archive/ e desta conta", () => {
  const policies = Object.values(t.findResources("AWS::S3::BucketPolicy"));
  const statements = policies.flatMap((p) => p.Properties.PolicyDocument.Statement);
  const write = statements.find((s) => s.Sid === "LogsExportWrite");
  const acl = statements.find((s) => s.Sid === "LogsExportAcl");
  assert.ok(write && acl);
  assert.deepEqual(write.Principal, { Service: `logs.${env.region}.amazonaws.com` });
  assert.equal(write.Action, "s3:PutObject");
  assert.match(JSON.stringify(write.Resource), /\/logs-archive\/\*/);
  assert.equal(write.Condition.StringEquals["aws:SourceAccount"], env.account);
  assert.equal(write.Condition.StringEquals["s3:x-amz-acl"], "bucket-owner-full-control");
  assert.equal(write.Condition.ArnLike["aws:SourceArn"], `arn:aws:logs:${env.region}:${env.account}:log-group:*`);
  assert.equal(acl.Action, "s3:GetBucketAcl");
  assert.equal(acl.Condition.StringEquals["aws:SourceAccount"], env.account);
});
