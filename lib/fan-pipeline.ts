// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as fs from 'node:fs';
import * as path from 'node:path';
import { ArnFormat, AssetHashType, CfnOutput, Duration, RemovalPolicy, Stack } from 'aws-cdk-lib';
import * as events from 'aws-cdk-lib/aws-events';
import * as targets from 'aws-cdk-lib/aws-events-targets';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as kms from 'aws-cdk-lib/aws-kms';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as sqs from 'aws-cdk-lib/aws-sqs';
import * as sources from 'aws-cdk-lib/aws-lambda-event-sources';
import * as sfn from 'aws-cdk-lib/aws-stepfunctions';
import * as tasks from 'aws-cdk-lib/aws-stepfunctions-tasks';
import { Construct } from 'constructs';
import { Fan360Config } from './config';
import { acknowledge } from './nag';
import { ScopedJsonLItemReader } from './push-channel';

/**
 * Where source systems deliver. Each writes pipeline/input/<sport>/<batch>/<system>/ with its
 * manifest.json last; the batch runs once every expected system has delivered.
 */
export const PIPELINE_INPUT_PREFIX = 'pipeline/input';
/** The deployment's demo fans per sport: configuration, not a source system's export. */
export const PIPELINE_CONFIG_PREFIX = 'pipeline/config';
/** Every prefix the pipeline writes. None is under the input prefix, so a run cannot start itself. */
export const PIPELINE_WRITE_PREFIXES = ['pipeline/work', 'pipeline/state', 'pipeline/runs', 'entity-resolution/input'];

/** Pipeline limits, set at deploy time. */
export interface PipelineLimits {
  /** Customer Profiles writer invocations at once. Each writes about 25 objects per second. */
  readonly concurrency: number;
  /** Objects per writer invocation. */
  readonly batchSize: number;
  /** A run fails before loading if it would remove more than this many existing fans... */
  readonly maxStale: number;
  /** ...or more than this fraction of the run's fans, whichever is larger. */
  readonly maxStaleFraction: number;
}

export const DEFAULT_PIPELINE_LIMITS: PipelineLimits = { concurrency: 4, batchSize: 100, maxStale: 25, maxStaleFraction: 0.05 };

export function pipelineLimits(input: Partial<Record<keyof PipelineLimits, unknown>> = {}): PipelineLimits {
  const bounds: Record<keyof PipelineLimits, [number, number, boolean]> = {
    concurrency: [1, 40, true], batchSize: [1, 500, true], maxStale: [0, 1_000_000, true], maxStaleFraction: [0, 1, false],
  };
  const out = { ...DEFAULT_PIPELINE_LIMITS };
  for (const name of Object.keys(bounds) as (keyof PipelineLimits)[]) {
    const raw = input[name];
    if (raw === undefined || raw === null || raw === '') continue;
    const value = Number(raw);
    const [min, max, integer] = bounds[name];
    if (Number.isNaN(value) || value < min || value > max || (integer && !Number.isInteger(value))) {
      throw new Error(`Pipeline limit ${name} must be from ${min} to ${max}, not ${String(raw)}`);
    }
    out[name] = value;
  }
  return out;
}

/**
 * The fan pipeline's Python package: handlers plus the shared modules and contracts, copied at
 * synth time so the Lambda functions and the local scripts build fans the same way.
 */
export function pipelineCode(): lambda.Code {
  const source = path.join(__dirname, '..', '..');
  return lambda.Code.fromAsset(path.join(source, 'lambda', 'fan-pipeline'), {
    assetHashType: AssetHashType.OUTPUT,
    bundling: {
      image: lambda.Runtime.PYTHON_3_15.bundlingImage,
      local: {
        tryBundle(outputDir: string) {
          fs.copyFileSync(path.join(source, 'lambda', 'fan-pipeline', 'index.py'), path.join(outputDir, 'index.py'));
          for (const module of ['contract.py', 'fanbuild.py', 'rawmap.py']) {
            fs.copyFileSync(path.join(source, 'scripts', module), path.join(outputDir, module));
          }
          fs.copyFileSync(path.join(source, 'config', 'identity.json'), path.join(outputDir, 'identity.json'));
          fs.copyFileSync(path.join(source, 'config', 'sources.json'), path.join(outputDir, 'sources.json'));
          return true;
        },
      },
    },
  });
}

const EMAIL = /^[^@\s+]+@[^@\s]+\.[^@\s]+$/;

export interface FanPipelineProps {
  readonly config: Fan360Config;
  readonly key: kms.IKey;
  readonly dataBucket: s3.IBucket;
  readonly sports: readonly string[];
  readonly workflowNames: Record<string, string>;
  /** Source systems that must deliver before a batch runs. Default: every system in config/identity.json. */
  readonly systems: readonly string[];
  /** The deployer's address: demo fans in each drop's heroes.json get plus-addressed variants. */
  readonly demoRecipient?: string;
  readonly limits?: Partial<PipelineLimits>;
}

/**
 * Event-driven identity and load. A source export lands under pipeline/input/<sport>/<batch>/
 * and its manifest.json, written last, emits an S3 Object Created event. An EventBridge rule
 * starts a Step Functions workflow that validates and standardises the drop, runs the sport's
 * Entity Resolution matching job (polled by the workflow, never by a Lambda), builds profile
 * objects with stable fan_ids, writes them to Customer Profiles through bounded Distributed
 * Maps, removes fans that no longer exist (capped), and only then promotes the new crosswalk.
 */
export class FanPipeline extends Construct {
  public readonly stateMachine: sfn.StateMachine;
  public readonly limits: PipelineLimits;

  public constructor(scope: Construct, id: string, props: FanPipelineProps) {
    super(scope, id);
    const stack = Stack.of(this);
    const { config, key, dataBucket } = props;
    const limits = pipelineLimits(props.limits);
    this.limits = limits;
    const recipient = props.demoRecipient ?? '';
    if (recipient && !EMAIL.test(recipient)) throw new Error('demoRecipient must be a plain email address without a +');
    const domainArn = stack.formatArn({ service: 'profile', resource: 'domains', resourceName: config.customerProfilesDomainName });
    const name = `${config.deploymentName}-pipeline`;

    const code = pipelineCode();
    const environment = {
      DATA_BUCKET: dataBucket.bucketName,
      DEPLOYMENT_NAME: config.deploymentName,
      DOMAIN_NAME: config.customerProfilesDomainName,
      SPORTS: props.sports.join(','),
      SYSTEMS: props.systems.join(','),
      DEMO_RECIPIENT: recipient,
      MAX_STALE: String(limits.maxStale),
      MAX_STALE_FRACTION: String(limits.maxStaleFraction),
    };
    const objects = (prefix: string) => dataBucket.arnForObjects(`${prefix}/*`);

    const fn = (fid: string, handler: string, description: string, memoryMb: number, timeout: Duration,
      grants: iam.PolicyStatement[], reserved?: number) => {
      const functionName = `${name}-${fid.toLowerCase()}`;
      const role = new iam.Role(this, `${fid}Role`, { assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'), description });
      const logGroup = new logs.LogGroup(this, `${fid}Logs`, {
        logGroupName: `/aws/lambda/${functionName}`, retention: logs.RetentionDays.ONE_MONTH,
        encryptionKey: key, removalPolicy: RemovalPolicy.DESTROY,
      });
      logGroup.grantWrite(role);
      for (const g of grants) role.addToPolicy(g);
      role.addToPolicy(new iam.PolicyStatement({ actions: ['kms:Decrypt', 'kms:Encrypt', 'kms:GenerateDataKey'], resources: [key.keyArn] }));
      return new lambda.Function(this, fid, {
        functionName, runtime: lambda.Runtime.PYTHON_3_15, architecture: lambda.Architecture.ARM_64,
        handler: `index.${handler}`, code, role, memorySize: memoryMb, timeout, environment,
        environmentEncryption: key, logGroup, description, reservedConcurrentExecutions: reserved,
      });
    };
    const read = (...prefixes: string[]) => new iam.PolicyStatement({ actions: ['s3:GetObject'], resources: prefixes.map(objects) });
    const write = (...prefixes: string[]) => new iam.PolicyStatement({ actions: ['s3:PutObject'], resources: prefixes.map(objects) });
    const list = (...prefixes: string[]) => new iam.PolicyStatement({
      actions: ['s3:ListBucket'], resources: [dataBucket.bucketArn],
      conditions: { StringLike: { 's3:prefix': prefixes.map((p) => `${p}/*`) } },
    });

    const prepare = fn('Prepare', 'prepare', 'Applies each source system export (snapshot or delta) to its state and writes the Entity Resolution input', 1024,
      Duration.minutes(5), [read(PIPELINE_INPUT_PREFIX, 'pipeline/state', 'pipeline/erasure'), write('pipeline/work', 'entity-resolution/input'),
        list(PIPELINE_INPUT_PREFIX, 'pipeline/state', 'pipeline/erasure')], 5);
    const build = fn('Build', 'build', 'Builds profile objects with stable fan_ids from the match output', 3008, Duration.minutes(15),
      [read('pipeline/work', PIPELINE_CONFIG_PREFIX, 'entity-resolution/output', 'pipeline/state'), write('pipeline/work'),
        list('pipeline/work', PIPELINE_CONFIG_PREFIX, 'entity-resolution/output', 'pipeline/state')], 5);
    const writer = fn('Writer', 'put', 'Writes one batch of fan objects to Customer Profiles', 256, Duration.minutes(5), [
      new iam.PolicyStatement({ actions: ['profile:PutProfileObject', 'profile:SearchProfiles'], resources: [domainArn, `${domainArn}/*`] }),
    ], limits.concurrency);
    const finalise = fn('Finalise', 'finalise', 'Removes fans that no longer exist (capped) and promotes the crosswalk', 256,
      Duration.minutes(15), [read('pipeline/work'), write('pipeline/state', 'pipeline/runs'), list('pipeline/work', 'pipeline/state'),
        new iam.PolicyStatement({ actions: ['profile:SearchProfiles', 'profile:DeleteProfile'], resources: [domainArn, `${domainArn}/*`] })], 5);

    // ------------------------------------------------------------ workflow
    const workflowArns = props.sports.map((s) => stack.formatArn({ service: 'entityresolution', resource: 'matchingworkflow', resourceName: props.workflowNames[s] }));
    const fail = (fid: string, cause: string) => new sfn.Fail(this, fid, { error: fid, cause });
    const prepareStep = new tasks.LambdaInvoke(this, 'ValidateAndStandardise', {
      lambdaFunction: prepare, payloadResponseOnly: true, resultPath: '$.run',
      payload: sfn.TaskInput.fromObject({ 'sport.$': '$.sport', 'batch.$': '$.batch' }),
    });
    const startJob = new tasks.CallAwsService(this, 'StartMatchingJob', {
      service: 'entityresolution', action: 'startMatchingJob', iamResources: workflowArns,
      parameters: { 'WorkflowName.$': '$.run.workflowName' },
      resultSelector: { 'jobId.$': '$.JobId' }, resultPath: '$.job',
    });
    // Entity Resolution runs one matching job per account at a time (default quota), so drops for
    // different sports queue here: wait and retry for up to about four hours, never in a Lambda.
    startJob.addRetry({
      errors: ['EntityResolution.ExceedsLimitException', 'EntityResolution.ThrottlingException', 'EntityResolution.ConflictException'],
      interval: Duration.minutes(2), backoffRate: 1.5, maxDelay: Duration.minutes(15), maxAttempts: 20,
      jitterStrategy: sfn.JitterType.FULL,
    });
    const initPolls = new sfn.Pass(this, 'StartPolling', { result: sfn.Result.fromObject({ count: 0 }), resultPath: '$.polls' });
    const wait = new sfn.Wait(this, 'WaitForMatching', { time: sfn.WaitTime.duration(Duration.seconds(30)) });
    const getJob = new tasks.CallAwsService(this, 'GetMatchingJob', {
      service: 'entityresolution', action: 'getMatchingJob', iamResources: workflowArns.map((a) => `${a}/*`).concat(workflowArns),
      iamAction: 'entityresolution:GetMatchingJob',
      parameters: { 'WorkflowName.$': '$.run.workflowName', 'JobId.$': '$.job.jobId' },
      resultSelector: { 'status.$': '$.Status' }, resultPath: '$.jobStatus',
    });
    const countPoll = new sfn.Pass(this, 'CountPoll', {
      parameters: { 'count.$': 'States.MathAdd($.polls.count, 1)' }, resultPath: '$.polls',
    });
    const buildStep = new tasks.LambdaInvoke(this, 'BuildProfiles', {
      lambdaFunction: build, payloadResponseOnly: true, resultPath: '$.built',
      payload: sfn.TaskInput.fromObject({ 'run.$': '$.run', 'jobId.$': '$.job.jobId' }),
    });
    const load = (fid: string, keyPath: string) => {
      const step = new tasks.LambdaInvoke(this, `${fid}Batch`, { lambdaFunction: writer, payloadResponseOnly: true });
      const map = new sfn.DistributedMap(this, fid, {
        itemReader: new ScopedJsonLItemReader({ bucket: dataBucket, key: sfn.JsonPath.stringAt(keyPath), objectArns: [objects('pipeline/work')] }),
        itemBatcher: new sfn.ItemBatcher({ maxItemsPerBatch: limits.batchSize }),
        maxConcurrency: limits.concurrency,
        toleratedFailureCount: 0,
        mapExecutionType: sfn.StateMachineType.EXPRESS,
        resultPath: sfn.JsonPath.DISCARD,
      });
      map.itemProcessor(step);
      return map;
    };
    const finaliseStep = new tasks.LambdaInvoke(this, 'RemoveStaleAndPromote', {
      lambdaFunction: finalise, payloadResponseOnly: true, resultPath: '$.summary',
      payload: sfn.TaskInput.fromObject({ 'run.$': '$.run', 'built.$': '$.built' }),
    });
    // Profiles first, so every preference, device and interaction finds its fan.
    const loadAll = buildStep
      .next(load('WriteProfiles', '$.built.profilesKey'))
      .next(load('WriteObjects', '$.built.objectsKey'))
      .next(finaliseStep)
      .next(new sfn.Succeed(this, 'PipelineComplete'));
    const poll = wait.next(getJob).next(new sfn.Choice(this, 'MatchingDone')
      .when(sfn.Condition.stringEquals('$.jobStatus.status', 'SUCCEEDED'), loadAll)
      .when(sfn.Condition.stringEquals('$.jobStatus.status', 'FAILED'), fail('MatchingFailed', 'The Entity Resolution job failed'))
      .when(sfn.Condition.numberGreaterThanEquals('$.polls.count', 240), fail('MatchingTimedOut', 'The matching job ran for more than two hours'))
      .otherwise(countPoll.next(wait)));
    const definition = prepareStep.next(startJob).next(initPolls).next(poll);

    const logGroup = new logs.LogGroup(this, 'Logs', {
      logGroupName: `/aws/vendedlogs/states/${name}`, retention: logs.RetentionDays.ONE_MONTH,
      encryptionKey: key, removalPolicy: RemovalPolicy.DESTROY,
    });
    const machine = new sfn.StateMachine(this, 'StateMachine', {
      stateMachineName: name,
      definitionBody: sfn.DefinitionBody.fromChainable(definition),
      stateMachineType: sfn.StateMachineType.STANDARD,
      timeout: Duration.hours(6),
      tracingEnabled: true,
      logs: { destination: logGroup, level: sfn.LogLevel.ERROR, includeExecutionData: false },
    });
    // Decrypt reads the work files; StartMatchingJob also checks the caller can use the workflow's
    // output key (GenerateDataKey and Decrypt) before it starts the job.
    machine.addToRolePolicy(new iam.PolicyStatement({ actions: ['kms:Decrypt', 'kms:GenerateDataKey'], resources: [key.keyArn] }));
    acknowledge(machine, 'AwsSolutions-IAM5[Resource::*]', 'Step Functions log delivery and X-Ray actions require wildcard resources.');
    acknowledge(machine, 'AwsSolutions-SF1', 'Only errors are logged and execution data is excluded so fan data does not enter CloudWatch Logs.');
    this.stateMachine = machine;

    // ------------------------------------------------------------ erasure
    // The right to erasure, as a workflow: suppress the fan's records for every later run, wait until
    // no pipeline run of the sport is in flight (one already past its checks could load them again),
    // then delete the profile, the state rows and the push decisions. The request lives in S3, so the
    // fan's email never enters execution history.
    const outboxTable = `${config.deploymentName}-push-outbox`;
    const eraser = fn('Eraser', 'erase', 'Erases one fan: suppression, profile, state and push decisions', 1024, Duration.minutes(10), [
      read('pipeline/state', 'pipeline/erasure'), write('pipeline/state', 'pipeline/erasure'), list('pipeline/state', 'pipeline/erasure'),
      new iam.PolicyStatement({ actions: ['s3:DeleteObject'], resources: [objects('pipeline/erasure/requests')] }),
      new iam.PolicyStatement({ actions: ['profile:SearchProfiles', 'profile:DeleteProfile'], resources: [domainArn, `${domainArn}/*`] }),
      new iam.PolicyStatement({
        actions: ['dynamodb:Query', 'dynamodb:DeleteItem'],
        resources: [stack.formatArn({ service: 'dynamodb', resource: 'table', resourceName: outboxTable })],
      }),
    ], 1);
    eraser.addEnvironment('OUTBOX_TABLE', outboxTable);
    const suppress = tasks.LambdaInvoke.jsonata(this, 'SuppressRecords', {
      lambdaFunction: eraser,
      payload: sfn.TaskInput.fromObject({ requestId: '{% $states.input.requestId %}', step: 'suppress' }),
      outputs: '{% $merge([$states.input, {"suppressed": $states.result.Payload, "checks": 0}]) %}',
    });
    const inFlight = tasks.CallAwsService.jsonata(this, 'PipelineRunsInFlight', {
      service: 'sfn', action: 'listExecutions', iamAction: 'states:ListExecutions',
      iamResources: [stack.formatArn({ service: 'states', resource: 'stateMachine', resourceName: name, arnFormat: ArnFormat.COLON_RESOURCE_NAME })],
      parameters: {
        StateMachineArn: stack.formatArn({ service: 'states', resource: 'stateMachine', resourceName: name, arnFormat: ArnFormat.COLON_RESOURCE_NAME }),
        StatusFilter: 'RUNNING',
      },
      outputs: "{% $merge([$states.input, {'running': $count($filter($states.result.Executions, function($e) { $substring($e.Name, 0, $length($states.input.suppressed.sport) + 1) = $states.input.suppressed.sport & '-' })), 'checks': $states.input.checks + 1}]) %}",
    });
    const waitRun = new sfn.Wait(this, 'WaitForPipelineRun', { time: sfn.WaitTime.duration(Duration.minutes(1)) });
    const deleteFan = tasks.LambdaInvoke.jsonata(this, 'DeleteFan', {
      lambdaFunction: eraser,
      payload: sfn.TaskInput.fromObject({ requestId: '{% $states.input.requestId %}', step: 'delete' }),
      outputs: '{% $states.result.Payload %}',
    });
    const erasureDefinition = suppress.next(inFlight).next(sfn.Choice.jsonata(this, 'PipelineIdle')
      .when(sfn.Condition.jsonata('{% $states.input.running = 0 %}'), deleteFan.next(new sfn.Succeed(this, 'Erased')))
      .when(sfn.Condition.jsonata('{% $states.input.checks >= 360 %}'), new sfn.Fail(this, 'PipelineStillRunning', {
        error: 'PipelineStillRunning', cause: 'A pipeline run of the sport was in flight for six hours; the records are suppressed, rerun the request to delete them',
      }))
      .otherwise(waitRun.next(inFlight)));
    eraser.addToRolePolicy(new iam.PolicyStatement({ actions: ['s3:DeleteObject'], resources: [objects('pipeline/state/*/realtime-preferences')] }));
    const erasureName = `${config.deploymentName}-erasure`;
    const erasure = new sfn.StateMachine(this, 'Erasure', {
      stateMachineName: erasureName,
      definitionBody: sfn.DefinitionBody.fromChainable(erasureDefinition),
      stateMachineType: sfn.StateMachineType.STANDARD,
      timeout: Duration.hours(7),
      tracingEnabled: true,
      logs: {
        destination: new logs.LogGroup(this, 'ErasureLogs', {
          logGroupName: `/aws/vendedlogs/states/${erasureName}`, retention: logs.RetentionDays.ONE_MONTH,
          encryptionKey: key, removalPolicy: RemovalPolicy.DESTROY,
        }),
        level: sfn.LogLevel.ERROR, includeExecutionData: false,
      },
    });
    acknowledge(erasure, 'AwsSolutions-IAM5[Resource::*]', 'Step Functions log delivery and X-Ray actions require wildcard resources.');
    acknowledge(erasure, 'AwsSolutions-SF1', 'Only errors are logged and execution data is excluded.');
    new CfnOutput(stack, 'ErasureStateMachineArn', { value: erasure.stateMachineArn });

    // ------------------------------------------------------------ real-time preferences
    // The fast opt-out path. A preference centre puts a "Fan Preference Changed" event on this bus
    // (IAM-authorized PutEvents, nothing public). The event queues in SQS, and one function applies it
    // to Customer Profiles within seconds: the FanPreference object, the can_<channel>_<purpose>
    // attribute every segment filters on, and a per-fan record the nightly build merges, so an
    // export cut before the change cannot undo it. Failed changes retry, then wait in a
    // dead-letter queue: an opt-out is never dropped silently.
    const bus = new events.EventBus(this, 'PreferenceBus', { eventBusName: `${config.deploymentName}-preferences` });
    const dlq = new sqs.Queue(this, 'PreferenceDeadLetters', {
      queueName: `${config.deploymentName}-preference-dlq`, encryption: sqs.QueueEncryption.SQS_MANAGED,
      enforceSSL: true, retentionPeriod: Duration.days(14),
    });
    const queue = new sqs.Queue(this, 'PreferenceChanges', {
      queueName: `${config.deploymentName}-preference-changes`, encryption: sqs.QueueEncryption.SQS_MANAGED,
      enforceSSL: true, visibilityTimeout: Duration.minutes(2), retentionPeriod: Duration.days(4),
      deadLetterQueue: { queue: dlq, maxReceiveCount: 5 },
    });
    new events.Rule(this, 'PreferenceChanged', {
      ruleName: `${config.deploymentName}-preference-changed`, eventBus: bus,
      description: 'Queues each preference change for the real-time writer',
      eventPattern: { source: ['fan360.preference-centre'], detailType: ['Fan Preference Changed'] },
    }).addTarget(new targets.SqsQueue(queue, { retryAttempts: 8, maxEventAge: Duration.hours(2), deadLetterQueue: dlq }));
    const preferenceWriter = fn('Preferences', 'preference', 'Applies one preference change to Customer Profiles within seconds',
      256, Duration.minutes(1), [
        new iam.PolicyStatement({
          actions: ['profile:SearchProfiles', 'profile:ListProfileObjects', 'profile:PutProfileObject', 'profile:UpdateProfile'],
          resources: [domainArn, `${domainArn}/*`],
        }),
        read('pipeline/state'), write('pipeline/state/*/realtime-preferences'), list('pipeline/state'),
      ], 5);
    preferenceWriter.addEventSource(new sources.SqsEventSource(queue, { batchSize: 10, reportBatchItemFailures: true }));
    const preferenceCentre = new iam.ManagedPolicy(this, 'PreferenceCentrePolicy', {
      managedPolicyName: `${config.deploymentName}-preference-centre`,
      description: 'Attach to the preference centre: it may put Fan Preference Changed events on the preferences bus, nothing else',
      statements: [new iam.PolicyStatement({
        actions: ['events:PutEvents'], resources: [bus.eventBusArn],
        conditions: { StringEquals: { 'events:source': 'fan360.preference-centre', 'events:detail-type': 'Fan Preference Changed' } },
      })],
    });
    new CfnOutput(stack, 'PreferenceBusName', { value: bus.eventBusName });
    new CfnOutput(stack, 'PreferenceCentrePolicyArn', { value: preferenceCentre.managedPolicyArn });
    new CfnOutput(stack, 'PreferenceDeadLetterQueueUrl', { value: dlq.queueUrl });

    // ------------------------------------------------------------ gate
    // Every system's manifest event runs the gate. It lists the batch's manifests and starts the
    // pipeline only when all expected systems have delivered. The run is named after the sport, batch
    // and newest manifest time, so systems landing together start it once: a second start is refused.
    // No Lambda: the gate is S3 and Step Functions SDK calls, with JSONata for the checks.
    const systemsJson = JSON.stringify(props.systems);
    const sportsJson = JSON.stringify(props.sports);
    const parse = sfn.Pass.jsonata(this, 'ReadManifestKey', {
      assign: {
        sport: "{% $split($states.input.detail.object.key, '/')[2] %}",
        batch: "{% $split($states.input.detail.object.key, '/')[3] %}",
      },
      outputs: {
        key: '{% $states.input.detail.object.key %}',
        sport: "{% $split($states.input.detail.object.key, '/')[2] %}",
        batch: "{% $split($states.input.detail.object.key, '/')[3] %}",
        system: "{% $split($states.input.detail.object.key, '/')[4] %}",
        parts: "{% $count($split($states.input.detail.object.key, '/')) %}",
      },
    });
    const notOurs = new sfn.Succeed(this, 'NotADeliveryManifest');
    // A batch can be delivered again (a correction, or a rerun the same day). Only deliveries newer
    // than the batch's last completed run count, so a stale manifest from an earlier run cannot
    // complete a new batch on its own. The finalise step writes pipeline/runs/<sport>/<batch>.json.
    const lastRun = tasks.CallAwsService.jsonata(this, 'LastCompletedRun', {
      service: 's3', action: 'headObject', iamAction: 's3:GetObject', iamResources: [dataBucket.arnForObjects('pipeline/runs/*')],
      parameters: { Bucket: dataBucket.bucketName, Key: "{% 'pipeline/runs/' & $sport & '/' & $batch & '.json' %}" },
      assign: { lastRun: '{% $toMillis($states.result.LastModified) %}' },
    });
    const neverRun = sfn.Pass.jsonata(this, 'NoCompletedRun', { assign: { lastRun: '{% 0 %}' } });
    lastRun.addCatch(neverRun, { errors: ['S3.NoSuchKeyException', 'S3.NotFoundException', 'S3.S3Exception'] });
    const listDelivered = tasks.CallAwsService.jsonata(this, 'ListDeliveries', {
      service: 's3', action: 'listObjectsV2', iamAction: 's3:ListBucket', iamResources: [dataBucket.bucketArn],
      parameters: { Bucket: dataBucket.bucketName, Prefix: "{% 'pipeline/input/' & $sport & '/' & $batch & '/' %}" },
      outputs: {
        sport: '{% $sport %}',
        batch: '{% $batch %}',
        delivered: "{% [$distinct($map($filter($states.result.Contents, function($o) { $count($split($o.Key, '/')) = 6 and $split($o.Key, '/')[5] = 'manifest.json' and $toMillis($o.LastModified) > $lastRun }), function($o) { $split($o.Key, '/')[4] }))] %}",
        latest: "{% $string($max([0, $map($filter($states.result.Contents, function($o) { $count($split($o.Key, '/')) = 6 and $split($o.Key, '/')[5] = 'manifest.json' and $toMillis($o.LastModified) > $lastRun }), function($o) { $toMillis($o.LastModified) })])) %}",
      },
    });
    const waiting = new sfn.Succeed(this, 'WaitingForOtherSystems');
    const startPipeline = tasks.CallAwsService.jsonata(this, 'StartPipeline', {
      service: 'sfn', action: 'startExecution', iamAction: 'states:StartExecution', iamResources: [stack.formatArn({
        service: 'states', resource: 'stateMachine', resourceName: name, arnFormat: ArnFormat.COLON_RESOURCE_NAME,
      })],
      parameters: {
        StateMachineArn: stack.formatArn({ service: 'states', resource: 'stateMachine', resourceName: name, arnFormat: ArnFormat.COLON_RESOURCE_NAME }),
        // Named after the sport, batch and newest fresh manifest: deliveries landing together start
        // one run; a full re-delivery after that run completes starts another.
        Name: "{% $substring($states.input.sport & '-' & $states.input.batch & '-' & $states.input.latest, 0, 80) %}",
        Input: "{% $string({'sport': $states.input.sport, 'batch': $states.input.batch}) %}",
      },
    });
    const already = new sfn.Succeed(this, 'AlreadyStarted');
    startPipeline.addCatch(already, { errors: ['Sfn.ExecutionAlreadyExistsException'] });
    const gateDefinition = parse.next(sfn.Choice.jsonata(this, 'IsDeliveryManifest')
      .when(sfn.Condition.jsonata(`{% $states.input.parts = 6 and $split($states.input.key, '/')[5] = 'manifest.json' and $states.input.sport in ${sportsJson} and $states.input.system in ${systemsJson} and $length($states.input.batch) > 0 and $length($states.input.batch) <= 64 and $length($replace($states.input.batch, /[A-Za-z0-9_-]/, '')) = 0 %}`),
        lastRun.next(listDelivered))
      .otherwise(notOurs));
    neverRun.next(listDelivered);
    listDelivered.next(sfn.Choice.jsonata(this, 'AllSystemsDelivered')
          .when(sfn.Condition.jsonata(`{% $count(${systemsJson}[$ in $states.input.delivered]) = ${props.systems.length} %}`), startPipeline.next(new sfn.Succeed(this, 'PipelineStarted')))
          .otherwise(waiting));
    const gateName = `${name}-gate`;
    const gate = new sfn.StateMachine(this, 'Gate', {
      stateMachineName: gateName,
      definitionBody: sfn.DefinitionBody.fromChainable(gateDefinition),
      stateMachineType: sfn.StateMachineType.STANDARD,
      timeout: Duration.minutes(5),
      tracingEnabled: true,
      logs: {
        destination: new logs.LogGroup(this, 'GateLogs', {
          logGroupName: `/aws/vendedlogs/states/${gateName}`, retention: logs.RetentionDays.ONE_MONTH,
          encryptionKey: key, removalPolicy: RemovalPolicy.DESTROY,
        }),
        level: sfn.LogLevel.ERROR, includeExecutionData: false,
      },
    });
    acknowledge(gate, 'AwsSolutions-IAM5[Resource::*]', 'Step Functions log delivery and X-Ray actions require wildcard resources.');
    acknowledge(gate, 'AwsSolutions-SF1', 'Only errors are logged and execution data is excluded.');

    // ------------------------------------------------------------ trigger
    // Native S3 to EventBridge delivery. Only a system manifest under the input prefix matches, and
    // the pipeline never writes there.
    const rule = new events.Rule(this, 'DropArrived', {
      ruleName: `${name}-drop`,
      description: 'Runs the fan pipeline gate when a source system delivers a batch',
      eventPattern: {
        source: ['aws.s3'],
        detailType: ['Object Created'],
        detail: {
          bucket: { name: [dataBucket.bucketName] },
          object: { key: [{ wildcard: `${PIPELINE_INPUT_PREFIX}/*/*/*/manifest.json` }] },
        },
      },
    });
    rule.addTarget(new targets.SfnStateMachine(gate, { retryAttempts: 2, maxEventAge: Duration.hours(1) }));

    new CfnOutput(stack, 'PipelineGateArn', { value: gate.stateMachineArn });
    new CfnOutput(stack, 'PipelineStateMachineArn', { value: machine.stateMachineArn });
    new CfnOutput(stack, 'PipelineInputPrefix', { value: `s3://${dataBucket.bucketName}/${PIPELINE_INPUT_PREFIX}/SPORT/BATCH/SYSTEM/` });
  }
}
