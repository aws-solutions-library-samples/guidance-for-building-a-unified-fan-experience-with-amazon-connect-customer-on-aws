// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as fs from 'node:fs';
import * as path from 'node:path';
import { AssetHashType, CfnOutput, CfnResource, CustomResource, Duration, RemovalPolicy, Stack } from 'aws-cdk-lib';
import * as customerprofiles from 'aws-cdk-lib/aws-customerprofiles';
import * as dynamodb from 'aws-cdk-lib/aws-dynamodb';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as kms from 'aws-cdk-lib/aws-kms';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as pinpoint from 'aws-cdk-lib/aws-pinpoint';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as sfn from 'aws-cdk-lib/aws-stepfunctions';
import * as tasks from 'aws-cdk-lib/aws-stepfunctions-tasks';
import * as cr from 'aws-cdk-lib/custom-resources';
import { Construct } from 'constructs';
import { Fan360Config } from './config';
import { acknowledge } from './nag';
import { Sport, loadPack, pushCandidates } from './sports';

export interface PushChannelProps {
  readonly config: Fan360Config;
  readonly key: kms.IKey;
  readonly dataBucket: s3.IBucket;
  readonly domainName: string;
  readonly sports: readonly Sport[];
  /** Create schema and recommender after generated data has established the standard tables. */
  readonly createPredictiveModel: boolean;
  /**
   * Create the item catalog. Default true. A domain allows one domain object type, so moving
   * from one catalog to another takes one deployment with this off, then one with it on.
   */
  readonly createItemCatalog?: boolean;
  /** Push run limits. The defaults keep a sample deployment bounded; see docs/SCALING.md. */
  readonly limits?: Partial<PushLimits>;
}

/** How far one push run may go. Each is set at deploy time, never by the caller. */
export interface PushLimits {
  /** Fans in one run's snapshot; a larger snapshot fails the run before any fan is read. */
  readonly maxFans: number;
  /** Worker invocations at once. Customer Profiles rates set the useful maximum (about 20). */
  readonly concurrency: number;
  /** Fans per worker invocation. */
  readonly batchSize: number;
}

/**
 * Reads JSON Lines snapshot files, granting GetObject on the given prefixes only. CDK's own reader
 * grants the whole bucket when the key comes from state input, which would include the source data.
 */
export class ScopedJsonLItemReader implements sfn.IItemReader {
  private readonly inner: sfn.S3JsonLItemReader;
  public constructor(private readonly props: { bucket: s3.IBucket; key: string; objectArns: string[] }) {
    this.inner = new sfn.S3JsonLItemReader({ bucket: props.bucket, key: props.key });
  }
  public get bucket() { return this.inner.bucket; }
  public get resource() { return this.inner.resource; }
  public render(queryLanguage?: sfn.QueryLanguage) { return this.inner.render(queryLanguage); }
  public validateItemReader() { return this.inner.validateItemReader(); }
  public providePolicyStatements() {
    return [new iam.PolicyStatement({ actions: ['s3:GetObject'], resources: this.props.objectArns })];
  }
}

export const DEFAULT_PUSH_LIMITS: PushLimits = { maxFans: 100, concurrency: 5, batchSize: 25 };

/** Validates push limits from CDK context or props, so a typo cannot open the lane. */
export function pushLimits(input: Partial<Record<keyof PushLimits, unknown>> = {}): PushLimits {
  const bounds: Record<keyof PushLimits, [number, number]> = {
    maxFans: [1, 10_000_000], concurrency: [1, 1000], batchSize: [1, 1000],
  };
  const out = { ...DEFAULT_PUSH_LIMITS };
  for (const name of Object.keys(bounds) as (keyof PushLimits)[]) {
    const raw = input[name];
    if (raw === undefined || raw === null || raw === '') continue;
    const value = Number(raw);
    const [min, max] = bounds[name];
    if (!Number.isInteger(value) || value < min || value > max) {
      throw new Error(`Push limit ${name} must be a whole number from ${min} to ${max}, not ${String(raw)}`);
    }
    out[name] = value;
  }
  return out;
}

/** S3 prefix where a sport's push send segment is exported. */
export const snapshotPrefix = (sport: Sport) => `segment-snapshots/${sport}-${loadPack(sport).journeys.push.slug}`;

/** What the worker needs per sport, written into its deployment package. */
export function pushJourneyConfig(sports: readonly Sport[]) {
  return Object.fromEntries(sports.map((sport) => {
    const pack = loadPack(sport);
    const { push } = pack.journeys;
    return [sport, { title: push.title, bodyPrefix: push.bodyPrefix, candidates: pushCandidates(pack) }];
  }));
}

/**
 * The shared push lane and Predictive Insights model.
 *
 * - One item catalog and one recommender for the domain. Predictive Insights trains from the
 *   domain-wide Web Analytics and catalog tables, so per-sport recommenders would train on the
 *   same data. Each sport's push journey instead limits the recommender to its own candidates.
 * - One bounded Step Functions workflow and one worker for every sport. The worker reads the
 *   fan's sport and applies that sport's journey from the bundled journeys.json.
 *
 * The deployed lane is dry-run only. It records the decision and rendered message without
 * calling SendMessages.
 */
/**
 * The push worker code plus journeys.json, built from the sport packs at synth time. The asset
 * hash covers the output, so editing a pack redeploys the worker.
 */
export function pushWorkerCode(sports: readonly Sport[]): lambda.Code {
  const journeys = JSON.stringify(pushJourneyConfig(sports), null, 2);
  const source = path.join(__dirname, '..', '..', 'lambda', 'push-lane');
  return lambda.Code.fromAsset(source, {
    assetHashType: AssetHashType.OUTPUT,
    bundling: {
      image: lambda.Runtime.NODEJS_26_X.bundlingImage,
      local: {
        tryBundle(outputDir: string) {
          fs.copyFileSync(path.join(source, 'index.js'), path.join(outputDir, 'index.js'));
          fs.writeFileSync(path.join(outputDir, 'journeys.json'), journeys);
          return true;
        },
      },
    },
  });
}

export class PushChannel extends Construct {
  public readonly stateMachineArn: string;
  public readonly outboxTableName: string;
  /** Exposed so the console operator role can be scoped to exactly these resources. */
  public readonly stateMachine: sfn.StateMachine;
  public readonly outbox: dynamodb.Table;
  public readonly snapshotRole: iam.Role;
  public readonly pushApplicationArn: string;
  public readonly recommenderName = 'fan-next-best';
  public readonly limits: PushLimits;

  public constructor(scope: Construct, id: string, props: PushChannelProps) {
    super(scope, id);
    const { config, key, dataBucket } = props;
    const stack = Stack.of(this);
    const domainArn = stack.formatArn({ service: 'profile', resource: 'domains', resourceName: props.domainName });
    const tags = Object.entries(config.tags).map(([k, value]) => ({ key: k, value }));

    const devices = new customerprofiles.CfnObjectType(this, 'FanDeviceObjectType', {
      domainName: props.domainName,
      objectTypeName: 'FanDevice',
      description: 'Synthetic app device records; only an explicitly allowlisted real token can ever send',
      encryptionKey: key.keyArn,
      allowProfileCreation: false,
      fields: ['device_id', 'fan_id', 'platform', 'token', 'is_demo_device']
        .map((name) => ({ name, objectTypeField: { source: `_source.${name}`, contentType: 'STRING' } })),
      keys: [
        { name: 'device_id', objectTypeKeyList: [{ fieldNames: ['device_id'], standardIdentifiers: ['UNIQUE'] }] },
        { name: 'fan_id', objectTypeKeyList: [{ fieldNames: ['fan_id'], standardIdentifiers: ['PROFILE'] }] },
      ],
      tags,
    });

    // The AWS-owned mapping writes EventType, EventTimestamp and Item.Id to the standard
    // _webAnalytics object that Predictive Insights trains from. ProfileId is LOOKUP_ONLY,
    // so interaction ingestion cannot create inferred profiles.
    const interactions = new customerprofiles.CfnObjectType(this, 'FanInteractionObjectType', {
      domainName: props.domainName,
      objectTypeName: 'FanInteraction',
      templateId: 'WebAnalytics-Clickstream',
      description: 'Generated fan interactions mapped to the standard Web Analytics object',
      encryptionKey: key.keyArn,
      tags,
    });

    // Item catalog feature types are field-specific: Name accepts none, Category accepts
    // CATEGORICAL, and one custom attribute may be TEXTUAL.
    const withCatalog = props.createItemCatalog ?? true;
    const catalogFlowName = `${config.deploymentName}-item-catalog`;
    let recommender: CustomResource | undefined;
    if (withCatalog) {
      const catalog = new customerprofiles.CfnDomainObjectType(this, 'ItemCatalogObjectType', {
        domainName: props.domainName,
        objectTypeName: 'FanItemCatalog',
        description: 'Fictional fixtures, merchandise and experiences for every sport pack',
        encryptionKey: key.keyArn,
        fields: {
          item_id: { source: '_source.item_id', target: '_catalogItem.Id', contentType: 'STRING' },
          name: { source: '_source.name', target: '_catalogItem.Name', contentType: 'STRING' },
          category: { source: '_source.category', target: '_catalogItem.Category', contentType: 'STRING', featureType: 'CATEGORICAL' },
          sport: { source: '_source.sport', target: '_catalogItem.Attributes.sport', contentType: 'STRING' },
          club: { source: '_source.club', target: '_catalogItem.Attributes.club', contentType: 'STRING' },
          venue: { source: '_source.venue', target: '_catalogItem.Attributes.venue', contentType: 'STRING', featureType: 'TEXTUAL' },
        },
        tags,
      });
      const catalogColumns = ['item_id', 'category', 'name', 'sport', 'club', 'venue'];

      // The S3 connector rejects prefix-scoped access, so AppFlow reads
      // the bucket, limited to this account.
      dataBucket.addToResourcePolicy(new iam.PolicyStatement({
        principals: [new iam.ServicePrincipal('appflow.amazonaws.com')],
        actions: ['s3:ListBucket', 's3:GetObject'],
        resources: [dataBucket.bucketArn, dataBucket.arnForObjects('*')],
        conditions: { StringEquals: { 'aws:SourceAccount': config.account } },
      }));
      key.grantEncryptDecrypt(new iam.ServicePrincipal('appflow.amazonaws.com', {
        conditions: { StringEquals: { 'aws:SourceAccount': config.account } },
      }));
      const catalogIntegration = new customerprofiles.CfnIntegration(this, 'ItemCatalogIntegration', {
        domainName: props.domainName,
        objectTypeName: catalog.objectTypeName,
        scope: 'DOMAIN',
        flowDefinition: {
          flowName: catalogFlowName,
          description: 'On-demand import of the generated item catalog from the encrypted data bucket',
          kmsArn: key.keyArn,
          triggerConfig: { triggerType: 'OnDemand' },
          sourceFlowConfig: {
            connectorType: 'S3',
            sourceConnectorProperties: {
              s3: { bucketName: dataBucket.bucketName, bucketPrefix: 'predictive-insights/catalog' },
            },
          },
          tasks: [
            { taskType: 'Filter', sourceFields: catalogColumns, connectorOperator: { s3: 'PROJECTION' } },
            ...catalogColumns.map((column) => ({
              taskType: 'Map', sourceFields: [column], destinationField: column,
              connectorOperator: { s3: 'NO_OP' }, taskProperties: [],
            })),
          ],
        },
      });
      catalogIntegration.addResourceDependency(catalog);

      // RecommenderSchema reached CloudFormation after this CDK release, so use the registry
      // type directly. Customer Profiles refuses it until ingestion has created both standard
      // tables, hence the two-stage deployment.
      if (props.createPredictiveModel) {
        const schema = new CfnResource(this, 'RecommenderSchema', {
          type: 'AWS::CustomerProfiles::RecommenderSchema',
          properties: {
            DomainName: props.domainName,
            RecommenderSchemaName: 'fan-recommendations',
            Fields: {
              _webAnalytics: [
                { TargetFieldName: 'EventType', ContentType: 'STRING', FeatureType: 'CATEGORICAL' },
                { TargetFieldName: 'EventTimestamp', ContentType: 'NUMBER' },
                { TargetFieldName: 'Item.Id', ContentType: 'STRING', FeatureType: 'CATEGORICAL' },
              ],
              // Catalog fields inherit their types from the domain object type.
              _catalogItem: ['Id', 'Name', 'Category', 'Attributes.sport', 'Attributes.club', 'Attributes.venue']
                .map((TargetFieldName) => ({ TargetFieldName })),
            },
            Tags: tags.map(({ key: Key, value: Value }) => ({ Key, Value })),
          },
        });
        schema.addResourceDependency(interactions);
        schema.addResourceDependency(catalog);
        schema.addResourceDependency(catalogIntegration);

        recommender = this.recommender(config, key, props.domainName, schema, tags);
      }
    }

    // Customer Profiles assumes this role without source context, so trust conditions break
    // snapshot export. The role can write only the push journeys' prefixes.
    const prefixes = props.sports.map(snapshotPrefix);
    const snapshotRole = new iam.Role(this, 'SnapshotRole', {
      assumedBy: new iam.ServicePrincipal('profile.amazonaws.com'),
      description: 'Writes push send-segment snapshots to their encrypted S3 prefixes',
    });
    snapshotRole.addToPolicy(new iam.PolicyStatement({
      actions: ['s3:ListBucket'],
      resources: [dataBucket.bucketArn],
      conditions: { StringLike: { 's3:prefix': prefixes.map((p) => `${p}/*`) } },
    }));
    snapshotRole.addToPolicy(new iam.PolicyStatement({
      actions: ['s3:PutObject', 's3:GetObject'],
      resources: prefixes.map((p) => dataBucket.arnForObjects(`${p}/*`)),
    }));
    snapshotRole.addToPolicy(new iam.PolicyStatement({
      actions: ['kms:Encrypt', 'kms:Decrypt', 'kms:GenerateDataKey', 'kms:DescribeKey'],
      resources: [key.keyArn],
    }));

    // End User Messaging Push still uses the Pinpoint API namespace. No APNs or FCM
    // credentials are configured by default, and the worker's PUSH_ENABLED flag is false.
    const pushApp = new pinpoint.CfnApp(this, 'PushApplication', {
      name: `${config.deploymentName}-fan-push`,
      tags: Object.fromEntries(Object.entries(config.tags)),
    });
    pushApp.applyRemovalPolicy(RemovalPolicy.DESTROY);

    const outbox = new dynamodb.Table(this, 'PushOutbox', {
      tableName: `${config.deploymentName}-push-outbox`,
      partitionKey: { name: 'profile_id', type: dynamodb.AttributeType.STRING },
      sortKey: { name: 'execution_id', type: dynamodb.AttributeType.STRING },
      billingMode: dynamodb.BillingMode.PAY_PER_REQUEST,
      encryption: dynamodb.TableEncryption.CUSTOMER_MANAGED,
      encryptionKey: key,
      pointInTimeRecoverySpecification: { pointInTimeRecoveryEnabled: true },
      removalPolicy: RemovalPolicy.DESTROY,
    });
    this.outboxTableName = outbox.tableName;
    this.outbox = outbox;
    this.snapshotRole = snapshotRole;
    this.pushApplicationArn = pushApp.attrArn;

    const limits = pushLimits(props.limits);
    this.limits = limits;
    const workerName = `${config.deploymentName}-push-worker`;
    const workerRole = new iam.Role(this, 'PushWorkerRole', {
      assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'),
      description: 'Rechecks one fan and records or sends one push decision',
    });
    const workerLogs = new logs.LogGroup(this, 'PushWorkerLogs', {
      logGroupName: `/aws/lambda/${workerName}`,
      retention: logs.RetentionDays.ONE_MONTH,
      encryptionKey: key,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    workerLogs.grantWrite(workerRole);
    workerRole.addToPolicy(new iam.PolicyStatement({ actions: ['dynamodb:PutItem'], resources: [outbox.tableArn] }));
    workerRole.addToPolicy(new iam.PolicyStatement({
      actions: ['kms:Encrypt', 'kms:Decrypt', 'kms:GenerateDataKey', 'kms:DescribeKey'],
      resources: [key.keyArn],
    }));
    workerRole.addToPolicy(new iam.PolicyStatement({
      actions: ['profile:SearchProfiles', 'profile:ListProfileObjects', 'profile:GetProfileRecommendations'],
      resources: [domainArn, `${domainArn}/*`],
    }));
    workerRole.addToPolicy(new iam.PolicyStatement({ actions: ['mobiletargeting:SendMessages'], resources: [pushApp.attrArn] }));

    const worker = new lambda.Function(this, 'PushWorker', {
      functionName: workerName,
      runtime: lambda.Runtime.NODEJS_26_X,
      architecture: lambda.Architecture.ARM_64,
      handler: 'index.batchHandler',
      code: pushWorkerCode(props.sports),
      role: workerRole,
      memorySize: 256,
      timeout: Duration.minutes(5),
      reservedConcurrentExecutions: limits.concurrency,
      environmentEncryption: key,
      environment: {
        DOMAIN_NAME: props.domainName,
        DEVICE_OBJECT_TYPE: devices.objectTypeName,
        RECOMMENDER_NAME: this.recommenderName,
        PUSH_APPLICATION_ID: pushApp.ref,
        OUTBOX_TABLE_NAME: outbox.tableName,
        PUSH_ENABLED: 'false',
        ALLOWED_TOKEN_SHA256: '',
        BATCH_PARALLELISM: '5',
      },
      logGroup: workerLogs,
      description: 'Dry-run-by-default push decision worker for every sport pack',
    });
    worker.node.addDependency(devices);
    if (recommender) worker.node.addDependency(recommender);

    // Batched design: read the snapshot's own files from S3, so no profile ID passes through the
    // execution input (256 KiB), and decide fans in batches. docs/SCALING.md has the measurements.
    const readSummary = new tasks.CallAwsService(this, 'ReadSnapshotSummary', {
      service: 's3',
      action: 'getObject',
      parameters: { Bucket: dataBucket.bucketName, 'Key.$': '$.summaryKey' },
      iamResources: prefixes.map((p) => dataBucket.arnForObjects(`${p}/*`)),
      resultSelector: { 'parsed.$': 'States.StringToJson($.Body)' },
      resultPath: '$.summary',
    });
    const count = sfn.Pass.jsonata(this, 'CountFans', {
      outputs: {
        files: '{% $states.input.summary.parsed.files %}',
        count: '{% $sum($states.input.summary.parsed.files.engagementTargetCount) %}',
      },
    });
    const tooMany = new sfn.Fail(this, 'FanCapExceeded', {
      error: 'FanCapExceeded',
      cause: `The push lane accepts at most ${limits.maxFans} fans per run.`,
    });
    const decide = new tasks.LambdaInvoke(this, 'DecideAndRecordPushBatch', {
      lambdaFunction: worker,
      payloadResponseOnly: true,
    });
    const fanMap = new sfn.DistributedMap(this, 'FanBatchMap', {
      itemReader: new ScopedJsonLItemReader({
        bucket: dataBucket, key: sfn.JsonPath.stringAt('$.filePath'),
        objectArns: prefixes.map((p) => dataBucket.arnForObjects(`${p}/*`)),
      }),
      itemSelector: { 'profileId.$': '$$.Map.Item.Value.ProfileId' },
      itemBatcher: new sfn.ItemBatcher({
        maxItemsPerBatch: limits.batchSize,
        batchInput: { 'executionId.$': '$.executionId' },
      }),
      maxConcurrency: limits.concurrency,
      toleratedFailureCount: 0,
      mapExecutionType: sfn.StateMachineType.EXPRESS,
      resultPath: sfn.JsonPath.DISCARD,
    });
    fanMap.itemProcessor(decide);
    const eachFile = new sfn.DistributedMap(this, 'EachSnapshotFile', {
      itemsPath: '$.files',
      itemSelector: { 'filePath.$': '$$.Map.Item.Value.filePath', 'executionId.$': '$$.Execution.Id' },
      maxConcurrency: 1,
      toleratedFailureCount: 0,
      mapExecutionType: sfn.StateMachineType.STANDARD,
      resultPath: sfn.JsonPath.DISCARD,
    });
    eachFile.itemProcessor(fanMap);
    const check = sfn.Choice.jsonata(this, 'WithinFanCap')
      .when(sfn.Condition.jsonata(`{% $states.input.count > ${limits.maxFans} %}`), tooMany)
      .otherwise(eachFile.next(new sfn.Succeed(this, 'PushRunComplete')));

    const machineName = `${config.deploymentName}-push-lane`;
    const stateMachineLogs = new logs.LogGroup(this, 'PushStateMachineLogs', {
      logGroupName: `/aws/vendedlogs/states/${machineName}`,
      retention: logs.RetentionDays.ONE_MONTH,
      encryptionKey: key,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    const stateMachine = new sfn.StateMachine(this, 'PushStateMachine', {
      stateMachineName: machineName,
      definitionBody: sfn.DefinitionBody.fromChainable(readSummary.next(count).next(check)),
      stateMachineType: sfn.StateMachineType.STANDARD,
      timeout: Duration.hours(6),
      tracingEnabled: true,
      logs: { destination: stateMachineLogs, level: sfn.LogLevel.ERROR, includeExecutionData: false },
    });
    // The item reader reads each snapshot file, encrypted with the deployment key.
    stateMachine.addToRolePolicy(new iam.PolicyStatement({ actions: ['kms:Decrypt'], resources: [key.keyArn] }));
    this.stateMachineArn = stateMachine.stateMachineArn;
    this.stateMachine = stateMachine;
    acknowledge(stateMachine, 'AwsSolutions-IAM5[Resource::*]', 'Step Functions log delivery and X-Ray actions require wildcard resources; execution is still scoped to this state machine.');
    acknowledge(stateMachine, 'AwsSolutions-SF1', 'Only errors are logged and execution data is excluded so profile identifiers do not enter CloudWatch Logs.');

    new CfnOutput(stack, 'RecommenderName', { value: this.recommenderName });
    if (withCatalog) new CfnOutput(stack, 'ItemCatalogFlowName', { value: catalogFlowName });
    new CfnOutput(stack, 'PushSnapshotRoleArn', { value: snapshotRole.roleArn });
    new CfnOutput(stack, 'PushApplicationId', { value: pushApp.ref });
    new CfnOutput(stack, 'PushOutboxTableName', { value: outbox.tableName });
    new CfnOutput(stack, 'PushStateMachineArn', { value: stateMachine.stateMachineArn });
    new CfnOutput(stack, 'PushLimits', { value: JSON.stringify(limits) });
  }

  /**
   * The recommender, created by a custom resource that returns as soon as Customer Profiles
   * accepts it. AWS::CustomerProfiles::Recommender waits for training to finish, which can
   * take over an hour and time out the stack; `npm run predictive -- train` waits instead.
   */
  private recommender(config: Fan360Config, key: kms.IKey, domainName: string, schema: CfnResource,
    tags: { key: string; value: string }[]): CustomResource {
    const stack = Stack.of(this);
    const domainArn = stack.formatArn({ service: 'profile', resource: 'domains', resourceName: domainName });
    const logGroup = new logs.LogGroup(this, 'RecommenderHandlerLogs', {
      logGroupName: `/aws/lambda/${config.deploymentName}-recommender`,
      retention: logs.RetentionDays.ONE_MONTH,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    const role = new iam.Role(this, 'RecommenderHandlerRole', {
      assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'),
      description: 'Creates and deletes this deployment\'s Predictive Insights recommender',
    });
    logGroup.grantWrite(role);
    role.addToPolicy(new iam.PolicyStatement({
      actions: ['profile:CreateRecommender', 'profile:GetRecommender', 'profile:UpdateRecommender',
        'profile:DeleteRecommender', 'profile:TagResource'],
      resources: [domainArn, `${domainArn}/*`],
    }));
    role.addToPolicy(new iam.PolicyStatement({
      actions: ['kms:Decrypt', 'kms:GenerateDataKey', 'kms:DescribeKey'],
      resources: [key.keyArn],
    }));
    const fn = new lambda.Function(this, 'RecommenderHandler', {
      functionName: `${config.deploymentName}-recommender`,
      runtime: lambda.Runtime.NODEJS_26_X,
      architecture: lambda.Architecture.ARM_64,
      handler: 'index.handler',
      code: lambda.Code.fromAsset(path.join(__dirname, '..', '..', 'lambda', 'recommender')),
      role,
      timeout: Duration.minutes(1),
      logGroup,
      description: 'Creates the Predictive Insights recommender without waiting for training',
    });
    const waitRole = new iam.Role(this, 'RecommenderDeletedCheckRole', {
      assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'),
      description: 'Reads whether this deployment\'s Predictive Insights recommender has been deleted',
    });
    logGroup.grantWrite(waitRole);
    waitRole.addToPolicy(new iam.PolicyStatement({
      actions: ['profile:GetRecommender'], resources: [domainArn, `${domainArn}/*`],
    }));
    waitRole.addToPolicy(new iam.PolicyStatement({
      actions: ['kms:Decrypt', 'kms:DescribeKey'], resources: [key.keyArn],
    }));
    const deleteWait = new lambda.Function(this, 'RecommenderDeletedCheck', {
      functionName: `${config.deploymentName}-recommender-check`,
      runtime: lambda.Runtime.NODEJS_26_X,
      architecture: lambda.Architecture.ARM_64,
      handler: 'index.isComplete',
      code: lambda.Code.fromAsset(path.join(__dirname, '..', '..', 'lambda', 'recommender')),
      role: waitRole,
      timeout: Duration.seconds(30),
      logGroup,
      description: 'Waits until a deleted Predictive Insights recommender has gone',
    });
    // Deleting a recommender took about 20 minutes, and the catalog cannot go before it.
    const provider = new cr.Provider(this, 'RecommenderProvider', {
      onEventHandler: fn, isCompleteHandler: deleteWait,
      queryInterval: Duration.minutes(1), totalTimeout: Duration.hours(1),
    });
    acknowledge(provider, 'AwsSolutions-L1', 'CDK Provider framework pins its own runtime.');
    acknowledge(provider, 'AwsSolutions-SF1', 'Provider framework waiter carries no data; its handlers log to CloudWatch.');
    acknowledge(provider, 'AwsSolutions-SF2', 'Provider framework waiter; X-Ray adds nothing for a deploy-time poll.');
    // A new logical ID: CloudFormation cannot change the old AWS::CustomerProfiles::Recommender's type.
    const resource = new CustomResource(this, 'RecommenderNoWait', {
      serviceToken: provider.serviceToken,
      properties: {
        DomainName: domainName,
        RecommenderName: this.recommenderName,
        RecommenderRecipeName: 'recommended-for-you',
        Description: 'Ranks fictional fixtures, merchandise and experiences for each fan from generated interactions',
        RecommenderConfig: JSON.stringify({
          EventsConfig: { EventParametersList: ['view', 'purchase', 'attend'].map((EventType) => ({ EventType })) },
        }),
        Tags: JSON.stringify(Object.fromEntries(tags.map(({ key: k, value }) => [k, value]))),
      },
    });
    resource.node.addDependency(schema);
    new CfnOutput(stack, 'RecommenderArn', { value: `${domainArn}/recommenders/${this.recommenderName}` });
    return resource;
  }
}
