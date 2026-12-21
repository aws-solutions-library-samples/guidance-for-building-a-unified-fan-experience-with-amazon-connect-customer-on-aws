// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { RemovalPolicy, Stack } from 'aws-cdk-lib';
import * as connect from 'aws-cdk-lib/aws-connect';
import * as connectcampaignsv2 from 'aws-cdk-lib/aws-connectcampaignsv2';
import * as customerprofiles from 'aws-cdk-lib/aws-customerprofiles';
import * as wisdom from 'aws-cdk-lib/aws-wisdom';
import { Construct, IDependable } from 'constructs';
import { Fan360Config } from './config';
import { createHash } from 'node:crypto';
import { renderEmail } from './email-template';
import { Audience, EmailContent, Sport, SportPack, loadPack } from './sports';

export { escapeHtml } from './email-template';

export interface SportJourneysProps {
  readonly config: Fan360Config;
  readonly sport: Sport;
  readonly instance: connect.CfnInstance;
  readonly templates: wisdom.CfnKnowledgeBase;
  readonly domainName: string;
  readonly senderAddress: string;
  /** The sender address resource; flows and campaigns wait for it. */
  readonly sender: IDependable;
  /** Object type the event trigger watches. */
  readonly eventObjectTypeName: string;
  readonly eventObjectType: IDependable;
}

/** One dormant 2099 window. Creating a campaign never starts it; scripts/journey.py does, after confirmation. */
const DORMANT = { startTime: '2099-01-01T00:00:00Z', endTime: '2099-01-02T00:00:00Z' };

/**
 * The three journeys for one sport pack, all defined by sports/<sport>.json:
 *
 * 1. Scheduled email: a segment-sourced outbound campaign, one entry per fan per year.
 * 2. Event-triggered email: a Customer Profiles event trigger on FanEvent starts a campaign.
 * 3. Push audience: business and send segments that the shared push lane snapshots.
 *
 * Every business segment carries a preference rule. Every send segment adds the demo
 * recipient flag and one hero, so a campaign can reach only the deployer's own address.
 */
export class SportJourneys extends Construct {
  public readonly pack: SportPack;
  public readonly scheduledCampaignArn: string;
  public readonly eventCampaignArn: string;

  public constructor(scope: Construct, id: string, private readonly props: SportJourneysProps) {
    super(scope, id);
    const { sport, instance } = props;
    const pack = loadPack(sport);
    this.pack = pack;
    const { scheduled, event, push } = pack.journeys;

    // 1. Scheduled email.
    const scheduledName = `${sport}-${scheduled.slug}`;
    this.segment('ScheduledBusinessSegment', scheduledName, `${pack.displayName}: ${scheduled.name}`,
      scheduled.description, 'email', scheduled.audience);
    const scheduledSend = this.segment('ScheduledSendSegment', `${scheduledName}-send`, `${pack.displayName}: ${scheduled.name} (send)`,
      `${scheduled.description}, limited to demo recipient ${scheduled.hero}`, 'email', scheduled.audience, scheduled.hero);
    const scheduledEmail = this.emailFlow('Scheduled', scheduledName, scheduled.name, scheduled.email);
    // A campaign that has ever run cannot be updated, so its ID carries the email's content hash:
    // a content change replaces it with a fresh, dormant campaign.
    const scheduledCampaign = new connectcampaignsv2.CfnCampaign(this, `ScheduledCampaign${scheduledEmail.contentHash}`, {
      // A replacement is created before the old campaign is deleted, so the name carries the hash too.
      name: `${scheduledName}-v${scheduledEmail.contentHash}`,
      connectInstanceId: instance.attrId,
      type: 'MANAGED',
      connectCampaignFlowArn: scheduledEmail.flowVersionArn,
      source: { customerProfilesSegmentArn: scheduledSend.attrSegmentDefinitionArn },
      schedule: { ...DORMANT, refreshFrequency: 'PT1H' },
      entryLimitsConfig: { maxEntryCount: 1, minEntryInterval: 'P365D' },
      channelSubtypeConfig: this.emailChannel(scheduledEmail.templateVersionArn),
      tags: this.campaignTags('StoppedUntilConfirmed'),
    });
    scheduledCampaign.addResourceDependency(scheduledSend);
    scheduledCampaign.node.addDependency(...scheduledEmail.dependency);
    this.scheduledCampaignArn = scheduledCampaign.attrArn;

    // 2. Event-triggered email. Event-triggered campaigns reject entry limits, so the
    // trigger itself limits each fan to one invocation a day.
    const eventName = `${sport}-${event.slug}`;
    this.segment('EventBusinessSegment', eventName, `${pack.displayName}: ${event.name}`, event.description, 'email', {});
    const eventSend = this.segment('EventSendSegment', `${eventName}-send`, `${pack.displayName}: ${event.name} (send)`,
      `${event.description}, limited to demo recipient ${event.hero}`, 'email', {}, event.hero);
    const eventEmail = this.emailFlow('Event', eventName, event.name, event.email);
    // An event trigger links to one campaign through one integration, and a campaign is replaced when
    // its email changes, so the trigger and its integration are versioned with it.
    const trigger = new customerprofiles.CfnEventTrigger(this, `EventTrigger${eventEmail.contentHash}`, {
      domainName: props.domainName,
      eventTriggerName: `${eventName}-v${eventEmail.contentHash}`,
      objectTypeName: props.eventObjectTypeName,
      description: `${pack.displayName}: ${event.name}`,
      segmentFilter: eventSend.segmentDefinitionName,
      eventTriggerConditions: [{
        logicalOperator: 'ALL',
        eventTriggerDimensions: [{ objectAttributes: [
          { fieldName: 'sport', comparisonOperator: 'INCLUSIVE', values: [sport] },
          { fieldName: 'event_type', comparisonOperator: 'INCLUSIVE', values: [event.eventType] },
        ] }],
      }],
      eventTriggerLimits: {
        eventExpiration: 900000,
        periods: [{ maxInvocationsPerProfile: 1, unit: 'DAYS', value: 1 }],
      },
      tags: this.tags(),
    });
    trigger.node.addDependency(props.eventObjectType);
    trigger.addResourceDependency(eventSend);
    const domainArn = Stack.of(this).formatArn({ service: 'profile', resource: 'domains', resourceName: props.domainName });
    const eventCampaign = new connectcampaignsv2.CfnCampaign(this, `EventCampaign${eventEmail.contentHash}`, {
      name: `${eventName}-v${eventEmail.contentHash}`,
      connectInstanceId: instance.attrId,
      type: 'MANAGED',
      connectCampaignFlowArn: eventEmail.flowVersionArn,
      source: { eventTrigger: { customerProfilesDomainArn: domainArn } },
      schedule: DORMANT,
      channelSubtypeConfig: this.emailChannel(eventEmail.templateVersionArn),
      tags: this.campaignTags('DormantUntilConfirmed'),
    });
    eventCampaign.node.addDependency(...eventEmail.dependency);
    // Event-trigger integrations accept only the destination URI and trigger names.
    const integration = new customerprofiles.CfnIntegration(this, `EventIntegration${eventEmail.contentHash}`, {
      domainName: props.domainName,
      uri: eventCampaign.attrArn,
      eventTriggerNames: [trigger.eventTriggerName],
      tags: this.tags(),
    });
    integration.addResourceDependency(trigger);
    integration.addResourceDependency(eventCampaign);
    this.eventCampaignArn = eventCampaign.attrArn;

    // 3. Push audience for the shared push lane.
    const pushName = `${sport}-${push.slug}`;
    this.segment('PushBusinessSegment', pushName, `${pack.displayName}: ${push.name}`, push.description, 'push', push.audience);
    this.segment('PushSendSegment', `${pushName}-send`, `${pack.displayName}: ${push.name} (send)`,
      `${push.description}, limited to demo recipient ${push.hero}`, 'push', push.audience, push.hero);
  }

  private segment(id: string, name: string, displayName: string, description: string,
    channel: 'email' | 'push', audience: Audience, hero?: number) {
    const attributes: Record<string, { dimensionType: string; values: string[] }> = {
      sport: { dimensionType: 'INCLUSIVE', values: [this.props.sport] },
      [`can_${channel}_marketing`]: { dimensionType: 'INCLUSIVE', values: ['true'] },
    };
    for (const [key, values] of Object.entries(audience)) attributes[key] = { dimensionType: 'INCLUSIVE', values };
    if (hero !== undefined) {
      attributes.is_demo_recipient = { dimensionType: 'INCLUSIVE', values: ['true'] };
      attributes.hero = { dimensionType: 'INCLUSIVE', values: [String(hero)] };
    }
    return new customerprofiles.CfnSegmentDefinition(this, id, {
      domainName: this.props.domainName,
      segmentDefinitionName: name,
      displayName,
      description: description.slice(0, 1000),
      segmentGroups: {
        include: 'ALL',
        groups: [{ type: 'ALL', dimensions: [{ profileAttributes: { attributes } }] }],
      },
      tags: this.tags(),
    });
  }

  /** A message template, its published version, a CAMPAIGN flow that sends it, and the flow version. */
  private emailFlow(prefix: string, name: string, label: string, content: EmailContent) {
    const { config, templates, instance } = this.props;
    const rendered = renderEmail(this.pack, name.slice(this.props.sport.length + 1), content);
    const template = new wisdom.CfnMessageTemplate(this, `${prefix}Template`, {
      knowledgeBaseArn: templates.attrKnowledgeBaseArn,
      name: `${name}-email`,
      channelSubtype: 'EMAIL',
      language: 'en_US',
      description: `${label} (sample)`,
      content: {
        emailMessageTemplateContent: {
          subject: rendered.subject,
          headers: [],
          // Rendered from the sport pack by lib/email-template.ts; pack text is escaped there.
          body: { plainText: { content: rendered.plainText }, html: { content: rendered.html } },
        },
      },
      tags: this.tags(),
    });
    // A published version is a snapshot, so new content needs a new version. The content hash in
    // the logical ID makes CloudFormation publish one, and the flow and campaign move to it.
    const contentHash = createHash('sha256').update(JSON.stringify(rendered)).digest('hex').slice(0, 8);
    const templateVersion = new wisdom.CfnMessageTemplateVersion(this, `${prefix}TemplateVersion${contentHash}`, {
      messageTemplateArn: template.attrMessageTemplateArn,
    });
    // Keep a superseded version: a published flow version that still names it must keep rendering
    // until its campaign is replaced. The knowledge base removes it when the stack is destroyed.
    templateVersion.applyRemovalPolicy(RemovalPolicy.RETAIN);
    const flow = new connect.CfnContactFlow(this, `${prefix}Flow`, {
      instanceArn: instance.attrArn,
      name: `${config.deploymentName}-${name}-email`,
      type: 'CAMPAIGN',
      description: `Sample journey: send the ${label.toLowerCase()} email once`,
      content: Stack.of(this).toJsonString({
        Version: '2019-10-30',
        StartAction: 'SendEmail',
        Actions: [
          {
            Identifier: 'SendEmail',
            Type: 'SendOutboundEmail',
            Parameters: {
              EmailMessage: {
                MessageSourceType: 'TEMPLATE',
                TemplatedMessage: {
                  WisdomKnowledgeBaseArn: templates.attrKnowledgeBaseArn,
                  WisdomMessageTemplateArn: templateVersion.attrMessageTemplateVersionArn,
                },
              },
              FromEmailAddress: { EmailAddress: this.props.senderAddress },
            },
            Transitions: { NextAction: 'EndFlow', Conditions: [], Errors: [{ NextAction: 'EndFlow', ErrorType: 'NoMatchingError' }] },
          },
          { Identifier: 'EndFlow', Type: 'EndFlowExecution', Parameters: {} },
        ],
      }),
      tags: this.tags(),
    });
    flow.node.addDependency(this.props.sender);
    // The campaign runs a published flow version, which is also a snapshot: it names one template
    // version. The same content hash makes a template change publish a new flow version too, or the
    // campaign would keep sending a template version that no longer exists.
    const flowVersion = new connect.CfnContactFlowVersion(this, `${prefix}FlowVersion${contentHash}`, {
      contactFlowId: flow.attrContactFlowArn,
      description: `Published by CDK for template content ${contentHash}`,
    });
    return {
      contentHash,
      templateVersionArn: templateVersion.attrMessageTemplateVersionArn,
      flowVersionArn: flowVersion.attrContactFlowVersionArn,
      dependency: [templateVersion, flowVersion] as IDependable[],
    };
  }

  private emailChannel(templateVersionArn: string) {
    return {
      email: {
        capacity: 1,
        outboundMode: { agentlessConfig: {} },
        defaultOutboundConfig: {
          connectSourceEmailAddress: this.props.senderAddress,
          sourceEmailAddressDisplayName: 'Unified Fan Experience sample',
          wisdomTemplateArn: templateVersionArn,
        },
      },
    };
  }

  private tags() {
    return Object.entries(this.props.config.tags).map(([key, value]) => ({ key, value }));
  }

  private campaignTags(safety: string) {
    return [...this.tags(), { key: 'owner', value: this.props.instance.attrArn }, { key: 'Safety', value: safety },
      { key: 'Sport', value: this.props.sport }];
  }
}
