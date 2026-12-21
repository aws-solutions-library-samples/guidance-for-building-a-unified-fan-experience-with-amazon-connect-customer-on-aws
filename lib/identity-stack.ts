// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { CfnOutput, Duration, Stack, StackProps } from 'aws-cdk-lib';
import * as entityresolution from 'aws-cdk-lib/aws-entityresolution';
import * as glue from 'aws-cdk-lib/aws-glue';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as kms from 'aws-cdk-lib/aws-kms';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';
import { FanPipeline } from './fan-pipeline';
import { Ingest } from './ingest';
import { Fan360Config } from './config';
import { IdentityContract, fieldsHash, loadIdentityContract } from './identity-contract';

export interface IdentityStackProps extends StackProps {
  readonly config: Fan360Config;
  readonly key: kms.IKey;
  readonly dataBucket: s3.IBucket;
  /** Sport packs to create matching workflows for. */
  readonly sports: readonly string[];
  /** The identity contract. Default: config/identity.json. */
  readonly contract?: IdentityContract;
}

export const identityPrefixes = (sport: string) => ({
  input: `entity-resolution/input/${sport}`,
  output: `entity-resolution/output/${sport}`,
});

/**
 * Identity: one AWS Entity Resolution rule-based matching workflow per sport pack, reading
 * the generator's source records through a Glue table and writing one match ID per person.
 * Nothing runs until `npm run identity`, so the stack itself costs nothing.
 */
export class IdentityStack extends Stack {
  public readonly workflowNames: Record<string, string> = {};

  public constructor(scope: Construct, id: string, props: IdentityStackProps) {
    super(scope, id, props);
    const { config, key, dataBucket } = props;
    const contract = props.contract ?? loadIdentityContract();
    const columns = contract.fields.map((f) => f.name);
    const databaseName = `${config.deploymentName.replace(/-/g, '_')}_identity`;

    const database = new glue.CfnDatabase(this, 'Database', {
      catalogId: config.account,
      databaseInput: { name: databaseName, description: 'Unified Fan Experience sample: source records for identity resolution' },
    });

    const role = new iam.Role(this, 'EntityResolutionRole', {
      assumedBy: new iam.ServicePrincipal('entityresolution.amazonaws.com', {
        conditions: { StringEquals: { 'aws:SourceAccount': config.account } },
      }),
      description: 'Reads synthetic source records and writes match IDs for the Unified Fan Experience sample',
      maxSessionDuration: Duration.hours(1),
    });
    // Built from config/identity.json. A schema mapping in use cannot change, so its name carries
    // a hash of the fields: a new contract creates a new mapping and the workflows move to it.
    const schema = new entityresolution.CfnSchemaMapping(this, 'Schema', {
      schemaName: `${config.deploymentName}-fan-identity-${fieldsHash(contract)}`,
      description: 'Source records from ticketing, membership, retail and the app (config/identity.json)',
      mappedInputFields: contract.fields.map((f) => ({ fieldName: f.name, type: f.type, ...(f.matchKey ? { matchKey: f.matchKey } : {}) })),
    });

    const tableArns: string[] = [];
    for (const sport of props.sports) {
      const { input, output } = identityPrefixes(sport);
      const tableName = `${sport}_source_records`;
      const table = new glue.CfnTable(this, `Table-${sport}`, {
        catalogId: config.account,
        databaseName,
        tableInput: {
          name: tableName,
          description: `${sport} source records (CSV with header, from data-generator)`,
          tableType: 'EXTERNAL_TABLE',
          // Entity Resolution reads column names from the file's header row.
          parameters: { classification: 'csv', EXTERNAL: 'TRUE', 'skip.header.line.count': '1' },
          storageDescriptor: {
            columns: columns.map((name) => ({ name, type: 'string' })),
            location: `s3://${dataBucket.bucketName}/${input}/`,
            inputFormat: 'org.apache.hadoop.mapred.TextInputFormat',
            outputFormat: 'org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat',
            serdeInfo: {
              serializationLibrary: 'org.apache.hadoop.hive.serde2.lazy.LazySimpleSerDe',
              parameters: { 'field.delim': ',' },
            },
          },
        },
      });
      table.addResourceDependency(database);
      const tableArn = this.formatArn({ service: 'glue', resource: 'table', resourceName: `${databaseName}/${tableName}` });
      tableArns.push(tableArn);

      // Rule type cannot change in place; a different name makes CloudFormation replace it.
      const workflowName = `${config.deploymentName}-${sport}-identity`;
      const workflow = new entityresolution.CfnMatchingWorkflow(this, `Workflow-${sport}`, {
        workflowName,
        description: `Resolve ${sport} fans across source systems to one match ID each`,
        // Normalisation off: scripts/identity.py standardises phones (E.164), emails (lowercase)
        // and names (trimmed) first. With ungrouped name and phone fields the service's own
        // normalisation left advanced-rule match keys unmatchable.
        inputSourceConfig: [{ inputSourceArn: tableArn, schemaArn: schema.attrSchemaArn, applyNormalization: true }],
        outputSourceConfig: [{
          outputS3Path: `s3://${dataBucket.bucketName}/${output}/`,
          kmsArn: key.keyArn,
          applyNormalization: false,
          output: contract.fields.map((f) => ({ name: f.name, hashed: f.hashOutput === true })),
        }],
        // Simple rule type: a waterfall, so a record matched by rule 1 is not offered to rule 2.
        // Transitive matching (advanced rule type) would close that gap, but in our tests its
        // second rule never matched; reported to the service team.
        resolutionTechniques: {
          resolutionType: 'RULE_MATCHING',
          ruleBasedProperties: {
            attributeMatchingModel: 'ONE_TO_ONE',
            matchPurpose: 'IDENTIFIER_GENERATION',
            // In order, from config/identity.json. Each rule's reason is there beside it.
            rules: contract.rules.map((r) => ({ ruleName: r.name, matchingKeys: [...r.matchingKeys] })),
          },
        },
        roleArn: role.roleArn,
      });
      workflow.addResourceDependency(table);
      workflow.node.addDependency(role);
      this.workflowNames[sport] = workflowName;
      new CfnOutput(this, `Workflow${sport.charAt(0).toUpperCase()}${sport.slice(1)}`, { value: workflowName });
    }

    role.addToPolicy(new iam.PolicyStatement({
      sid: 'ReadInput',
      actions: ['s3:GetObject'],
      resources: props.sports.map((s) => dataBucket.arnForObjects(`${identityPrefixes(s).input}/*`)),
    }));
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'WriteOutput',
      actions: ['s3:PutObject'],
      resources: props.sports.map((s) => dataBucket.arnForObjects(`${identityPrefixes(s).output}/*`)),
    }));
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'ListBucket',
      actions: ['s3:ListBucket', 's3:GetBucketLocation'],
      resources: [dataBucket.bucketArn],
    }));
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'Catalog',
      actions: ['glue:GetDatabase', 'glue:GetTable', 'glue:GetPartition', 'glue:GetPartitions', 'glue:BatchGetPartition', 'glue:GetSchema', 'glue:GetSchemaVersion'],
      resources: [
        this.formatArn({ service: 'glue', resource: 'catalog' }),
        this.formatArn({ service: 'glue', resource: 'database', resourceName: databaseName }),
        ...tableArns,
      ],
    }));
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'Key',
      actions: ['kms:Decrypt', 'kms:GenerateDataKey', 'kms:DescribeKey'],
      resources: [key.keyArn],
      conditions: { StringEquals: { 'kms:ViaService': `s3.${config.region}.amazonaws.com` } },
    }));

    new CfnOutput(this, 'GlueDatabase', { value: databaseName });

    // Ingest: sources land raw in S3 (upload, AppFlow, Firehose); Transform standardises them.
    new Ingest(this, 'Ingest', { config, key, dataBucket, sports: props.sports });

    // Event-driven identity and load: a source drop in S3 starts it; no laptop in the path.
    new FanPipeline(this, 'Pipeline', {
      config, key, dataBucket, sports: props.sports, workflowNames: this.workflowNames,
      systems: String(this.node.tryGetContext('pipelineSystems') ?? contract.sourceSystems.join(',')).split(',').map((x) => x.trim()).filter(Boolean),
      demoRecipient: this.node.tryGetContext('demoRecipient') ?? process.env.FAN360_RECIPIENT,
      limits: {
        concurrency: this.node.tryGetContext('pipelineConcurrency'),
        batchSize: this.node.tryGetContext('pipelineBatchSize'),
        maxStale: this.node.tryGetContext('pipelineMaxStale'),
        maxStaleFraction: this.node.tryGetContext('pipelineMaxStaleFraction'),
      },
    });
  }
}
