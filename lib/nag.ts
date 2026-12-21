// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { Validations } from 'aws-cdk-lib';
import { IConstruct } from 'constructs';

/**
 * Records a reviewed exception to an AWS Solutions (cdk-nag) rule, with the reason it is
 * safe, so reviewers and the code read the same justification.
 */
export function acknowledge(construct: IConstruct, id: string, reason: string): void {
  Validations.of(construct).acknowledge({ id, reason });
}

/**
 * Reviewed AWS Solutions findings whose evidence is a resolved ARN, so they cannot be
 * acknowledged by exact ID on the construct. Each is [construct path, finding, reason].
 * `npm test` fails on any finding not listed here, and on any entry that no longer matches.
 */
export interface ReviewedFinding {
  readonly path: RegExp;
  readonly finding: RegExp;
  readonly reason: string;
}

const REVIEWED: ReadonlyArray<[RegExp, RegExp, string]> = [
  [/^Engagement\/(EnablementRole|EnablementCheckRole)\//, /^AwsSolutions-IAM5\[Resource::arn:aws:logs:[a-z0-9-]+:\d{12}:log-group:\/aws\/lambda\/[a-z0-9-]+-campaigns-\*:\*\]$/,
    'Streams in this deployment\'s two handler log groups only.'],
  [/^Engagement\/(EnablementRole|EnablementCheckRole)\//, /^AwsSolutions-IAM5\[Resource::arn:aws:iam::\d{12}:role\/aws-service-role\/\*\]$/,
    'Outbound campaigns may create its service-linked role during onboarding.'],
  [/^Engagement\/(EnablementRole|EnablementCheckRole)\//, /^AwsSolutions-IAM5\[Resource::arn:(aws|<AWS::Partition>):profile:[a-z0-9-]+:\d{12}:domains\/amazon-connect-[a-z0-9-]+-fans\/\*\]$/,
    'Object types and integrations inside this deployment\'s own Customer Profiles domain.'],
  [/^Engagement\/Push\/(RecommenderHandlerRole|RecommenderDeletedCheckRole)\//, /^AwsSolutions-IAM5\[Resource::arn:(aws|<AWS::Partition>):profile:[a-z0-9-]+:\d{12}:domains\/amazon-connect-[a-z0-9-]+-fans\/\*\]$/,
    'The recommender inside this deployment\'s own Customer Profiles domain.'],
  [/^Identity\/EntityResolutionRole\//, /^AwsSolutions-IAM5\[Resource::.+DataBucket.+\/entity-resolution\/(input|output)\/(cricket|rugby|football)\/\*\]$/,
    'Entity Resolution reads one sport\'s input prefix and writes its output prefix in this deployment\'s bucket.'],
  [/^Engagement\/Email\/SesAccessRole\//, /^AwsSolutions-IAM5\[Resource::arn:aws:connect:[a-z0-9-]+:\d{12}:instance\/\*\]$/,
    'Connect looks up one account-wide SES access role by fixed name; it may start email contacts on this account\'s instances in this Region only.'],
  [/^Engagement\/(EnablementProvider|Email\/DomainProvider|Push\/RecommenderProvider)\//, /^AwsSolutions-IAM4\[Policy::arn:<AWS::Partition>:iam::aws:policy\/service-role\/AWSLambdaBasicExecutionRole\]$/,
    'CDK Provider framework functions use the AWS managed basic execution role.'],
  [/^Engagement\/(EnablementProvider|Email\/DomainProvider|Push\/RecommenderProvider)\//, /^AwsSolutions-IAM5\[Resource::<(OnEvent|IsComplete|EmailDomainHandler|EmailDomainVerifiedCheck|PushRecommenderHandler|PushRecommenderDeletedCheck|(EnablementProvider|EmailDomainProvider|PushRecommenderProvider)framework[A-Za-z]+)[0-9A-F]{8}\.Arn>:\*\]$/,
    'CDK Provider framework invokes only its own handlers and their versions.'],
  [/^Engagement\/Push\/PushWorkerRole\//, /^AwsSolutions-IAM5\[Resource::arn:(aws|<AWS::Partition>):profile:[a-z0-9-]+:\d{12}:domains\/amazon-connect-[a-z0-9-]+-fans\/\*\]$/,
    'SearchProfiles, ListProfileObjects and GetProfileRecommendations address child resources in this one domain.'],
  [/^Engagement\/Push\/SnapshotRole\//, /^AwsSolutions-IAM5\[Resource::.+DataBucket.+\/segment-snapshots\/(cricket|rugby|football)-[a-z-]+\/\*\]$/,
    'Customer Profiles writes each sport\'s push send-segment snapshot to that journey\'s own prefix.'],
  [/^Engagement\/Push\/PushStateMachine\/Role\//, /^AwsSolutions-IAM5\[Resource::<PushPushWorker[0-9A-F]{8}\.Arn>:\*\]$/,
    'Step Functions invokes only versions of this push worker.'],
  [/^Engagement\/Push\/PushStateMachine\/DistributedMapPolicy\//, /^AwsSolutions-IAM5\[Resource::arn:<AWS::Partition>:states:[^:]+:\d{12}:execution:.*\*\]$/,
    'Distributed Map needs child execution ARNs under this one state machine; the workflow caps input at 100 and concurrency at 5.'],
  [/^Engagement\/ConsoleOperator\/Role\//, /^AwsSolutions-IAM5\[Resource::arn:(aws|<AWS::Partition>):cloudformation:[a-z0-9-]+:\d{12}:stack\/[A-Za-z0-9]+(Foundation|Engagement|Identity)\/\*\]$/,
    'The console reads outputs of this deployment\'s three stacks; the suffix is the stack ID CloudFormation generates.'],
  [/^Engagement\/ConsoleOperator\/Role\//, /^AwsSolutions-IAM5\[Resource::arn:(aws|<AWS::Partition>):profile:[a-z0-9-]+:\d{12}:domains\/amazon-connect-[a-z0-9-]+-fans\/\*\]$/,
    'Segment, estimate, snapshot, event trigger and recommender reads address child resources of this one domain.'],
  [/^Engagement\/ConsoleOperator\/Role\//, /^AwsSolutions-IAM5\[Resource::arn:(aws|<AWS::Partition>):connect-campaigns:[a-z0-9-]+:\d{12}:campaign\/\*\]$/,
    'Campaign IDs are generated; the console only describes campaigns and reads their state, and starting one is explicitly denied.'],
  [/^Engagement\/ConsoleOperator\/Role\//, /^AwsSolutions-IAM5\[Resource::arn:(aws|<AWS::Partition>):entityresolution:[a-z0-9-]+:\d{12}:matchingworkflow\/[a-z0-9-]+-\*\]$/,
    'Reads only this deployment\'s identity workflows (one per sport pack) and their job status.'],
  [/^Engagement\/ConsoleOperator\/Role\//, /^AwsSolutions-IAM5\[Resource::.+DataBucket.+\/(segment-snapshots|entity-resolution\/(source|output))\/\*\]$/,
    'Reads the push send-segment snapshots to check they hold only the demo fan, and the Entity Resolution source extracts and output to show how records matched.'],
  [/^Engagement\/ConsoleOperator\/Role\//, /^AwsSolutions-IAM5\[Resource::arn:<AWS::Partition>:states:[a-z0-9-]+:\d{12}:execution:[a-z0-9-]+-pipeline(-gate)?:\*\]$/,
    'Reads runs of the fan pipeline and its gate; execution names are per batch.'],
  [/^Engagement\/ConsoleOperator\/Role\//, /^AwsSolutions-IAM5\[Resource::.+DataBucket.+\/pipeline\/input\/\*\/manifest\.json\]$/,
    'Reads only the delivery manifests (system, batch, record count, time), never the exports.'],
  [/^Engagement\/ConsoleOperator\/Role\//, /^AwsSolutions-IAM5\[Resource::arn:(aws|<AWS::Partition>):states:[a-z0-9-]+:\d{12}:execution:[a-z0-9-]+-push-lane:\*\]$/,
    'Reads executions of the one dry-run push workflow; execution names are generated per run.'],
  [/^Engagement\/Push\/PushStateMachine\/Role\//, /^AwsSolutions-IAM5\[Resource::.+DataBucket.+\/segment-snapshots\/(cricket|rugby|football)-[a-z-]+\/\*\]$/,
    'Reads the summary and JSON Lines files of one push journey\'s segment snapshots; their paths include a generated snapshot ID.'],
  [/^Identity\/Pipeline\/(Writer|Finalise|Eraser|Preferences)Role\//, /^AwsSolutions-IAM5\[Resource::arn:(aws|<AWS::Partition>):profile:[a-z0-9-]+:\d{12}:domains\/amazon-connect-[a-z0-9-]+-fans\/\*\]$/,
    'The pipeline writes, searches or removes profile objects inside this one domain; object and profile IDs are generated.'],
  [/^Identity\/Pipeline\/(Prepare|Build|Finalise|Eraser|Preferences)Role\//, /^AwsSolutions-IAM5\[Resource::.+DataBucket.+\/(pipeline\/(input|work|state|state\/\*\/realtime-preferences|runs|config|erasure|erasure\/requests)|entity-resolution\/(input|output))\/\*\]$/,
    'Each pipeline step reads or writes only its own prefixes; object names carry a sport, batch or job ID. None may write pipeline/input/.'],
  [/^Identity\/Pipeline\/StateMachine\/Role\//, /^AwsSolutions-IAM5\[Resource::.+DataBucket.+\/pipeline\/work\/\*\]$/,
    'The Distributed Map item reader reads the run\'s object files under pipeline/work/ only.'],
  [/^Identity\/Pipeline\/(StateMachine|Erasure)\/Role\//, /^AwsSolutions-IAM5\[Resource::<Pipeline(Prepare|Build|Writer|Finalise|Eraser)[0-9A-F]{8}\.Arn>:\*\]$/,
    'Invokes only the pipeline\'s own four functions and their versions.'],
  [/^Identity\/Pipeline\/StateMachine\/Role\//, /^AwsSolutions-IAM5\[Resource::arn:<AWS::Partition>:entityresolution:[a-z0-9-]+:\d{12}:matchingworkflow\/[a-z0-9-]+-identity\/\*\]$/,
    'Reads the status of matching jobs of this deployment\'s identity workflows; job IDs are generated.'],
  [/^Identity\/Pipeline\/StateMachine\/DistributedMapPolicy\//, /^AwsSolutions-IAM5\[Resource::arn:<AWS::Partition>:states:[^:]+:\d{12}:execution:.*\*\]$/,
    'Distributed Map starts and redrives child executions of this state machine only; their names are generated.'],
  [/^Identity\/Pipeline\/Gate\/Role\//, /^AwsSolutions-IAM5\[Resource::.+DataBucket.+\/pipeline\/runs\/\*\]$/,
    'The gate reads when each batch last completed (the run summary\'s timestamp); summaries are named per sport and batch.'],
  [/^Identity\/Ingest\/TransformRole\//, /^AwsSolutions-IAM5\[Resource::.+DataBucket.+\/(raw|pipeline\/staging|pipeline\/input)\/\*(\/manifest\.json)?\]$/,
    'Transform reads the raw zone and staging and writes staging and pipeline input; object names carry source, batch and feed.'],
  [/^Identity\/Ingest\/FirehoseRole\//, /^AwsSolutions-IAM5\[Resource::.+DataBucket.+\/raw(-errors)?\/\*\]$/,
    'Firehose writes streamed events under raw/ and failed records under raw-errors/; object names carry the date and a generated ID.'],
  [/^Identity\/Ingest\/TransformMachine\/Role\//, /^AwsSolutions-IAM5\[Resource::<IngestTransform[0-9A-F]{8}\.Arn>:\*\]$/,
    'Invokes only the Transform function and its versions.'],
  [/^LoadTest\/WorkerRole\//, /^AwsSolutions-IAM5\[Resource::arn:(aws|<AWS::Partition>):profile:[a-z0-9-]+:\d{12}:domains\/amazon-connect-[a-z0-9-]+-fans\/\*\]$/,
    'Load test worker: the same three profile reads as the push worker, in this one domain.'],
  [/^LoadTest\/(Baseline|Batched)Machine\/Role\//, /^AwsSolutions-IAM5\[Resource::<(Batch)?Worker[0-9A-F]{8}\.Arn>:\*\]$/,
    'Invokes only its own load test worker and that function\'s versions.'],
  [/^LoadTest\/(Baseline|Batched)Machine\/DistributedMapPolicy\//, /^AwsSolutions-IAM5\[Resource::arn:<AWS::Partition>:states:[^:]+:\d{12}:execution:.*\*\]$/,
    'Distributed Map starts and redrives child executions of this state machine only; their names are generated.'],
  [/^LoadTest\/BatchedMachine\/Role\//, /^AwsSolutions-IAM5\[Resource::.+DataBucket.+\/load-test\/(results\/)?\*\]$/,
    'Reads the synthetic snapshot files and writes Map results under the load-test prefix only.'],
  [/^LoadTest\/BatchedMachine\/Role\//, /^AwsSolutions-IAM5\[Resource::arn:<AWS::Partition>:s3:::.+DataBucket.+\/\*\]$/,
    'CDK adds bucket-wide GetObject for an ItemReader whose key comes from state input; the explicit statement scopes intent to load-test/.'],
];

export const REVIEWED_FINDINGS: readonly ReviewedFinding[] = REVIEWED.map(([path, finding, reason]) => ({ path, finding, reason }));
