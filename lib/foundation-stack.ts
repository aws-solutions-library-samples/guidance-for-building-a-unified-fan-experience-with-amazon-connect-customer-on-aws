// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { CfnOutput, Duration, RemovalPolicy, Stack, StackProps } from 'aws-cdk-lib';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as kms from 'aws-cdk-lib/aws-kms';
import * as s3 from 'aws-cdk-lib/aws-s3';
import { Construct } from 'constructs';
import { Fan360Config } from './config';
import { acknowledge } from './nag';

export interface FoundationStackProps extends StackProps {
  readonly config: Fan360Config;
}

/**
 * Shared, data-free scaffolding: one customer managed key and the encrypted bucket that
 * source extracts land in. Everything is deleted with the stack; this is a sample.
 */
export class FoundationStack extends Stack {
  public readonly key: kms.Key;
  public readonly dataBucket: s3.Bucket;

  public constructor(scope: Construct, id: string, props: FoundationStackProps) {
    super(scope, id, props);
    const { config } = props;

    this.key = new kms.Key(this, 'Key', {
      alias: `alias/${config.deploymentName}`,
      description: `Encrypts every data store in the ${config.deploymentName} Unified Fan Experience sample`,
      enableKeyRotation: true,
      pendingWindow: Duration.days(7),
      removalPolicy: RemovalPolicy.DESTROY,
    });
    // Connect Customer services use the key through grants they create from the caller's
    // session, scoped to this account and to calls made through those services.
    const viaServices = ['connect', 'profile', 'wisdom', 'connect-campaigns', 's3', 'logs']
      .map((svc) => `${svc}.${config.region}.amazonaws.com`);
    this.key.addToResourcePolicy(new iam.PolicyStatement({
      sid: 'AllowConnectCustomerServicesInThisAccount',
      principals: [new iam.AccountRootPrincipal()],
      actions: ['kms:Decrypt', 'kms:DescribeKey', 'kms:Encrypt', 'kms:GenerateDataKey*', 'kms:ReEncrypt*', 'kms:CreateGrant', 'kms:RetireGrant'],
      resources: ['*'],
      conditions: {
        StringEquals: { 'kms:CallerAccount': config.account },
        'ForAnyValue:StringEquals': { 'kms:ViaService': viaServices },
      },
    }));
    // Outbound campaigns snapshots segments from the Customer Profiles domain, which is
    // encrypted with this key, using its service-linked role. AWS manages that role's IAM
    // policy, so the key policy must name it; its suffix is random, hence the ARN pattern.
    this.key.addToResourcePolicy(new iam.PolicyStatement({
      sid: 'AllowOutboundCampaignsServiceLinkedRole',
      principals: [new iam.AnyPrincipal()],
      actions: ['kms:Decrypt', 'kms:DescribeKey', 'kms:Encrypt', 'kms:GenerateDataKey*', 'kms:ReEncrypt*', 'kms:CreateGrant'],
      resources: ['*'],
      conditions: {
        StringEquals: { 'kms:CallerAccount': config.account },
        ArnLike: {
          'aws:PrincipalArn': `arn:aws:iam::${config.account}:role/aws-service-role/connect-campaigns.amazonaws.com/AWSServiceRoleForConnectCampaigns_*`,
        },
      },
    }));
    (this.key.node.defaultChild as kms.CfnKey).addMetadata('cfn_nag', {
      rules_to_suppress: [{
        id: 'F76',
        reason: 'AllowOutboundCampaignsServiceLinkedRole uses a * principal limited by kms:CallerAccount and an aws:PrincipalArn pattern for the outbound campaigns service-linked role, whose name has a random suffix and cannot be named directly.',
      }],
    });
    this.key.addToResourcePolicy(new iam.PolicyStatement({
      sid: 'AllowCustomerProfilesService',
      principals: [new iam.ServicePrincipal('profile.amazonaws.com')],
      actions: ['kms:Decrypt', 'kms:DescribeKey', 'kms:GenerateDataKey*', 'kms:CreateGrant'],
      resources: ['*'],
      conditions: { StringEquals: { 'aws:SourceAccount': config.account } },
    }));


    this.key.addToResourcePolicy(new iam.PolicyStatement({
      sid: 'AllowCloudWatchLogsForFan360',
      principals: [new iam.ServicePrincipal(`logs.${config.region}.amazonaws.com`)],
      actions: ['kms:Encrypt', 'kms:Decrypt', 'kms:ReEncrypt*', 'kms:GenerateDataKey*', 'kms:DescribeKey'],
      resources: ['*'],
      conditions: {
        ArnLike: {
          'kms:EncryptionContext:aws:logs:arn': [
            `arn:aws:logs:${config.region}:${config.account}:log-group:/aws/lambda/${config.deploymentName}-*`,
            `arn:aws:logs:${config.region}:${config.account}:log-group:/aws/vendedlogs/states/${config.deploymentName}-*`,
            `arn:aws:logs:${config.region}:${config.account}:log-group:/aws/kinesisfirehose/${config.deploymentName}-*`,
          ],
        },
      },
    }));
    const accessLogs = new s3.Bucket(this, 'AccessLogs', {
      encryption: s3.BucketEncryption.S3_MANAGED,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      enforceSSL: true,
      objectOwnership: s3.ObjectOwnership.BUCKET_OWNER_PREFERRED,
      lifecycleRules: [{ expiration: Duration.days(30) }],
      removalPolicy: RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
    });

    this.dataBucket = new s3.Bucket(this, 'DataBucket', {
      encryption: s3.BucketEncryption.KMS,
      encryptionKey: this.key,
      bucketKeyEnabled: true,
      blockPublicAccess: s3.BlockPublicAccess.BLOCK_ALL,
      enforceSSL: true,
      versioned: true,
      serverAccessLogsBucket: accessLogs,
      serverAccessLogsPrefix: 'data/',
      // Working data expires; pipeline/state/ (the fan_id crosswalk) and pipeline/config/ never do,
      // because losing the crosswalk would give every fan a new ID on the next run.
      lifecycleRules: [
        { id: 'OldVersions', noncurrentVersionExpiration: Duration.days(7) },
        ...[['raw/', 30], ['raw-errors/', 30], ['connectors/', 30], ['pipeline/input/', 30], ['pipeline/staging/', 14],
          ['pipeline/work/', 14], ['entity-resolution/', 30], ['segment-snapshots/', 30], ['load-test/', 7]]
          .map(([prefix, days]) => ({ id: `Expire-${String(prefix).replace(/\W/g, '')}`, prefix: String(prefix), expiration: Duration.days(Number(days)) })),
      ],
      removalPolicy: RemovalPolicy.DESTROY,
      autoDeleteObjects: true,
    });
    // Object Created events go to EventBridge natively (no notification custom resource); the
    // fan pipeline's rule matches only its drop manifests.
    (this.dataBucket.node.defaultChild as s3.CfnBucket).notificationConfiguration = {
      eventBridgeConfiguration: { eventBridgeEnabled: true },
    };

    new CfnOutput(this, 'KeyArn', { value: this.key.keyArn });
    new CfnOutput(this, 'DataBucketName', { value: this.dataBucket.bucketName });

    acknowledge(accessLogs, 'AwsSolutions-S1', 'This is the server access log bucket; it does not log to itself.');
  }
}
