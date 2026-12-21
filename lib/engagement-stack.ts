// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import * as path from 'node:path';
import { CfnOutput, CustomResource, Duration, RemovalPolicy, Stack, StackProps } from 'aws-cdk-lib';
import * as connect from 'aws-cdk-lib/aws-connect';
import * as customerprofiles from 'aws-cdk-lib/aws-customerprofiles';
import * as iam from 'aws-cdk-lib/aws-iam';
import * as kms from 'aws-cdk-lib/aws-kms';
import * as lambda from 'aws-cdk-lib/aws-lambda';
import * as logs from 'aws-cdk-lib/aws-logs';
import * as s3 from 'aws-cdk-lib/aws-s3';
import * as cr from 'aws-cdk-lib/custom-resources';
import * as wisdom from 'aws-cdk-lib/aws-wisdom';
import { Construct } from 'constructs';
import { Fan360Config } from './config';
import { ConsoleOperator } from './console-operator';
import { EmailChannel } from './email-channel';
import { SportJourneys } from './journeys';
import { PushChannel } from './push-channel';
import { SPORTS, Sport, title } from './sports';
import { acknowledge } from './nag';

export interface EngagementStackProps extends StackProps {
  readonly config: Fan360Config;
  readonly key: kms.IKey;
  readonly dataBucket: s3.IBucket;
  /** Create the account-wide AmazonConnectEmailSESAccessRole. Default true. */
  readonly createSesAccessRole?: boolean;
  /** Create Predictive Insights schema/model after generated data has been loaded. Default true. */
  readonly createPredictiveModel?: boolean;
  /** Create the item catalog (and so the recommender). Default true. See PushChannelProps. */
  readonly createItemCatalog?: boolean;
  /** Sport packs to deploy journeys for. Default: all of them. */
  readonly sports?: readonly Sport[];
}

/** Profile attributes the loader writes and segments filter on. */
export const FAN_ATTRIBUTES = [
  'fan_id', 'sport', 'club', 'source_systems', 'membership_status', 'membership_tier', 'member_since', 'juniors',
  'games_this_season', 'last_attended', 'lifetime_spend', 'app_user', 'is_demo_recipient', 'hero', 'source_record_ids',
  'can_email_marketing', 'can_email_partner_offers', 'can_sms_marketing', 'can_sms_partner_offers',
  'can_push_marketing', 'can_push_partner_offers',
] as const;

function field(source: string, target: string, contentType = 'STRING') {
  return { name: source, objectTypeField: { source: `_source.${source}`, target, contentType } };
}

/** Customer Profiles object types that outbound campaigns writes its delivery events to. */
const CAMPAIGN_OBJECT_TYPES = [
  'Campaign-Email', 'Campaign-SMS', 'Campaign-WhatsApp', 'Campaign-Telephony',
  'Campaign-Orchestration', 'Campaign-WebNotification',
] as const;

/**
 * The Amazon Connect Customer scaffolding: an instance, the Customer Profiles domain that
 * holds the Fan 360, the knowledge base that holds message templates, and outbound
 * campaigns switched on and wired to both.
 */
export class EngagementStack extends Stack {
  public readonly instance: connect.CfnInstance;
  public readonly domain: customerprofiles.CfnDomain;
  public readonly templates: wisdom.CfnKnowledgeBase;

  public constructor(scope: Construct, id: string, props: EngagementStackProps) {
    super(scope, id, props);
    const { config, key } = props;

    this.instance = new connect.CfnInstance(this, 'Instance', {
      instanceAlias: config.connectInstanceAlias,
      identityManagementType: 'CONNECT_MANAGED',
      attributes: {
        inboundCalls: false,
        outboundCalls: true,
        contactflowLogs: true,
        // The console's "Upgrade" on the outbound campaigns page sets this. Without it,
        // campaigns run and snapshot segments but every send is denied (SendOutboundEmail).
        highVolumeOutBound: true,
      },
      tags: Object.entries(config.tags).map(([k, value]) => ({ key: k, value })),
    });
    this.instance.applyRemovalPolicy(RemovalPolicy.DESTROY);

    // Entity Resolution is the single identity authority, so the domain's own matching
    // stays off. The data store is required for Spark SQL segments and Predictive Insights.
    this.domain = new customerprofiles.CfnDomain(this, 'Domain', {
      domainName: config.customerProfilesDomainName,
      defaultEncryptionKey: key.keyArn,
      defaultExpirationDays: config.profileExpirationDays,
      dataStore: { enabled: true },
      matching: { enabled: false },
      ruleBasedMatching: { enabled: false },
      tags: Object.entries(config.tags).map(([k, value]) => ({ key: k, value })),
    });
    this.domain.applyRemovalPolicy(RemovalPolicy.DESTROY);
    // Create the instance first and alone. If anything else failed while the instance was
    // still being created, the rollback could finish before the instance exists and leave
    // it behind with its alias reserved.
    this.domain.addResourceDependency(this.instance);

    const objectType = (name: string) => {
      const t = new customerprofiles.CfnObjectType(this, `ObjectType${name.replace(/[^A-Za-z]/g, '')}`, {
        domainName: this.domain.domainName,
        objectTypeName: name,
        templateId: name,
        description: `${name} records, from the service template`,
        encryptionKey: key.keyArn,
      });
      t.addResourceDependency(this.domain);
      return t;
    };
    // One at a time: Customer Profiles throttles parallel PutProfileObjectType calls (429).
    const ctr = objectType('CTR');
    const campaignTypes: customerprofiles.CfnObjectType[] = [];
    let previous = ctr;
    for (const name of CAMPAIGN_OBJECT_TYPES) {
      const next = objectType(name);
      next.addResourceDependency(previous);
      campaignTypes.push(next);
      previous = next;
    }

    // Fan 360 object types. FanProfile holds one merged record per resolved fan (Entity
    // Resolution match ID as the profile key), so reloading updates rather than duplicates.
    // FanPreference holds the latest state per channel and purpose, linked by the same key.
    const fanProfile = new customerprofiles.CfnObjectType(this, 'ObjectTypeFanProfile', {
      domainName: this.domain.domainName,
      objectTypeName: 'FanProfile',
      description: 'One merged record per fan, keyed by the Entity Resolution match ID',
      encryptionKey: key.keyArn,
      allowProfileCreation: true,
      fields: [
        ...['first_name:FirstName', 'last_name:LastName', 'email:EmailAddress', 'phone:PhoneNumber', 'postcode:Address.PostalCode']
          .map((pair) => { const [src, dst] = pair.split(':'); return field(src!, `_profile.${dst}`, src === 'email' ? 'EMAIL_ADDRESS' : src === 'phone' ? 'PHONE_NUMBER' : 'STRING'); }),
        ...FAN_ATTRIBUTES.map((a) => field(a, `_profile.Attributes.${a}`)),
      ],
      keys: [{ name: 'fan_id', objectTypeKeyList: [{ fieldNames: ['fan_id'], standardIdentifiers: ['PROFILE', 'UNIQUE'] }] }],
      tags: Object.entries(config.tags).map(([k, value]) => ({ key: k, value })),
    });
    fanProfile.addResourceDependency(previous);
    const fanPreference = new customerprofiles.CfnObjectType(this, 'ObjectTypeFanPreference', {
      domainName: this.domain.domainName,
      objectTypeName: 'FanPreference',
      description: 'Latest preference per fan, channel and purpose',
      encryptionKey: key.keyArn,
      allowProfileCreation: false,
      fields: ['preference_id', 'fan_id', 'channel', 'purpose', 'state', 'source', 'updated_at', 'record_id']
        .map((f) => ({ name: f, objectTypeField: { source: `_source.${f}`, contentType: 'STRING' } })),
      keys: [
        { name: 'preference_id', objectTypeKeyList: [{ fieldNames: ['preference_id'], standardIdentifiers: ['UNIQUE'] }] },
        { name: 'fan_id', objectTypeKeyList: [{ fieldNames: ['fan_id'], standardIdentifiers: ['PROFILE'] }] },
      ],
      tags: Object.entries(config.tags).map(([k, value]) => ({ key: k, value })),
    });
    fanPreference.addResourceDependency(fanProfile);

    // Real-world moments that start event-triggered journeys: a rained-out match, a home
    // win, an abandoned basket. One object type for every sport; triggers filter on
    // sport and event_type.
    const fanEvent = new customerprofiles.CfnObjectType(this, 'ObjectTypeFanEvent', {
      domainName: this.domain.domainName,
      objectTypeName: 'FanEvent',
      description: 'Synthetic fan events that start event-triggered journeys',
      encryptionKey: key.keyArn,
      allowProfileCreation: false,
      fields: ['event_id', 'fan_id', 'sport', 'event_type', 'item_id', 'value', 'occurred_at']
        .map((f) => ({ name: f, objectTypeField: { source: `_source.${f}`, contentType: 'STRING' } })),
      keys: [
        { name: 'event_id', objectTypeKeyList: [{ fieldNames: ['event_id'], standardIdentifiers: ['UNIQUE'] }] },
        { name: 'fan_id', objectTypeKeyList: [{ fieldNames: ['fan_id'], standardIdentifiers: ['PROFILE'] }] },
      ],
      tags: Object.entries(config.tags).map(([k, value]) => ({ key: k, value })),
    });
    fanEvent.addResourceDependency(fanPreference);

    // Associates the domain with the instance, so contacts and campaigns land on profiles.
    const association = new customerprofiles.CfnIntegration(this, 'InstanceIntegration', {
      domainName: this.domain.domainName,
      uri: this.instance.attrArn,
      objectTypeName: 'CTR',
    });
    association.addResourceDependency(ctr);

    this.templates = new wisdom.CfnKnowledgeBase(this, 'MessageTemplates', {
      name: `${config.deploymentName}-message-templates`,
      knowledgeBaseType: 'MESSAGE_TEMPLATES',
      description: 'Email, SMS and WhatsApp templates for fan journeys',
      serverSideEncryptionConfiguration: { kmsKeyId: key.keyArn },
      tags: Object.entries(config.tags).map(([k, value]) => ({ key: k, value })),
    });
    this.templates.applyRemovalPolicy(RemovalPolicy.DESTROY);
    this.templates.addResourceDependency(this.instance);

    const enablement = this.outboundCampaignsEnablement(config, key);
    enablement.node.addDependency(this.instance);
    const resource = new CustomResource(this, 'OutboundCampaigns', {
      serviceToken: enablement.serviceToken,
      properties: {
        InstanceId: this.instance.attrId,
        KmsKeyArn: key.keyArn,
        DomainArn: this.formatArn({ service: 'profile', resource: 'domains', resourceName: config.customerProfilesDomainName }),
        KnowledgeBaseArn: this.templates.attrKnowledgeBaseArn,
        ObjectTypeNames: Object.fromEntries(CAMPAIGN_OBJECT_TYPES.map((n) => [n, n])),
      },
    });
    resource.node.addDependency(association, ...campaignTypes, this.templates);

    const email = new EmailChannel(this, 'Email', {
      config, key, instance: this.instance, dataBucket: props.dataBucket,
      createSesAccessRole: props.createSesAccessRole ?? true,
    });
    email.node.addDependency(resource, fanPreference);

    const sports = props.sports ?? SPORTS;
    // One sport at a time: Customer Profiles throttles parallel segment and trigger creation.
    let previousSport: SportJourneys | undefined;
    for (const sport of sports) {
      const journeys = new SportJourneys(this, `${title(sport)}Journeys`, {
        config, sport, instance: this.instance, templates: this.templates, domainName: this.domain.domainName,
        senderAddress: email.senderAddress, sender: email.sender,
        eventObjectTypeName: fanEvent.objectTypeName, eventObjectType: fanEvent,
      });
      journeys.node.addDependency(resource, fanPreference);
      if (previousSport) journeys.node.addDependency(previousSport);
      previousSport = journeys;
    }

    const push = new PushChannel(this, 'Push', {
      config, key, dataBucket: props.dataBucket, domainName: this.domain.domainName, sports,
      createPredictiveModel: props.createPredictiveModel ?? true,
      createItemCatalog: props.createItemCatalog ?? true,
      // Raise these only for production volume, after reading docs/SCALING.md.
      limits: {
        maxFans: this.node.tryGetContext('pushMaxFans'),
        concurrency: this.node.tryGetContext('pushConcurrency'),
        batchSize: this.node.tryGetContext('pushBatchSize'),
      },
    });
    push.node.addDependency(fanPreference);

    // The local demo console assumes this role; it can read and dry-run, never send.
    new ConsoleOperator(this, 'ConsoleOperator', {
      config, key, dataBucket: props.dataBucket, domainName: this.domain.domainName, push,
    });

    // The scripts and console read this to know which sports exist; deploy.py refuses to drop one silently.
    new CfnOutput(this, 'Sports', { value: sports.join(',') });
    new CfnOutput(this, 'ConnectInstanceId', { value: this.instance.attrId });
    new CfnOutput(this, 'ConnectInstanceAlias', { value: config.connectInstanceAlias });
    new CfnOutput(this, 'ConnectAdminUrl', { value: `https://${config.connectInstanceAlias}.my.connect.aws/` });
    new CfnOutput(this, 'CustomerProfilesDomain', { value: this.domain.domainName });
    new CfnOutput(this, 'MessageTemplatesKnowledgeBaseId', { value: this.templates.attrKnowledgeBaseId });
  }

  private outboundCampaignsEnablement(config: Fan360Config, key: kms.IKey): cr.Provider {
    const code = lambda.Code.fromAsset(path.join(__dirname, '..', '..', 'lambda', 'outbound-campaigns-enablement'));
    // Both handlers onboard and integrate the instance, so each gets its own role with the same policy.
    const enablementRole = (id: string, description: string): iam.Role => {
      const role = new iam.Role(this, id, {
        assumedBy: new iam.ServicePrincipal('lambda.amazonaws.com'),
        description,
      });
      const instanceArn = this.instance.attrArn;
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'Logs',
        actions: ['logs:CreateLogStream', 'logs:PutLogEvents'],
        resources: [`arn:aws:logs:${config.region}:${config.account}:log-group:/aws/lambda/${config.deploymentName}-campaigns-*:*`],
      }));
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'OutboundCampaignsInstanceConfig',
        actions: [
          'connect-campaigns:StartInstanceOnboardingJob', 'connect-campaigns:GetInstanceOnboardingJobStatus',
          'connect-campaigns:DeleteInstanceOnboardingJob', 'connect-campaigns:GetConnectInstanceConfig',
          'connect-campaigns:PutConnectInstanceIntegration', 'connect-campaigns:DeleteConnectInstanceIntegration',
          'connect-campaigns:ListConnectInstanceIntegrations',
        ],
        resources: ['*'],
      }));
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'ConnectInstance',
        actions: [
          'connect:DescribeInstance', 'connect:ListIntegrationAssociations', 'connect:CreateIntegrationAssociation',
          'connect:DeleteIntegrationAssociation', 'connect:UpdateInstanceAttribute', 'connect:TagResource',
        ],
        resources: [instanceArn, `${instanceArn}/*`],
      }));
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'ConnectDependencies',
        actions: [
          'profile:GetProfileObjectTypeTemplate', 'profile:ListProfileObjectTypeTemplates',
          'wisdom:GetKnowledgeBase', 'wisdom:TagResource', 'app-integrations:ListApplications',
          'events:PutRule', 'events:PutTargets', 'events:DeleteRule', 'events:RemoveTargets', 'events:DescribeRule',
          'iam:GetRole',
        ],
        resources: ['*'],
      }));
      const domainArn = this.formatArn({ service: 'profile', resource: 'domains', resourceName: config.customerProfilesDomainName });
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'CustomerProfilesDomain',
        actions: [
          'profile:GetDomain', 'profile:GetProfileObjectType', 'profile:ListProfileObjectTypes', 'profile:PutProfileObjectType',
          'profile:GetIntegration', 'profile:ListIntegrations', 'profile:PutIntegration',
        ],
        resources: [domainArn, `${domainArn}/*`],
      }));
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'ServiceLinkedRoles',
        actions: ['iam:CreateServiceLinkedRole', 'iam:PutRolePolicy', 'iam:AttachRolePolicy'],
        resources: [`arn:aws:iam::${config.account}:role/aws-service-role/*`],
      }));
      role.addToPolicy(new iam.PolicyStatement({
        sid: 'Key',
        actions: ['kms:DescribeKey', 'kms:CreateGrant', 'kms:RetireGrant', 'kms:ListGrants'],
        resources: [key.keyArn],
      }));
      // Findings whose evidence contains an ARN cannot be acknowledged here (CDK reserves
      // '::'), so they are reviewed, with reasons, in test/stacks.test.ts.
      acknowledge(role, 'AwsSolutions-IAM5[Resource::*]', 'Outbound campaigns instance-configuration actions, and the profile, wisdom and EventBridge calls the service makes on the caller\'s behalf, do not support resource-level permissions.');
      acknowledge(role, 'AwsSolutions-IAM5[Resource::<Instance.Arn>/*]', 'Integration associations are child resources of this one Connect instance.');
      return role;
    };
    const roles = {
      OnEvent: enablementRole('EnablementRole', 'Starts outbound campaigns onboarding for one Connect instance'),
      IsComplete: enablementRole('EnablementCheckRole', 'Waits for outbound campaigns onboarding and integrates one Connect instance'),
    };
    const fn = (name: string, handler: string) => {
      const logGroup = new logs.LogGroup(this, `${name}Logs`, {
        logGroupName: `/aws/lambda/${config.deploymentName}-campaigns-${name.toLowerCase()}`,
        retention: logs.RetentionDays.ONE_MONTH,
        removalPolicy: RemovalPolicy.DESTROY,
      });
      return new lambda.Function(this, name, {
        functionName: `${config.deploymentName}-campaigns-${name.toLowerCase()}`,
        runtime: lambda.Runtime.NODEJS_26_X,
        architecture: lambda.Architecture.ARM_64,
        handler,
        code,
        role: roles[name as keyof typeof roles],
        timeout: Duration.minutes(2),
        logGroup,
        description: `Outbound campaigns enablement: ${name}`,
      });
    };

    const provider = new cr.Provider(this, 'EnablementProvider', {
      onEventHandler: fn('OnEvent', 'index.onEvent'),
      isCompleteHandler: fn('IsComplete', 'index.isComplete'),
      queryInterval: Duration.seconds(30),
      totalTimeout: Duration.minutes(30),
    });

    // The Provider framework's own functions, roles and waiter state machine.
    acknowledge(provider, 'AwsSolutions-L1', 'CDK Provider framework pins its own runtime.');
    acknowledge(provider, 'AwsSolutions-SF1', 'Provider framework waiter carries no data; its handlers log to CloudWatch.');
    acknowledge(provider, 'AwsSolutions-SF2', 'Provider framework waiter; X-Ray adds nothing for a deploy-time poll.');
    return provider;
  }
}
