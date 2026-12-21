// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as path from 'node:path';
import { CfnOutput, CustomResource, Duration, RemovalPolicy, Stack } from 'aws-cdk-lib';
import * as connect from 'aws-cdk-lib/aws-connect';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as kms from 'aws-cdk-lib/aws-kms';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as ses from 'aws-cdk-lib/aws-ses';
import * as cr from 'aws-cdk-lib/custom-resources';
import { Construct } from 'constructs';
import { Fan360Config } from './config';
import { acknowledge } from './nag';

export interface EmailChannelProps {
  readonly config: Fan360Config;
  readonly key: kms.IKey;
  readonly instance: connect.CfnInstance;
  readonly dataBucket: s3.IBucket;
  /**
   * The account-wide role SES assumes to start email contacts. Connect looks it up by this
   * exact name, so there is one per account. Set false if another stack already created it.
   */
  readonly createSesAccessRole: boolean;
}

/**
 * The shared email channel: Connect's default email domain, a sender address and encrypted
 * email storage. Each sport's journeys (lib/journeys.ts) add their own templates and flows.
 */
export class EmailChannel extends Construct {
  public readonly senderAddress: string;
  public readonly sender: connect.CfnEmailAddress;

  public constructor(scope: Construct, id: string, props: EmailChannelProps) {
    super(scope, id);
    const { config, key, instance } = props;
    const stack = Stack.of(this);
    const identityArn = stack.formatArn({ service: 'ses', resource: 'identity', resourceName: config.emailDomain });

    // 1. The domain identity. AWS manages DNS for *.email.connect.aws, so it verifies itself.
    const identity = new ses.CfnEmailIdentity(this, 'DomainIdentity', {
      emailIdentity: config.emailDomain,
      dkimSigningAttributes: { nextSigningKeyLength: 'RSA_2048_BIT' },
      feedbackAttributes: { emailForwardingEnabled: true },
      tags: Object.entries(config.tags).map(([k, value]) => ({ key: k, value })),
    });
    identity.applyRemovalPolicy(RemovalPolicy.DESTROY);
    identity.addResourceDependency(instance);

    // 2. The account-wide SES access role, by the exact name Connect expects.
    let sesRole: iam.Role | undefined;
    if (props.createSesAccessRole) {
      sesRole = new iam.Role(this, 'SesAccessRole', {
        roleName: 'AmazonConnectEmailSESAccessRole',
        path: '/service-role/',
        description: 'Lets Amazon SES start email contacts in this account\'s Connect instances',
        assumedBy: new iam.ServicePrincipal('ses.amazonaws.com', {
          conditions: { StringEquals: { 'aws:SourceAccount': config.account } },
        }),
        inlinePolicies: {
          StartEmailContact: new iam.PolicyDocument({
            statements: [new iam.PolicyStatement({
              actions: ['connect:StartEmailContact'],
              resources: [`arn:aws:connect:${config.region}:${config.account}:instance/*`],
            })],
          }),
        },
      });
    }

    // 3. Identity policies and the SES_IDENTITY association (custom resource).
    const domainResource = this.domainAssociation(config, instance, identityArn);
    domainResource.node.addDependency(identity);
    if (sesRole) domainResource.node.addDependency(sesRole);

    // 4. Where Connect stores email messages: this deployment's encrypted bucket.
    const storage = new connect.CfnInstanceStorageConfig(this, 'EmailStorage', {
      instanceArn: instance.attrArn,
      resourceType: 'EMAIL_MESSAGES',
      storageType: 'S3',
      s3Config: {
        bucketName: props.dataBucket.bucketName,
        bucketPrefix: 'connect/email',
        encryptionConfig: { encryptionType: 'KMS', keyId: key.keyArn },
      },
    });

    // 5. The sender address.
    const sender = new connect.CfnEmailAddress(this, 'Sender', {
      instanceArn: instance.attrArn,
      emailAddress: config.senderEmailAddress,
      displayName: 'Unified Fan Experience sample',
      description: 'Sender for sample fan journeys',
      tags: Object.entries(config.tags).map(([k, value]) => ({ key: k, value })),
    });
    sender.node.addDependency(domainResource, storage);
    this.senderAddress = config.senderEmailAddress;

    this.sender = sender;

    new CfnOutput(stack, 'SenderEmailAddress', { value: config.senderEmailAddress });
  }

  private domainAssociation(config: Fan360Config, instance: connect.CfnInstance, identityArn: string): CustomResource {
    const role = new iam.Role(this, 'DomainHandlerRole', {
      assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'),
      description: 'Associates the Connect default email domain with one instance',
    });
    const logGroup = new logs.LogGroup(this, 'DomainHandlerLogs', {
      logGroupName: `/aws/lambda/${config.deploymentName}-email-domain`,
      retention: logs.RetentionDays.ONE_MONTH,
      removalPolicy: RemovalPolicy.DESTROY,
    });
    logGroup.grantWrite(role);
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'IdentityPolicies',
      actions: ['ses:CreateEmailIdentityPolicy', 'ses:UpdateEmailIdentityPolicy', 'ses:DeleteEmailIdentityPolicy', 'ses:GetEmailIdentity'],
      resources: [identityArn],
    }));
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'InstanceAssociation',
      actions: ['connect:DescribeInstance', 'connect:ListIntegrationAssociations', 'connect:CreateIntegrationAssociation', 'connect:DeleteIntegrationAssociation'],
      resources: [instance.attrArn, `${instance.attrArn}/*`],
    }));
    // CreateIntegrationAssociation, as the caller, creates the SES receipt rule that routes replies in...
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'ReceiptRuleOnTheCallersBehalf',
      actions: [
        'ses:CreateReceiptRuleSet', 'ses:CreateReceiptRule', 'ses:DeleteReceiptRule', 'ses:DescribeReceiptRule',
        'ses:DescribeActiveReceiptRuleSet', 'ses:SetActiveReceiptRuleSet', 'ses:UpdateReceiptRule', 'ses:ListReceiptRuleSets',
        'ses:DescribeReceiptRuleSet', 'ses:GetEmailIdentity', 'ses:ListEmailIdentities',
        // ...and Connect's shared configuration set, configuration-set-for-connect-DO-NOT-DELETE.
        'ses:GetConfigurationSet', 'ses:CreateConfigurationSet', 'ses:GetConfigurationSetEventDestinations',
        'ses:CreateConfigurationSetEventDestination', 'ses:UpdateConfigurationSetEventDestination', 'ses:TagResource',
      ],
      resources: ['*'],
    }));
    role.addToPolicy(new iam.PolicyStatement({
      sid: 'PassSesAccessRole',
      actions: ['iam:PassRole', 'iam:GetRole'],
      resources: [`arn:aws:iam::${config.account}:role/service-role/AmazonConnectEmailSESAccessRole`],
    }));
    acknowledge(role, 'AwsSolutions-IAM5[Resource::<Instance.Arn>/*]', 'Integration associations are child resources of this one Connect instance.');
    acknowledge(role, 'AwsSolutions-IAM5[Resource::*]', 'SES receipt-rule actions that CreateIntegrationAssociation performs on the caller\'s behalf do not support resource-level permissions.');

    const fn = new lambda.Function(this, 'DomainHandler', {
      functionName: `${config.deploymentName}-email-domain`,
      runtime: lambda.Runtime.NODEJS_26_X,
      architecture: lambda.Architecture.ARM_64,
      handler: 'index.handler',
      code: lambda.Code.fromAsset(path.join(__dirname, '..', '..', 'lambda', 'connect-email-domain')),
      role,
      timeout: Duration.minutes(3),
      logGroup,
      description: 'Connect default email domain: identity policies and SES_IDENTITY association',
    });
    const waiterRole = new iam.Role(this, 'DomainVerifiedCheckRole', {
      assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'),
      description: 'Reads whether Amazon SES has verified the Connect email domain',
    });
    logGroup.grantWrite(waiterRole);
    waiterRole.addToPolicy(new iam.PolicyStatement({
      sid: 'ReadIdentity', actions: ['ses:GetEmailIdentity'], resources: [identityArn],
    }));
    const waiter = new lambda.Function(this, 'DomainVerifiedCheck', {
      functionName: `${config.deploymentName}-email-domain-check`,
      runtime: lambda.Runtime.NODEJS_26_X,
      architecture: lambda.Architecture.ARM_64,
      handler: 'index.isComplete',
      code: lambda.Code.fromAsset(path.join(__dirname, '..', '..', 'lambda', 'connect-email-domain')),
      role: waiterRole,
      timeout: Duration.seconds(30),
      logGroup,
      description: 'Connect default email domain: waits until Amazon SES reports it verified for sending',
    });
    // A new account's Connect email domain can take over an hour to pass DKIM, and Connect
    // refuses the sender address until it has, so the sender waits here (up to two hours).
    const provider = new cr.Provider(this, 'DomainProvider', {
      onEventHandler: fn, isCompleteHandler: waiter,
      queryInterval: Duration.minutes(1), totalTimeout: Duration.hours(2),
    });
    acknowledge(provider, 'AwsSolutions-L1', 'CDK Provider framework pins its own runtime.');
    acknowledge(provider, 'AwsSolutions-SF1', 'Provider framework waiter carries no data; its handlers log to CloudWatch.');
    acknowledge(provider, 'AwsSolutions-SF2', 'Provider framework waiter; X-Ray adds nothing for a deploy-time poll.');
    return new CustomResource(this, 'DomainAssociation', {
      serviceToken: provider.serviceToken,
      properties: { InstanceId: instance.attrId, Domain: config.emailDomain, IdentityArn: identityArn },
    });
  }
}
