// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { CfnOutput, Duration, Stack } from 'aws-cdk-lib';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as kms from 'aws-cdk-lib/aws-kms';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';
import { Fan360Config } from './config';
import { acknowledge } from './nag';
import { PushChannel } from './push-channel';

export interface ConsoleOperatorProps {
  readonly config: Fan360Config;
  readonly key: kms.IKey;
  readonly dataBucket: s3.IBucket;
  readonly domainName: string;
  readonly push: PushChannel;
}

/** Actions that send, start or change something a fan could receive. Denied outright. */
export const CONSOLE_DENIED_ACTIONS = [
  'connect-campaigns:StartCampaign', 'connect-campaigns:ResumeCampaign', 'connect-campaigns:UpdateCampaignSchedule',
  'connect-campaigns:PutOutboundRequestBatch', 'connect-campaigns:PutProfileOutboundRequestBatch',
  'connect:SendOutboundEmail', 'connect:StartOutboundEmailContact',
  'mobiletargeting:SendMessages', 'mobiletargeting:SendUsersMessages',
  'ses:SendEmail', 'ses:SendRawEmail', 'ses:SendBulkEmail',
  'profile:PutProfileObject', 'profile:DeleteProfile',
] as const;

/** Stack name prefix, the same way bin/app.ts derives it (fan360 -> Fan360). */
export const stackPrefix = (deploymentName: string) =>
  deploymentName.replace(/(^|-)([a-z])/g, (_, __, c: string) => c.toUpperCase());

/**
 * The role the local demo console assumes. It can read the deployment and run the same dry
 * runs as scripts/journey.py and scripts/push.py: segment estimates, the send-segment check,
 * a segment snapshot and a dry-run push workflow. It cannot start a campaign, send email or
 * push, or write fan data; those actions are also explicitly denied.
 */
export class ConsoleOperator extends Construct {
  public readonly role: iam.Role;

  public constructor(scope: Construct, id: string, props: ConsoleOperatorProps) {
    super(scope, id);
    const { config, key, dataBucket, push } = props;
    const stack = Stack.of(this);
    const prefix = stackPrefix(config.deploymentName);
    const domainArn = stack.formatArn({ service: 'profile', resource: 'domains', resourceName: props.domainName });

    this.role = new iam.Role(this, 'Role', {
      roleName: `${prefix}ConsoleOperator`,
      description: 'Read and dry-run access for the local Unified Fan Experience demo console',
      assumedBy: new iam.AccountRootPrincipal(),
      maxSessionDuration: Duration.hours(1),
    });
    const allow = (sid: string, actions: string[], resources: string[], conditions?: Record<string, unknown>) =>
      this.role.addToPolicy(new iam.PolicyStatement({ sid, actions, resources, conditions }));

    allow('ReadStackOutputs', ['cloudformation:DescribeStacks'], ['Foundation', 'Engagement', 'Identity']
      .map((s) => stack.formatArn({ service: 'cloudformation', resource: 'stack', resourceName: `${prefix}${s}/*` })));
    allow('ReadProfilesSegmentsTriggersAndRecommender', [
      'profile:GetDomain', 'profile:SearchProfiles', 'profile:GetSegmentDefinition', 'profile:CreateSegmentEstimate',
      'profile:GetSegmentEstimate', 'profile:CreateSegmentSnapshot', 'profile:GetSegmentSnapshot',
      'profile:GetEventTrigger', 'profile:ListEventTriggers', 'profile:GetRecommender', 'profile:ListProfileObjects',
    ], [domainArn, `${domainArn}/*`]);
    allow('PassSnapshotRoleToCustomerProfiles', ['iam:PassRole'], [push.snapshotRole.roleArn],
      { StringEquals: { 'iam:PassedToService': 'profile.amazonaws.com' } });
    allow('UseDeploymentKey', ['kms:DescribeKey', 'kms:Decrypt', 'kms:GenerateDataKey'], [key.keyArn]);
    allow('LetServicesGrantOnDeploymentKey', ['kms:CreateGrant'], [key.keyArn], { Bool: { 'kms:GrantIsForAWSResource': 'true' } });
    allow('ListCampaigns', ['connect-campaigns:ListCampaigns'], ['*']);
    allow('ReadCampaigns', ['connect-campaigns:DescribeCampaign', 'connect-campaigns:GetCampaignState'],
      [stack.formatArn({ service: 'connect-campaigns', resource: 'campaign', resourceName: '*' })]);
    allow('ReadSendingIdentity', ['ses:GetEmailIdentity'],
      [stack.formatArn({ service: 'ses', resource: 'identity', resourceName: config.emailDomain })]);
    allow('ReadIdentityWorkflows', ['entityresolution:GetMatchingWorkflow', 'entityresolution:ListMatchingJobs'],
      [stack.formatArn({ service: 'entityresolution', resource: 'matchingworkflow', resourceName: `${config.deploymentName}-*` })]);
    allow('ListSnapshotsAndIdentityOutput', ['s3:ListBucket'], [dataBucket.bucketArn],
      { StringLike: { 's3:prefix': ['segment-snapshots/*', 'entity-resolution/source/*', 'entity-resolution/output/*'] } });
    allow('ReadSnapshotsAndIdentityOutput', ['s3:GetObject'],
      [dataBucket.arnForObjects('segment-snapshots/*'), dataBucket.arnForObjects('entity-resolution/source/*'),
        dataBucket.arnForObjects('entity-resolution/output/*')]);
    allow('RunDryRunPushWorkflow', ['states:StartExecution', 'states:ListExecutions'], [push.stateMachine.stateMachineArn]);
    allow('ReadPushWorkflowExecutions', ['states:DescribeExecution', 'states:GetExecutionHistory'],
      [`arn:${stack.partition}:states:${stack.region}:${stack.account}:execution:${config.deploymentName}-push-lane:*`]);
    // The ingest scene reads the fan pipeline's runs: delivery manifests (counts only) and run
    // summaries. It cannot deliver a batch, start a run or read the exports themselves.
    const pipeline = `${config.deploymentName}-pipeline`;
    allow('ListFanPipelineRuns', ['states:ListExecutions'], [pipeline, `${pipeline}-gate`].map((n) =>
      `arn:${stack.partition}:states:${stack.region}:${stack.account}:stateMachine:${n}`));
    allow('ReadFanPipelineRuns', ['states:DescribeExecution', 'states:GetExecutionHistory'], [pipeline, `${pipeline}-gate`].map((n) =>
      `arn:${stack.partition}:states:${stack.region}:${stack.account}:execution:${n}:*`));
    allow('ListDeliveries', ['s3:ListBucket'], [dataBucket.bucketArn], { StringLike: { 's3:prefix': ['pipeline/input/*'] } });
    allow('ReadDeliveryManifests', ['s3:GetObject'], [dataBucket.arnForObjects('pipeline/input/*/manifest.json')]);
    allow('ReadPushOutbox', ['dynamodb:Query', 'dynamodb:GetItem'], [push.outbox.tableArn]);
    allow('ReadPushApplication', ['mobiletargeting:GetApp'], [push.pushApplicationArn]);
    this.role.addToPolicy(new iam.PolicyStatement({
      sid: 'NeverSendOrWriteFanData',
      effect: iam.Effect.DENY,
      actions: [...CONSOLE_DENIED_ACTIONS],
      resources: ['*'],
    }));

    new CfnOutput(stack, 'ConsoleOperatorRoleArn', { value: this.role.roleArn });
    acknowledge(this.role, 'AwsSolutions-IAM5[Resource::*]',
      'ListCampaigns has no resource-level permissions; the only other * is the explicit deny on send actions.');
  }
}
