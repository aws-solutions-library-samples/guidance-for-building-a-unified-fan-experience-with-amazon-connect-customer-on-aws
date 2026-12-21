// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { CfnOutput, Duration, RemovalPolicy, Stack, StackProps } from 'aws-cdk-lib';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as kms from 'aws-cdk-lib/aws-kms';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as sfn from 'aws-cdk-lib/aws-stepfunctions';
import * as tasks from 'aws-cdk-lib/aws-stepfunctions-tasks';
import { Construct } from 'constructs';
import { Fan360Config } from './config';
import { acknowledge } from './nag';
import { pushWorkerCode } from './push-channel';
import { Sport } from './sports';

export interface LoadTestStackProps extends StackProps {
  readonly config: Fan360Config;
  readonly key: kms.IKey;
  readonly dataBucket: s3.IBucket;
  readonly sports: readonly Sport[];
}

/** S3 prefix the load test reads its synthetic snapshots from and writes results to. */
export const LOAD_TEST_PREFIX = 'load-test';

/**
 * Opt-in push lane load test (`-c loadTest=true`). It measures how many fans per second the
 * push decision path handles against the real Customer Profiles domain, for two designs:
 *
 * - Baseline: the sample's current shape. Profile IDs travel in the execution input, one fan
 *   per Lambda invocation, Standard child workflows, five at a time.
 * - Batched: reads a segment snapshot's JSON Lines files from S3 with an ItemReader, batches
 *   fans, runs Express child workflows, and takes concurrency and batch size per run.
 *
 * It can never send. The worker runs with PUSH_ENABLED=false, its role has no End User
 * Messaging permission, and decisions go to this stack's own table. Destroy it after use.
 */
export class LoadTestStack extends Stack {
  public constructor(scope: Construct, id: string, props: LoadTestStackProps) {
    super(scope, id, props);
    const { config, key, dataBucket } = props;
    const name = `${config.deploymentName}-load`;
    const domainArn = this.formatArn({ service: 'profile', resource: 'domains', resourceName: config.customerProfilesDomainName });

    const decisions = new dynamodb.Table(this, 'Decisions', {
      tableName: `${name}-decisions`,
      partitionKey: { name: 'profile_id', type: dynamodb.AttributeType.STRING },
      sortKey: { name: 'execution_id', type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      encryption: dynamodb.TableEncryption.CUSTOMER_MANAGED,
      encryptionKey: key,
      pointInTimeRecoverySpecification: { pointInTimeRecoveryEnabled: true },
      removalPolicy: RemovalPolicy.DESTROY,
    });

    const workerName = `${name}-worker`;
    const role = new iam.Role(this, 'WorkerRole', {
      assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'),
      description: 'Load test push worker: reads profiles and records dry-run decisions; cannot send',
    });
    const workerLogs = new logs.LogGroup(this, 'WorkerLogs', {
      logGroupName: `/aws/lambda/${workerName}`,
      retention: logs.RetentionDays.ONE_WEEK,
      encryptionKey: key,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    workerLogs.grantWrite(role);
    role.addToPolicy(new iam.PolicyStatement({ actions: ['dynamodb:PutItem'], resources: [decisions.tableArn] }));
    role.addToPolicy(new iam.PolicyStatement({
      actions: ['kms:Encrypt', 'kms:Decrypt', 'kms:GenerateDataKey', 'kms:DescribeKey'],
      resources: [key.keyArn],
    }));
    role.addToPolicy(new iam.PolicyStatement({
      actions: ['profile:SearchProfiles', 'profile:ListProfileObjects', 'profile:GetProfileRecommendations'],
      resources: [domainArn, `${domainArn}/*`],
    }));

    const worker = new lambda.Function(this, 'Worker', {
      functionName: workerName,
      runtime: lambda.Runtime.NODEJS_26_X,
      architecture: lambda.Architecture.ARM_64,
      handler: 'index.handler',
      code: pushWorkerCode(props.sports),
      role,
      memorySize: 256,
      timeout: Duration.minutes(5),
      reservedConcurrentExecutions: 100,
      environmentEncryption: key,
      environment: {
        DOMAIN_NAME: config.customerProfilesDomainName,
        DEVICE_OBJECT_TYPE: 'FanDevice',
        RECOMMENDER_NAME: 'fan-next-best',
        PUSH_APPLICATION_ID: 'load-test-has-no-push-application',
        OUTBOX_TABLE_NAME: decisions.tableName,
        PUSH_ENABLED: 'false',
        ALLOWED_TOKEN_SHA256: '',
        BATCH_PARALLELISM: '5',
      },
      logGroup: workerLogs,
      description: 'Load test push worker (dry run only, no push permission)',
    });
    // The batched design calls the same code through its batch entry point.
    const batchLogs = new logs.LogGroup(this, 'BatchWorkerLogs', {
      logGroupName: `/aws/lambda/${workerName}-batch`,
      retention: logs.RetentionDays.ONE_WEEK,
      encryptionKey: key,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    batchLogs.grantWrite(role);
    const batchWorker = new lambda.Function(this, 'BatchWorker', {
      functionName: `${workerName}-batch`,
      runtime: lambda.Runtime.NODEJS_26_X,
      architecture: lambda.Architecture.ARM_64,
      handler: 'index.batchHandler',
      code: pushWorkerCode(props.sports),
      role,
      memorySize: 256,
      timeout: Duration.minutes(5),
      reservedConcurrentExecutions: 100,
      environmentEncryption: key,
      environment: {
        DOMAIN_NAME: config.customerProfilesDomainName,
        DEVICE_OBJECT_TYPE: 'FanDevice',
        RECOMMENDER_NAME: 'fan-next-best',
        PUSH_APPLICATION_ID: 'load-test-has-no-push-application',
        OUTBOX_TABLE_NAME: decisions.tableName,
        PUSH_ENABLED: 'false',
        ALLOWED_TOKEN_SHA256: '',
        BATCH_PARALLELISM: '5',
      },
      logGroup: batchLogs,
      description: 'Load test batched push worker (dry run only, no push permission)',
    });
    const machine = (id: string, definition: sfn.IChainable, extra?: (m: sfn.StateMachine) => void) => {
      const machineName = `${name}-${id.toLowerCase()}`;
      const m = new sfn.StateMachine(this, `${id}Machine`, {
        stateMachineName: machineName,
        definitionBody: sfn.DefinitionBody.fromChainable(definition),
        stateMachineType: sfn.StateMachineType.STANDARD,
        timeout: Duration.hours(2),
        tracingEnabled: true,
        logs: {
          destination: new logs.LogGroup(this, `${id}Logs`, {
            logGroupName: `/aws/vendedlogs/states/${machineName}`,
            retention: logs.RetentionDays.ONE_WEEK,
            encryptionKey: key,
            removalPolicy: RemovalPolicy.DESTROY,
          }),
          level: sfn.LogLevel.ERROR,
          includeExecutionData: false,
        },
      });
      acknowledge(m, 'AwsSolutions-IAM5[Resource::*]', 'Step Functions log delivery and X-Ray actions require wildcard resources.');
      acknowledge(m, 'AwsSolutions-SF1', 'Only errors are logged and execution data is excluded so profile identifiers do not enter CloudWatch Logs.');
      extra?.(m);
      new CfnOutput(this, `${id}StateMachineArn`, { value: m.stateMachineArn });
      return m;
    };

    // Baseline: the sample's current push lane without its 100-fan cap.
    const baselineMap = new sfn.DistributedMap(this, 'BaselineFanMap', {
      itemsPath: '$.profiles',
      maxConcurrency: 5,
      toleratedFailureCount: 0,
      mapExecutionType: sfn.StateMachineType.STANDARD,
      resultPath: sfn.JsonPath.DISCARD,
    });
    baselineMap.itemProcessor(new tasks.LambdaInvoke(this, 'BaselineDecide', {
      lambdaFunction: worker,
      payload: sfn.TaskInput.fromObject({ 'profileId.$': '$', 'executionId.$': '$$.Execution.Id' }),
      payloadResponseOnly: true,
    }));
    machine('Baseline', baselineMap);

    // Batched: snapshot summary -> one Distributed Map per JSON Lines file -> batches of fans.
    const snapshotResource = `${dataBucket.bucketArn}/${LOAD_TEST_PREFIX}/*`;
    const readSummary = new tasks.CallAwsService(this, 'ReadSnapshotSummary', {
      service: 's3',
      action: 'getObject',
      parameters: { Bucket: dataBucket.bucketName, 'Key.$': '$.summaryKey' },
      iamResources: [snapshotResource],
      resultSelector: { 'parsed.$': 'States.StringToJson($.Body)' },
      resultPath: '$.summary',
    });
    const decide = new tasks.LambdaInvoke(this, 'BatchedDecide', {
      lambdaFunction: batchWorker,
      payloadResponseOnly: true,
    });
    decide.addRetry({ errors: ['States.TaskFailed'], interval: Duration.seconds(2), backoffRate: 2, maxAttempts: 2 });
    const fanMap = new sfn.DistributedMap(this, 'BatchedFanMap', {
      itemReader: new sfn.S3JsonLItemReader({ bucket: dataBucket, key: sfn.JsonPath.stringAt('$.filePath') }),
      itemSelector: { 'profileId.$': '$$.Map.Item.Value.ProfileId' },
      itemBatcher: new sfn.ItemBatcher({
        maxItemsPerBatchPath: '$.batchSize',
        batchInput: { 'executionId.$': '$$.Execution.Id' },
      }),
      maxConcurrencyPath: '$.maxConcurrency',
      toleratedFailurePercentage: 0,
      mapExecutionType: sfn.StateMachineType.EXPRESS,
      // ResultWriterV2 needs an app-wide feature flag; V1 writes the same result files.
      resultWriter: new sfn.ResultWriter({ bucket: dataBucket, prefix: `${LOAD_TEST_PREFIX}/results` }),
    });
    fanMap.itemProcessor(decide);
    const perFile = new sfn.DistributedMap(this, 'EachSnapshotFile', {
      itemsPath: '$.summary.parsed.files',
      itemSelector: {
        'filePath.$': '$$.Map.Item.Value.filePath',
        'maxConcurrency.$': '$.maxConcurrency',
        'batchSize.$': '$.batchSize',
      },
      maxConcurrency: 1,
      toleratedFailureCount: 0,
      mapExecutionType: sfn.StateMachineType.STANDARD,
      resultPath: sfn.JsonPath.DISCARD,
    });
    perFile.itemProcessor(fanMap);
    machine('Batched', readSummary.next(perFile), (m) => {
      m.addToRolePolicy(new iam.PolicyStatement({ actions: ['s3:GetObject'], resources: [snapshotResource] }));
      m.addToRolePolicy(new iam.PolicyStatement({
        actions: ['s3:PutObject'], resources: [`${dataBucket.bucketArn}/${LOAD_TEST_PREFIX}/results/*`],
      }));
      m.addToRolePolicy(new iam.PolicyStatement({
        actions: ['kms:Decrypt', 'kms:Encrypt', 'kms:GenerateDataKey'], resources: [key.keyArn],
      }));
    });

    new CfnOutput(this, 'DecisionsTableName', { value: decisions.tableName });
    new CfnOutput(this, 'WorkerName', { value: worker.functionName });
    new CfnOutput(this, 'BatchWorkerName', { value: batchWorker.functionName });
  }
}
