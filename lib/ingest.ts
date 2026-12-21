// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as fs from 'node:fs';
import * as path from 'node:path';
import { CfnOutput, Duration, RemovalPolicy, Stack } from 'aws-cdk-lib';
import * as appflow from 'aws-cdk-lib/aws-appflow';
import * as events from 'aws-cdk-lib/aws-events';
import * as targets from 'aws-cdk-lib/aws-events-targets';
import * as firehose from 'aws-cdk-lib/aws-kinesisfirehose';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as kms from 'aws-cdk-lib/aws-kms';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as scheduler from 'aws-cdk-lib/aws-scheduler';
import * as sfn from 'aws-cdk-lib/aws-stepfunctions';
import * as tasks from 'aws-cdk-lib/aws-stepfunctions-tasks';
import { Construct } from 'constructs';
import { Fan360Config } from './config';
import { pipelineCode } from './fan-pipeline';
import { acknowledge } from './nag';

/** config/sources.json: where each source system's data lands and how Transform maps it. */
export interface SourcesConfig {
  readonly rawPrefix: string;
  readonly systems: Record<string, {
    readonly landing: 'upload' | 'appflow' | 'stream';
    readonly recordIdPrefix: string;
    readonly feeds: Record<string, {
      readonly kind?: string;
      readonly columns?: Record<string, string>;
      readonly typeField?: string;
      readonly types?: Record<string, { kind: string; columns: Record<string, string> }>;
    }>;
  }>;
}

export function loadSources(file = path.join(__dirname, '..', '..', 'config', 'sources.json')): SourcesConfig {
  return JSON.parse(fs.readFileSync(file, 'utf8')) as SourcesConfig;
}

/** Where the AppFlow stand-in for a SaaS source reads from (the sample's "connector" data). */
export const CONNECTOR_PREFIX = 'connectors';

export interface IngestProps {
  readonly config: Fan360Config;
  readonly key: kms.IKey;
  readonly dataBucket: s3.IBucket;
  readonly sports: readonly string[];
  readonly sources?: SourcesConfig;
}

/**
 * Ingest: every source lands raw in S3, then Transform standardises it into the per-system
 * deliveries the fan pipeline reads.
 *
 *   upload  a CSV export dropped in raw/<source>/<batch>/<feed>/, then _READY (vendor or AWS Transfer Family)
 *   appflow an Amazon AppFlow flow per feed writes raw/<source>/appflow/<feed>/ (any AppFlow connector)
 *   stream  Amazon Data Firehose writes JSON Lines to raw/<source>/stream/<feed>/<yyyyMMdd>/; closed daily
 *
 * Each path signals that a feed is complete (the _READY object, the AppFlow run's end event, the
 * daily schedule), which starts the Transform workflow. Transform reads only raw/ and writes only
 * pipeline/staging/ and pipeline/input/, so nothing it starts can start it again.
 */
export class Ingest extends Construct {
  public readonly transformMachine: sfn.StateMachine;
  public readonly streams: Record<string, string> = {};
  public readonly flows: Record<string, string> = {};

  public constructor(scope: Construct, id: string, props: IngestProps) {
    super(scope, id);
    const stack = Stack.of(this);
    const { config, key, dataBucket } = props;
    const sources = props.sources ?? loadSources();
    const raw = sources.rawPrefix;
    const name = `${config.deploymentName}-ingest`;
    const objects = (prefix: string) => dataBucket.arnForObjects(`${prefix}/*`);

    // ------------------------------------------------------------ Transform
    const role = new iam.Role(this, 'TransformRole', {
      assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'),
      description: 'Maps raw source data onto the data contract; reads raw/, writes staging and pipeline input only',
    });
    const logGroup = new logs.LogGroup(this, 'TransformLogs', {
      logGroupName: `/aws/lambda/${name}-transform`, retention: logs.RetentionDays.ONE_MONTH,
      encryptionKey: key, removalPolicy: RemovalPolicy.DESTROY,
    });
    logGroup.grantWrite(role);
    role.addToPolicy(new iam.PolicyStatement({
      actions: ['s3:GetObject'],
      resources: [objects(raw), objects('pipeline/staging'), dataBucket.arnForObjects('pipeline/input/*/manifest.json')],
    }));
    role.addToPolicy(new iam.PolicyStatement({
      actions: ['s3:ListBucket'], resources: [dataBucket.bucketArn],
      conditions: { StringLike: { 's3:prefix': [`${raw}/*`, 'pipeline/staging/*', 'pipeline/input/*'] } },
    }));
    role.addToPolicy(new iam.PolicyStatement({ actions: ['s3:PutObject'], resources: [objects('pipeline/staging'), objects('pipeline/input')] }));
    role.addToPolicy(new iam.PolicyStatement({ actions: ['kms:Decrypt', 'kms:Encrypt', 'kms:GenerateDataKey'], resources: [key.keyArn] }));
    const transform = new lambda.Function(this, 'Transform', {
      functionName: `${name}-transform`, runtime: lambda.Runtime.PYTHON_3_15, architecture: lambda.Architecture.ARM_64,
      handler: 'index.transform', code: pipelineCode(), role, memorySize: 2048, timeout: Duration.minutes(10),
      reservedConcurrentExecutions: 5, environmentEncryption: key, logGroup,
      environment: { DATA_BUCKET: dataBucket.bucketName, SPORTS: props.sports.join(','), DEPLOYMENT_NAME: config.deploymentName },
      description: 'Maps one landed feed onto the data contract and delivers a system batch once every feed is in',
    });

    // Flow name -> source and feed, so an AppFlow end-of-run event says which feed finished.
    const flowTable: Record<string, { source: string; feed: string }> = {};
    for (const sport of props.sports) {
      for (const [system, spec] of Object.entries(sources.systems)) {
        if (spec.landing !== 'appflow') continue;
        for (const feed of Object.keys(spec.feeds)) flowTable[`${name}-${sport}-${system}-${feed}`] = { source: `${sport}-${system}`, feed };
      }
    }
    const table = JSON.stringify(flowTable);
    const fromUpload = sfn.Pass.jsonata(this, 'FromUpload', {
      outputs: {
        source: "{% $split($states.input.detail.object.key, '/')[1] %}",
        batch: "{% $split($states.input.detail.object.key, '/')[2] %}",
        feed: "{% $split($states.input.detail.object.key, '/')[3] %}",
        prefix: `{% '${raw}/' & $split($states.input.detail.object.key, '/')[1] & '/' & $split($states.input.detail.object.key, '/')[2] & '/' & $split($states.input.detail.object.key, '/')[3] & '/' %}`,
      },
    });
    const fromAppFlow = sfn.Pass.jsonata(this, 'FromAppFlow', {
      outputs: {
        source: `{% $lookup(${table}, $states.input.detail.\`flow-name\`).source %}`,
        feed: `{% $lookup(${table}, $states.input.detail.\`flow-name\`).feed %}`,
        batch: "{% $replace($substring($states.input.detail.`end-time`, 0, 10), '-', '') %}",
        executionId: '{% $states.input.detail.`execution-id` %}',
        prefix: `{% '${raw}/' & $lookup(${table}, $states.input.detail.\`flow-name\`).source & '/appflow/' & $lookup(${table}, $states.input.detail.\`flow-name\`).feed & '/' %}`,
      },
    });
    const fromSchedule = sfn.Pass.jsonata(this, 'FromScheduleOrRequest', {
      outputs: {
        source: '{% $states.input.source %}',
        feed: '{% $states.input.feed %}',
        // The nightly close takes yesterday's folder (UTC); a request may name its batch.
        batch: "{% $exists($states.input.batch) ? $states.input.batch : $fromMillis($toMillis($now()) - 86400000, '[Y0001][M01][D01]') %}",
        prefix: `{% '${raw}/' & $states.input.source & '/stream/' & $states.input.feed & '/' & ($exists($states.input.batch) ? $states.input.batch : $fromMillis($toMillis($now()) - 86400000, '[Y0001][M01][D01]')) & '/' %}`,
      },
    });
    const invoke = tasks.LambdaInvoke.jsonata(this, 'MapAndDeliver', {
      lambdaFunction: transform,
      payload: sfn.TaskInput.fromText('{% $states.input %}'),
      outputs: '{% $states.result.Payload %}',
    });
    const notOurs = new sfn.Succeed(this, 'NotAFeed');
    const route = sfn.Choice.jsonata(this, 'WhichLandingPath')
      .when(sfn.Condition.jsonata("{% $states.input.`detail-type` = 'Object Created' and $count($split($states.input.detail.object.key, '/')) = 5 %}"), fromUpload.next(invoke))
      .when(sfn.Condition.jsonata(`{% $states.input.\`detail-type\` = 'AppFlow End Flow Run Report' and $exists($lookup(${table}, $states.input.detail.\`flow-name\`)) %}`), fromAppFlow.next(invoke))
      .when(sfn.Condition.jsonata('{% $exists($states.input.source) and $exists($states.input.feed) %}'), fromSchedule.next(invoke))
      .otherwise(notOurs);
    const machine = new sfn.StateMachine(this, 'TransformMachine', {
      stateMachineName: `${name}-transform`,
      definitionBody: sfn.DefinitionBody.fromChainable(route),
      stateMachineType: sfn.StateMachineType.STANDARD,
      timeout: Duration.minutes(20),
      tracingEnabled: true,
      logs: {
        destination: new logs.LogGroup(this, 'TransformMachineLogs', {
          logGroupName: `/aws/vendedlogs/states/${name}-transform`, retention: logs.RetentionDays.ONE_MONTH,
          encryptionKey: key, removalPolicy: RemovalPolicy.DESTROY,
        }),
        level: sfn.LogLevel.ERROR, includeExecutionData: false,
      },
    });
    acknowledge(machine, 'AwsSolutions-IAM5[Resource::*]', 'Step Functions log delivery and X-Ray actions require wildcard resources.');
    acknowledge(machine, 'AwsSolutions-SF1', 'Only errors are logged and execution data is excluded.');
    this.transformMachine = machine;

    // Upload: a feed is complete when its _READY object lands.
    new events.Rule(this, 'UploadReady', {
      ruleName: `${name}-upload-ready`,
      description: 'Runs Transform when an uploaded feed is marked ready',
      eventPattern: {
        source: ['aws.s3'], detailType: ['Object Created'],
        detail: { bucket: { name: [dataBucket.bucketName] }, object: { key: [{ wildcard: `${raw}/*/*/*/_READY` }] } },
      },
    }).addTarget(new targets.SfnStateMachine(machine, { retryAttempts: 2, maxEventAge: Duration.hours(1) }));

    // ------------------------------------------------------------ AppFlow (connector) path
    const appflowSystems = Object.entries(sources.systems).filter(([, s]) => s.landing === 'appflow');
    if (appflowSystems.length) {
      // AppFlow writes the raw zone as the service. Its flow validation rejects prefix-scoped grants,
      // so the grant is bucket-wide, limited to this account's flows;
      // each flow's destination prefix is fixed under raw/ and tested.
      dataBucket.addToResourcePolicy(new iam.PolicyStatement({
        sid: 'AllowAppFlowDestinationActions',
        principals: [new iam.ServicePrincipal('appflow.amazonaws.com')],
        actions: ['s3:PutObject', 's3:AbortMultipartUpload', 's3:ListMultipartUploadParts', 's3:ListBucketMultipartUploads',
          's3:GetBucketAcl', 's3:PutObjectAcl'],
        resources: [dataBucket.bucketArn, dataBucket.arnForObjects('*')],
        conditions: { StringEquals: { 'aws:SourceAccount': config.account } },
      }));
      new events.Rule(this, 'AppFlowRunEnded', {
        ruleName: `${name}-appflow-ended`,
        description: 'Runs Transform when an ingest AppFlow flow finishes successfully',
        eventPattern: {
          source: ['aws.appflow'], detailType: ['AppFlow End Flow Run Report'],
          detail: { 'flow-name': [{ prefix: `${name}-` }], status: ['Execution Successful'] },
        },
      }).addTarget(new targets.SfnStateMachine(machine, { retryAttempts: 2, maxEventAge: Duration.hours(1) }));
    }
    for (const sport of props.sports) {
      for (const [system, spec] of appflowSystems) {
        for (const [feed, feedSpec] of Object.entries(spec.feeds)) {
          const flowName = `${name}-${sport}-${system}-${feed}`;
          const columns = Object.values(feedSpec.columns ?? {});
          new appflow.CfnFlow(this, `Flow-${sport}-${system}-${feed}`, {
            flowName,
            description: `${sport} ${system} ${feed} into the raw zone. Replace the S3 source with your connector.`,
            kmsArn: key.keyArn,
            // On demand in the sample; set Scheduled (for example rate(1day)) for a nightly pull.
            triggerConfig: { triggerType: 'OnDemand' },
            sourceFlowConfig: {
              connectorType: 'S3',
              sourceConnectorProperties: {
                s3: {
                  bucketName: dataBucket.bucketName, bucketPrefix: `${CONNECTOR_PREFIX}/${sport}-${system}/${feed}`,
                  s3InputFormatConfig: { s3InputFileType: 'CSV' },
                },
              },
            },
            destinationFlowConfigList: [{
              connectorType: 'S3',
              destinationConnectorProperties: {
                s3: {
                  bucketName: dataBucket.bucketName, bucketPrefix: `${raw}/${sport}-${system}/appflow/${feed}`,
                  s3OutputFormatConfig: { fileType: 'CSV', aggregationConfig: { aggregationType: 'SingleFile' } },
                },
              },
            }],
            tasks: [
              { taskType: 'Filter', sourceFields: columns, connectorOperator: { s3: 'PROJECTION' } },
              ...columns.map((column) => ({
                taskType: 'Map', sourceFields: [column], destinationField: column,
                connectorOperator: { s3: 'NO_OP' }, taskProperties: [{ key: 'DESTINATION_DATA_TYPE', value: 'string' }],
              })),
            ],
          });
          this.flows[`${sport}-${system}-${feed}`] = flowName;
        }
      }
    }

    // ------------------------------------------------------------ stream path
    const streamSystems = Object.entries(sources.systems).filter(([, s]) => s.landing === 'stream');
    if (streamSystems.length) {
      const firehoseRole = new iam.Role(this, 'FirehoseRole', {
        assumedBy: new iam.ServicePrincipal('firehose.amazonaws.com', { conditions: { StringEquals: { 'aws:SourceAccount': config.account } } }),
        description: 'Writes streamed source events to the raw zone',
      });
      firehoseRole.addToPolicy(new iam.PolicyStatement({
        actions: ['s3:PutObject', 's3:GetObject', 's3:AbortMultipartUpload', 's3:ListMultipartUploadParts'],
        resources: [objects(raw), objects(`${raw}-errors`)],
      }));
      firehoseRole.addToPolicy(new iam.PolicyStatement({
        actions: ['s3:ListBucket', 's3:GetBucketLocation', 's3:ListBucketMultipartUploads'], resources: [dataBucket.bucketArn],
      }));
      firehoseRole.addToPolicy(new iam.PolicyStatement({ actions: ['kms:Encrypt', 'kms:Decrypt', 'kms:GenerateDataKey'], resources: [key.keyArn] }));
      const firehoseLogs = new logs.LogGroup(this, 'FirehoseLogs', {
        logGroupName: `/aws/kinesisfirehose/${name}`, retention: logs.RetentionDays.ONE_MONTH,
        encryptionKey: key, removalPolicy: RemovalPolicy.DESTROY,
      });
      const firehoseLogStream = new logs.LogStream(this, 'FirehoseLogStream', { logGroup: firehoseLogs, logStreamName: 'S3Delivery' });
      firehoseLogs.grantWrite(firehoseRole);

      const schedulerRole = new iam.Role(this, 'SchedulerRole', {
        assumedBy: new iam.ServicePrincipal('scheduler.amazonaws.com', { conditions: { StringEquals: { 'aws:SourceAccount': config.account } } }),
        description: 'Starts the nightly close of each streamed feed',
      });
      machine.grantStartExecution(schedulerRole);

      for (const sport of props.sports) {
        for (const [system, spec] of streamSystems) {
          for (const feed of Object.keys(spec.feeds)) {
            const source = `${sport}-${system}`;
            const streamName = `${name}-${source}-${feed}`;
            const stream = new firehose.CfnDeliveryStream(this, `Stream-${source}-${feed}`, {
              deliveryStreamName: streamName,
              deliveryStreamType: 'DirectPut',
              deliveryStreamEncryptionConfigurationInput: { keyType: 'AWS_OWNED_CMK' },
              extendedS3DestinationConfiguration: {
                bucketArn: dataBucket.bucketArn,
                roleArn: firehoseRole.roleArn,
                // nosemgrep: javascript.lang.correctness.missing-template-string-indicator.missing-template-string-indicator -- !{...} is Firehose's own prefix expression
                prefix: `${raw}/${source}/stream/${feed}/!{timestamp:yyyyMMdd}/`,
                // nosemgrep: javascript.lang.correctness.missing-template-string-indicator.missing-template-string-indicator -- !{...} is Firehose's own prefix expression
                errorOutputPrefix: `${raw}-errors/${source}/!{firehose:error-output-type}/!{timestamp:yyyyMMdd}/`,
                bufferingHints: { intervalInSeconds: 60, sizeInMBs: 5 },
                compressionFormat: 'UNCOMPRESSED',
                encryptionConfiguration: { kmsEncryptionConfig: { awskmsKeyArn: key.keyArn } },
                // One JSON object per line, so Transform reads JSON Lines. No Lambda processor.
                processingConfiguration: { enabled: true, processors: [{ type: 'AppendDelimiterToRecord', parameters: [] }] },
                cloudWatchLoggingOptions: { enabled: true, logGroupName: firehoseLogs.logGroupName, logStreamName: firehoseLogStream.logStreamName },
              },
            });
            stream.node.addDependency(firehoseRole);
            this.streams[`${source}-${feed}`] = streamName;
            new scheduler.CfnSchedule(this, `Close-${source}-${feed}`, {
              name: `${name}-${source}-${feed}-close`,
              description: `Closes yesterday's ${source} ${feed} folder and runs Transform`,
              scheduleExpression: 'cron(30 0 * * ? *)',
              scheduleExpressionTimezone: 'UTC',
              flexibleTimeWindow: { mode: 'OFF' },
              target: { arn: machine.stateMachineArn, roleArn: schedulerRole.roleArn, input: JSON.stringify({ source, feed }) },
            });
          }
        }
      }
    }

    new CfnOutput(stack, 'IngestTransformArn', { value: machine.stateMachineArn });
    new CfnOutput(stack, 'IngestRawPrefix', { value: `s3://${dataBucket.bucketName}/${raw}/` });
    new CfnOutput(stack, 'IngestStreams', { value: JSON.stringify(this.streams) });
    new CfnOutput(stack, 'IngestFlows', { value: JSON.stringify(this.flows) });
  }
}
