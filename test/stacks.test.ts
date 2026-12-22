// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { strict as assert } from 'node:assert';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import * as path from 'node:path';
import { test } from 'node:test';
import { App, Stack } from 'aws-cdk-lib';
import { Template } from 'aws-cdk-lib/assertions';
import { AwsSolutionsChecks } from 'cdk-nag';
import { loadConfig } from '../lib/config';
import { EngagementStack } from '../lib/engagement-stack';
import { FoundationStack } from '../lib/foundation-stack';
import { IdentityStack } from '../lib/identity-stack';
import { LoadTestStack } from '../lib/load-test-stack';
import { fieldsHash, loadIdentityContract } from '../lib/identity-contract';
import { REVIEWED_FINDINGS } from '../lib/nag';
import { DEFAULT_PIPELINE_LIMITS, pipelineLimits } from '../lib/fan-pipeline';
import { DEFAULT_PUSH_LIMITS, pushJourneyConfig, pushLimits, snapshotPrefix } from '../lib/push-channel';
import { escapeHtml } from '../lib/journeys';
import { renderEmail } from '../lib/email-template';
import { SPORTS, catalogItems, loadPack, selectSports, title } from '../lib/sports';

function synth(deploymentName = 'fan360', createPredictiveModel = true) {
  const outdir = mkdtempSync(path.join(tmpdir(), 'fan360-'));
  const app = new App({ outdir });
  const config = loadConfig({ deploymentName, account: '111122223333', region: 'us-east-1' });
  const env = { account: config.account, region: config.region };
  const foundation = new FoundationStack(app, 'Foundation', { env, config });
  const engagement = new EngagementStack(app, 'Engagement', {
    env, config, key: foundation.key, dataBucket: foundation.dataBucket, createPredictiveModel,
  });
  const identity = new IdentityStack(app, 'Identity', { env, config, key: foundation.key, dataBucket: foundation.dataBucket, sports: [...SPORTS] });
  const loadTest = new LoadTestStack(app, 'LoadTest', { env, config, key: foundation.key, dataBucket: foundation.dataBucket, sports: [...SPORTS] });
  app.synth();
  // Run the pack directly: findings come back as data, so reviewed exceptions are not printed as errors.
  const violations = new AwsSolutionsChecks().validateScope(app).violations;
  return { config, violations, stacks: [foundation, engagement, identity] as Stack[], loadTest };
}

const { config, violations, stacks, loadTest } = synth();

const templates = stacks.map((s) => Template.fromStack(s));

test('AWS Solutions (cdk-nag) checks pass with only reviewed exceptions', () => {
  assert.ok(violations.length > 0, 'the pack ran');
  const unreviewed = violations.flatMap((v) => v.violatingResources
    .filter((c) => !REVIEWED_FINDINGS.some((r) => r.path.test(c.constructPath ?? "") && r.finding.test(v.ruleName)))
    .map((c) => `${v.ruleName} ${c.constructPath}`));
  assert.deepEqual(unreviewed, []);
});

test('the Connect instance alias is stable for the same inputs and differs per deployment', () => {
  assert.equal(config.connectInstanceAlias, synth().config.connectInstanceAlias);
  assert.notEqual(config.connectInstanceAlias, synth('club2').config.connectInstanceAlias);
  assert.match(config.connectInstanceAlias, /^fan360-[0-9a-f]{8}$/);
});

test('the Customer Profiles domain name is one Connect is allowed to use', () => {
  assert.match(config.customerProfilesDomainName, /^amazon-connect-/);
});

test('unsupported Regions and bad names are refused', () => {
  assert.throws(() => loadConfig({ account: '111122223333', region: 'ap-south-1' }), /not supported/);
  assert.throws(() => loadConfig({ deploymentName: 'Bad_Name', account: '111122223333', region: 'us-east-1' }), /deploymentName/);
});

test('nothing is reachable from the internet', () => {
  const forbidden = [
    'AWS::ApiGateway::RestApi', 'AWS::ApiGatewayV2::Api', 'AWS::Lambda::Url', 'AWS::CloudFront::Distribution',
    'AWS::ElasticLoadBalancingV2::LoadBalancer', 'AWS::EC2::SecurityGroupIngress',
  ];
  for (const t of templates) {
    for (const type of forbidden) assert.equal(Object.keys(t.findResources(type)).length, 0, type);
    for (const [id, bucket] of Object.entries(t.findResources('AWS::S3::Bucket'))) {
      const pab = bucket.Properties?.PublicAccessBlockConfiguration;
      assert.ok(pab && pab.BlockPublicAcls && pab.BlockPublicPolicy && pab.IgnorePublicAcls && pab.RestrictPublicBuckets, id);
    }
  }
});

const LAMBDA_SERVICE = 'lambda.amazonaws.com';

/** The service principals a role trust policy names, read from its statements rather than its text. */
function trustedServices(doc: { Statement?: { Principal?: { Service?: string | string[] } }[] }): string[] {
  return (doc.Statement ?? []).flatMap((st) => {
    const service = st.Principal?.Service;
    return service === undefined ? [] : Array.isArray(service) ? service : [service];
  });
}

test('no Lambda function can invoke Lambda functions', () => {
  for (const t of templates) {
    const lambdaRoles = new Set(Object.entries(t.findResources('AWS::IAM::Role'))
      .filter(([, role]) => trustedServices(role.Properties.AssumeRolePolicyDocument).some((service) => service === LAMBDA_SERVICE))
      .map(([id]) => id));
    for (const [id, policy] of Object.entries(t.findResources('AWS::IAM::Policy'))) {
      if (/Providerframework/.test(id)) continue; // CDK Provider wrapper invokes its dedicated handler only.
      const attached = (policy.Properties.Roles ?? []).some((role: { Ref?: string }) => role.Ref && lambdaRoles.has(role.Ref));
      if (!attached) continue;
      const actions = JSON.stringify(policy.Properties?.PolicyDocument?.Statement ?? []);
      assert.ok(!/lambda:InvokeFunction|lambda:\*/.test(actions), `${id} grants lambda invoke to a Lambda role`);
    }
  }
});

test('every segment honours a preference, and send segments reach demo recipients only', () => {
  const segments = Object.values(templates[1]!.findResources('AWS::CustomerProfiles::SegmentDefinition'));
  assert.ok(segments.length > 0);
  for (const s of segments) {
    const name = String(s.Properties.SegmentDefinitionName);
    const rules = JSON.stringify(s.Properties.SegmentGroups ?? {});
    assert.match(rules, /"can_(email|sms|push)_(marketing|partner_offers)"/, `${name} has no preference rule`);
    if (name.endsWith('-send')) assert.match(rules, /"is_demo_recipient".*"true"/, `${name} can reach real fans`);
  }
});

const segmentsByName = () => Object.fromEntries(Object.values(templates[1]!.findResources('AWS::CustomerProfiles::SegmentDefinition'))
  .map((s) => [String(s.Properties.SegmentDefinitionName), JSON.stringify(s.Properties.SegmentGroups)]));

test('every sport pack deploys the same three journey shapes', () => {
  const engagement = templates[1]!;
  const segments = segmentsByName();
  const campaigns = Object.values(engagement.findResources('AWS::ConnectCampaignsV2::Campaign'));
  const triggers = Object.values(engagement.findResources('AWS::CustomerProfiles::EventTrigger'));
  assert.equal(campaigns.length, SPORTS.length * 2);
  assert.equal(triggers.length, SPORTS.length);
  for (const sport of SPORTS) {
    const { scheduled, event, push } = loadPack(sport).journeys;
    for (const [journey, channel] of [[scheduled, 'email'], [event, 'email'], [push, 'push']] as const) {
      const name = `${sport}-${journey.slug}`;
      assert.ok(segments[name], `${name} business segment`);
      assert.match(segments[name]!, new RegExp(`"sport".*"${sport}"`));
      assert.match(segments[name]!, new RegExp(`"can_${channel}_marketing".*"true"`));
      assert.match(segments[`${name}-send`]!, new RegExp(`"hero".*"${journey.hero}"`), `${name}-send hero`);
    }
  }
});

test('scheduled campaigns are dormant, rate-limited and sourced only from send segments', () => {
  const campaigns = Object.values(templates[1]!.findResources('AWS::ConnectCampaignsV2::Campaign'));
  for (const sport of SPORTS) {
    const name = `${sport}-${loadPack(sport).journeys.scheduled.slug}`;
    const campaign = campaigns.find((c) => new RegExp(`^${name}-v[0-9a-f]{8}$`).test(c.Properties.Name));
    assert.ok(campaign, name);
    assert.equal(campaign.Properties.Type, 'MANAGED');
    assert.equal(campaign.Properties.Schedule.StartTime, '2099-01-01T00:00:00Z');
    assert.equal(campaign.Properties.Schedule.RefreshFrequency, 'PT1H');
    assert.equal(campaign.Properties.EntryLimitsConfig.MaxEntryCount, 1);
    assert.match(JSON.stringify(campaign.Properties.Source), new RegExp(`${title(sport)}JourneysScheduledSendSegment`));
    assert.ok(campaign.Properties.ChannelSubtypeConfig.Email, 'email channel configured');
  }
});

test('event journeys are triggered by FanEvent, preference-gated and dormant', () => {
  const engagement = templates[1]!;
  const objects = Object.values(engagement.findResources('AWS::CustomerProfiles::ObjectType'));
  const fanEvent = objects.find((o) => o.Properties.ObjectTypeName === 'FanEvent');
  assert.ok(fanEvent, 'FanEvent object type');
  assert.match(JSON.stringify(fanEvent.Properties.Keys), /"fan_id".*"PROFILE"/);
  assert.match(JSON.stringify(fanEvent.Properties.Keys), /"event_id".*"UNIQUE"/);
  assert.equal(fanEvent.Properties.AllowProfileCreation, false);

  const triggers = Object.values(engagement.findResources('AWS::CustomerProfiles::EventTrigger'));
  const campaigns = Object.values(engagement.findResources('AWS::ConnectCampaignsV2::Campaign'));
  const integrations = Object.values(engagement.findResources('AWS::CustomerProfiles::Integration'));
  for (const sport of SPORTS) {
    const event = loadPack(sport).journeys.event;
    const name = `${sport}-${event.slug}`;
    const trigger = triggers.find((t) => new RegExp(`^${name}-v[0-9a-f]{8}$`).test(t.Properties.EventTriggerName));
    assert.ok(trigger, `${name} trigger`);
    assert.equal(trigger.Properties.ObjectTypeName, 'FanEvent');
    assert.equal(trigger.Properties.SegmentFilter, `${name}-send`);
    const conditions = JSON.stringify(trigger.Properties.EventTriggerConditions);
    assert.match(conditions, new RegExp(`"sport".*"${sport}"`));
    assert.match(conditions, new RegExp(`"event_type".*"${event.eventType}"`));
    assert.equal(trigger.Properties.EventTriggerLimits.EventExpiration, 900000);
    assert.equal(trigger.Properties.EventTriggerLimits.Periods[0].MaxInvocationsPerProfile, 1);

    const campaign = campaigns.find((c) => new RegExp(`^${name}-v[0-9a-f]{8}$`).test(c.Properties.Name));
    assert.ok(campaign, `${name} campaign`);
    assert.equal(campaign.Properties.Schedule.StartTime, '2099-01-01T00:00:00Z');
    assert.equal(campaign.Properties.EntryLimitsConfig, undefined);
    assert.ok(campaign.Properties.Source.EventTrigger.CustomerProfilesDomainArn);

    const integration = integrations.find((i) => JSON.stringify(i.Properties.Uri).includes(`${title(sport)}JourneysEventCampaign`));
    assert.ok(integration, `${name} integration`);
    assert.deepEqual(integration.Properties.EventTriggerNames, [trigger!.Properties.EventTriggerName]);
    assert.equal(integration.Properties.ObjectTypeName, undefined);
  }
});

test('the shared push lane is bounded, encrypted, dry-run and serves every sport', () => {
  const keys = Object.values(templates[0]!.findResources('AWS::KMS::Key'));
  const keyPolicy = JSON.stringify(keys[0]!.Properties.KeyPolicy);
  assert.match(keyPolicy, /logs\.us-east-1\.amazonaws\.com/);
  assert.match(keyPolicy, /kms:EncryptionContext:aws:logs:arn/);
  assert.match(keyPolicy, /fan360-\*/);

  const engagement = templates[1]!;
  const objects = Object.values(engagement.findResources('AWS::CustomerProfiles::ObjectType'));
  assert.ok(objects.find((o) => o.Properties.ObjectTypeName === 'FanDevice'), 'FanDevice object type');
  const interaction = objects.find((o) => o.Properties.ObjectTypeName === 'FanInteraction');
  assert.equal(interaction?.Properties.TemplateId, 'WebAnalytics-Clickstream');

  const catalogs = Object.values(engagement.findResources('AWS::CustomerProfiles::DomainObjectType'));
  assert.equal(catalogs.length, 1, 'one catalog for every sport');
  const fields = catalogs[0]!.Properties.Fields;
  assert.equal(catalogs[0]!.Properties.ObjectTypeName, 'FanItemCatalog');
  assert.equal(fields.item_id.Target, '_catalogItem.Id');
  assert.equal(fields.sport.Target, '_catalogItem.Attributes.sport');
  assert.equal(fields.name.FeatureType, undefined);
  assert.equal(fields.category.FeatureType, 'CATEGORICAL');
  assert.equal(fields.venue.FeatureType, 'TEXTUAL');

  const schemas = Object.values(engagement.findResources('AWS::CustomerProfiles::RecommenderSchema'));
  assert.equal(schemas.length, 1);
  for (const field of schemas[0]!.Properties.Fields._catalogItem) {
    assert.equal(field.ContentType, undefined);
    assert.equal(field.FeatureType, undefined);
  }
  // Created by a custom resource that does not wait for training (it can exceed an hour).
  assert.equal(Object.keys(engagement.findResources('AWS::CustomerProfiles::Recommender')).length, 0);
  const recommenders = Object.values(engagement.findResources('AWS::CloudFormation::CustomResource'))
    .filter((r) => r.Properties.RecommenderName !== undefined);
  assert.equal(recommenders.length, 1, 'one recommender for the domain');
  assert.equal(recommenders[0]!.Properties.RecommenderRecipeName, 'recommended-for-you');
  const providers = Object.values(engagement.findResources('AWS::Lambda::Function'))
    .filter((f) => f.Properties.Description === 'Creates the Predictive Insights recommender without waiting for training');
  assert.equal(providers.length, 1);

  // The sender address waits until Amazon SES reports the Connect email domain verified.
  const domainWait = Object.values(engagement.findResources('AWS::Lambda::Function'))
    .find((f) => f.Properties.Handler === 'index.isComplete' && /email domain/.test(f.Properties.Description));
  assert.ok(domainWait, 'an isComplete check on the email domain');
  const senders = engagement.findResources('AWS::Connect::EmailAddress');
  const [sender] = Object.values(senders);
  const association = Object.entries(engagement.findResources('AWS::CloudFormation::CustomResource'))
    .find(([, r]) => r.Properties.Domain !== undefined && r.Properties.IdentityArn !== undefined);
  assert.ok(association && (sender!.DependsOn as string[]).includes(association[0]), 'the sender waits for the verified domain');

  const roles = Object.values(engagement.findResources('AWS::IAM::Role'));
  const snapshotRole = roles.find((r) => r.Properties.Description?.includes('send-segment snapshots'));
  assert.ok(snapshotRole, 'snapshot role');
  assert.equal(snapshotRole.Properties.AssumeRolePolicyDocument.Statement[0].Principal.Service, 'profile.amazonaws.com');
  const snapshotPolicy = JSON.stringify(Object.values(engagement.findResources('AWS::IAM::Policy'))
    .find((p) => JSON.stringify(p.Properties.Roles).includes('PushSnapshotRole'))!.Properties.PolicyDocument);
  for (const sport of SPORTS) assert.ok(snapshotPolicy.includes(`${snapshotPrefix(sport)}/*`), `${sport} snapshot prefix`);
  assert.ok(!snapshotPolicy.includes('segment-snapshots/*'), 'no whole-folder snapshot access');

  const outbox = Object.values(engagement.findResources('AWS::DynamoDB::Table')).find((t) => t.Properties.TableName === 'fan360-push-outbox');
  assert.equal(outbox?.Properties.SSESpecification.SSEType, 'KMS');
  assert.equal(outbox?.Properties.PointInTimeRecoverySpecification.PointInTimeRecoveryEnabled, true);

  const worker = Object.values(engagement.findResources('AWS::Lambda::Function')).find((f) => f.Properties.FunctionName === 'fan360-push-worker');
  assert.ok(worker, 'push worker');
  assert.equal(worker.Properties.Environment.Variables.PUSH_ENABLED, 'false');
  assert.equal(worker.Properties.Environment.Variables.ALLOWED_TOKEN_SHA256, '');
  assert.equal(worker.Properties.ReservedConcurrentExecutions, 5);

  const journeys = pushJourneyConfig(SPORTS);
  for (const sport of SPORTS) assert.ok(journeys[sport]!.candidates.length > 0, `${sport} has push candidates`);

  const machine = Object.values(engagement.findResources('AWS::StepFunctions::StateMachine')).find((m) => m.Properties.StateMachineName === 'fan360-push-lane');
  const definition = JSON.stringify(machine?.Properties.DefinitionString);
  assert.match(definition, /DISTRIBUTED/);
  assert.match(definition, /FanCapExceeded/);
  // Batched: the workflow reads the snapshot files from S3; the caller passes only their location.
  for (const part of ['"InputType\\":\\"JSONL', '"MaxItemsPerBatch\\":25', '"MaxConcurrency\\":5', '"ExecutionType\\":\\"EXPRESS', 'count > 100']) {
    assert.ok(definition.includes(part), part);
  }
  assert.doesNotMatch(definition, /MaxConcurrencyPath|MaxItemsPerBatchPath/, 'the caller cannot raise the limits');
  assert.equal(worker.Properties.Handler, 'index.batchHandler');
});

test('push limits come only from deploy-time settings and are validated', () => {
  assert.deepEqual(pushLimits(), DEFAULT_PUSH_LIMITS);
  assert.deepEqual(pushLimits({ maxFans: '50000', concurrency: '20', batchSize: '50' }), { maxFans: 50000, concurrency: 20, batchSize: 50 });
  for (const bad of [{ maxFans: '0' }, { concurrency: '2.5' }, { batchSize: 'many' }, { concurrency: 5000 }]) {
    assert.throws(() => pushLimits(bad), /Push limit/);
  }
});

test('the catalog the stack recommends from is the catalog the generator writes', () => {
  const out = mkdtempSync(path.join(tmpdir(), 'fan360-gen-'));
  execFileSync('python3', [path.join(__dirname, '..', '..', 'data-generator', 'generate.py'), '--sport', 'all', '--out', out]);
  for (const sport of SPORTS) {
    const generated = readFileSync(path.join(out, sport, 'items.csv'), 'utf8').trim().split('\n').slice(1).map((l) => l.split(',')[0]);
    assert.deepEqual(catalogItems(loadPack(sport)).map((i) => i.item_id), generated, sport);
  }
});

test('the Predictive Insights bootstrap stage omits only schema and recommender', () => {
  const scaffold = Template.fromStack(synth('stage', false).stacks[1]!);
  assert.equal(Object.keys(scaffold.findResources('AWS::CustomerProfiles::RecommenderSchema')).length, 0);
  assert.equal(Object.values(scaffold.findResources('AWS::CloudFormation::CustomResource')).filter((r) => r.Properties.RecommenderName).length, 0);
  assert.equal(Object.keys(scaffold.findResources('AWS::CustomerProfiles::DomainObjectType')).length, 1);
  assert.equal(Object.keys(scaffold.findResources('AWS::CustomerProfiles::Integration')).length, 2 + SPORTS.length);
  const worker = Object.values(scaffold.findResources('AWS::Lambda::Function')).find((f) => f.Properties.FunctionName === 'stage-push-worker');
  assert.equal(worker?.Properties.Environment.Variables.PUSH_ENABLED, 'false');
});

test('the catalog migration stage removes the catalog, schema and recommender only', () => {
  const app = new App({ outdir: mkdtempSync(path.join(tmpdir(), 'fan360-')) });
  const cfg = loadConfig({ deploymentName: 'move', account: '111122223333', region: 'us-east-1' });
  const env = { account: cfg.account, region: cfg.region };
  const foundation = new FoundationStack(app, 'Foundation', { env, config: cfg });
  const engagement = new EngagementStack(app, 'Engagement', { env, config: cfg, key: foundation.key, dataBucket: foundation.dataBucket, createItemCatalog: false });
  const t = Template.fromStack(engagement);
  for (const type of ['AWS::CustomerProfiles::DomainObjectType', 'AWS::CustomerProfiles::RecommenderSchema']) {
    assert.equal(Object.keys(t.findResources(type)).length, 0, type);
  }
  assert.equal(Object.values(t.findResources('AWS::CloudFormation::CustomResource')).filter((r) => r.Properties.RecommenderName).length, 0);
  assert.equal(Object.keys(t.findResources('AWS::ConnectCampaignsV2::Campaign')).length, SPORTS.length * 2);
  assert.ok(Object.values(t.findResources('AWS::Lambda::Function')).some((f) => f.Properties.FunctionName === 'move-push-worker'));
});

test('selectSports reads one sport, a list, or every pack', () => {
  assert.deepEqual(selectSports(undefined), [...SPORTS]);
  assert.deepEqual(selectSports('all'), [...SPORTS]);
  assert.deepEqual(selectSports('football,rugby'), ['rugby', 'football']);
  assert.throws(() => selectSports('netball'), /Unknown sport netball/);
});

test('the Engagement stack records which sports it deployed', () => {
  const app = new App({ outdir: mkdtempSync(path.join(tmpdir(), 'fan360-')) });
  const cfg = loadConfig({ deploymentName: 'solo', account: '111122223333', region: 'us-east-1' });
  const env = { account: cfg.account, region: cfg.region };
  const foundation = new FoundationStack(app, 'Foundation', { env, config: cfg });
  const engagement = new EngagementStack(app, 'Engagement', { env, config: cfg, key: foundation.key, dataBucket: foundation.dataBucket, sports: ['rugby'] });
  const outputs = Template.fromStack(engagement).findOutputs('Sports');
  assert.equal(Object.values(outputs)[0]!.Value, 'rugby');
});

test('a deployment can choose its sport packs', () => {
  const app = new App({ outdir: mkdtempSync(path.join(tmpdir(), 'fan360-')) });
  const cfg = loadConfig({ deploymentName: 'solo', account: '111122223333', region: 'us-east-1' });
  const env = { account: cfg.account, region: cfg.region };
  const foundation = new FoundationStack(app, 'Foundation', { env, config: cfg });
  const engagement = new EngagementStack(app, 'Engagement', { env, config: cfg, key: foundation.key, dataBucket: foundation.dataBucket, sports: ['rugby'] });
  const t = Template.fromStack(engagement);
  assert.equal(Object.keys(t.findResources('AWS::ConnectCampaignsV2::Campaign')).length, 2);
  const names = Object.values(t.findResources('AWS::CustomerProfiles::SegmentDefinition')).map((s) => String(s.Properties.SegmentDefinitionName));
  assert.ok(names.every((n) => n.startsWith('rugby-')), names.join(','));
});

type Statement = { Effect: string; Action: string | string[]; Resource?: unknown; Sid?: string };
const allowedActions = (statements: Statement[]) => statements.filter((s) => s.Effect === 'Allow')
  .flatMap((s) => (Array.isArray(s.Action) ? s.Action : [s.Action]));

test('deployed roles cannot start an outbound campaign', () => {
  for (const t of templates) {
    for (const [id, policy] of Object.entries(t.findResources('AWS::IAM::Policy'))) {
      const actions = allowedActions(policy.Properties?.PolicyDocument?.Statement ?? []);
      assert.ok(!actions.some((a) => /^connect-campaigns:(StartCampaign|\*)$/.test(a)), `${id} can start a campaign`);
    }
  }
});

test('the console operator role can read and dry-run, and cannot start a campaign or send anything', () => {
  const engagement = templates[1]!;
  const roles = engagement.findResources('AWS::IAM::Role', { Properties: { RoleName: 'Fan360ConsoleOperator' } });
  assert.equal(Object.keys(roles).length, 1, 'one operator role');
  const [roleId, role] = Object.entries(roles)[0]!;
  // Only principals in this account can assume it, for at most an hour.
  assert.equal(role.Properties.MaxSessionDuration, 3600);
  assert.doesNotMatch(JSON.stringify(role.Properties.AssumeRolePolicyDocument), /Service|"\*"/);
  const policies = Object.values(engagement.findResources('AWS::IAM::Policy'))
    .filter((p) => (p.Properties.Roles ?? []).some((r: { Ref?: string }) => r.Ref === roleId));
  const statements: Statement[] = policies.flatMap((p) => p.Properties.PolicyDocument.Statement);
  const allowed = allowedActions(statements);
  for (const forbidden of ['connect-campaigns:StartCampaign', 'mobiletargeting:SendMessages', 'ses:SendEmail',
    'connect:SendOutboundEmail', 'profile:PutProfileObject', 'connect-campaigns:UpdateCampaignSchedule']) {
    const [service] = forbidden.split(':');
    assert.ok(!allowed.some((a) => a === forbidden || a === `${service}:*` || a === '*'), `operator may call ${forbidden}`);
  }
  assert.ok(!allowed.some((a) => a.endsWith(':*') || a === '*'), 'no wildcard actions');
  const deny = statements.find((s) => s.Effect === 'Deny');
  assert.ok(deny, 'explicit deny present');
  const denied = Array.isArray(deny!.Action) ? deny!.Action : [deny!.Action];
  for (const a of ['connect-campaigns:StartCampaign', 'mobiletargeting:SendMessages']) assert.ok(denied.includes(a), `${a} denied`);
  // It can run the dry-run paths.
  for (const a of ['profile:CreateSegmentEstimate', 'profile:CreateSegmentSnapshot', 'states:StartExecution',
    'connect-campaigns:GetCampaignState', 'dynamodb:Query']) assert.ok(allowed.includes(a), `${a} allowed`);
});

test('the identity workflows are built from the identity contract', () => {
  const contract = loadIdentityContract();
  const identity = templates[2]!;
  const workflows = Object.values(identity.findResources('AWS::EntityResolution::MatchingWorkflow'));
  assert.equal(workflows.length, SPORTS.length);
  for (const w of workflows) {
    const rules = w.Properties.ResolutionTechniques.RuleBasedProperties.Rules;
    assert.deepEqual(rules.map((r: { RuleName: string }) => r.RuleName), contract.rules.map((r) => r.name));
    assert.ok(rules.some((r: { MatchingKeys: string[] }) => r.MatchingKeys.includes('date_of_birth')), 'a date of birth rule');
    // Date of birth matches but never leaves Entity Resolution in clear text.
    const out = w.Properties.OutputSourceConfig[0].Output;
    assert.equal(out.find((o: { Name: string }) => o.Name === 'date_of_birth').Hashed, true);
    assert.equal(out.find((o: { Name: string }) => o.Name === 'email').Hashed, false);
  }
  const [schema] = Object.values(identity.findResources('AWS::EntityResolution::SchemaMapping'));
  assert.match(schema!.Properties.SchemaName, new RegExp(`-${fieldsHash(contract)}$`));
  assert.deepEqual(schema!.Properties.MappedInputFields.map((f: { FieldName: string }) => f.FieldName), contract.fields.map((f) => f.name));
  const [table] = Object.values(identity.findResources('AWS::Glue::Table'));
  assert.deepEqual(table!.Properties.TableInput.StorageDescriptor.Columns.map((c: { Name: string }) => c.Name), contract.fields.map((f) => f.name));
});

test('a bad identity contract is refused with a reason', () => {
  const dir = mkdtempSync(path.join(tmpdir(), 'contract-'));
  const file = path.join(dir, 'identity.json');
  const base = JSON.parse(readFileSync(path.join(__dirname, '..', '..', 'config', 'identity.json'), 'utf8'));
  writeFileSync(file, JSON.stringify({ ...base, rules: [{ name: 'Bad', matchingKeys: ['shoe_size'], why: 'x' }] }));
  assert.throws(() => loadIdentityContract(file), /shoe_size, which is not a match key/);
  writeFileSync(file, JSON.stringify({ ...base, fields: base.fields.filter((f: { name: string }) => f.name !== 'record_id') }));
  assert.throws(() => loadIdentityContract(file), /record_id is required/);
});

test('fans and stacks see the Unified Fan Experience name, not the old working name', () => {
  for (const t of templates) {
    const text = JSON.stringify(t.toJSON());
    assert.doesNotMatch(text, /Fan ?360 sample/i);
  }
  const email = JSON.stringify(templates[1]!.findResources('AWS::Wisdom::MessageTemplate'));
  assert.match(email, /Unified Fan Experience sample/);
});

test('sport pack text is escaped in HTML email bodies', () => {
  assert.equal(escapeHtml('<b>"Rain" & \'wind\'</b>'), '&lt;b&gt;&quot;Rain&quot; &amp; &#39;wind&#39;&lt;/b&gt;');
  const pack = loadPack('cricket');
  const hostile = '<script>alert(1)</script><img src=x onerror=alert(2)>';
  const out = renderEmail({ ...pack, competition: hostile }, 'winback', {
    subject: 's', body: hostile, eyebrow: hostile, headline: hostile, cta: hostile, details: [[hostile, hostile]],
  });
  assert.doesNotMatch(out.html, /<script|<img/i, 'pack text never becomes markup');
  assert.ok(out.html.split('&lt;script&gt;').length > 5, 'every field was escaped, not dropped');
});

test('every journey email is Outlook-safe, branded, personalised and complete', () => {
  const bodies = Object.values(templates[1]!.findResources('AWS::Wisdom::MessageTemplate'))
    .map((t) => t.Properties.Content.EmailMessageTemplateContent.Body);
  assert.equal(bodies.length, SPORTS.length * 2);
  for (const body of bodies) {
    const html = body.Html.Content as string;
    const text = body.PlainText.Content as string;
    assert.match(html, /\{\{Attributes\.Customer\.FirstName\}\}/, 'Connect personalises it');
    assert.match(html, /role="presentation"/, 'table layout');
    assert.doesNotMatch(html, /gradient|<style|<script|position:\s*absolute/i, 'no gradients, style blocks or scripts');
    assert.match(html, /#5724FF/, 'Builder Violet button');
    assert.match(html, /href="https:\/\/example\.com\//, 'the button links to a reserved example.com address');
    assert.match(html, /said yes to marketing email/, 'says why the fan received it');
    assert.match(html, /Unified Fan Experience sample/, 'carries the sample notice');
    assert.match(text, /\{\{Attributes\.Customer\.FirstName\}\}/, 'plain text part is personalised too');
    assert.ok(Buffer.byteLength(html) < 100_000, 'small enough for every mail client');
  }
});

test('changing an email publishes a new template version that the flow and campaign use', () => {
  const t = templates[1]!;
  const versions = t.findResources('AWS::Wisdom::MessageTemplateVersion');
  assert.equal(Object.keys(versions).length, SPORTS.length * 2);
  for (const id of Object.keys(versions)) assert.match(id, /TemplateVersion[0-9a-f]{8}/, 'version ID carries a content hash');
  // The flow version the campaign runs is a snapshot naming one template version, so it must be
  // republished with the template. Both IDs carry the same hash.
  const flowVersions = Object.keys(t.findResources('AWS::Connect::ContactFlowVersion'));
  assert.equal(flowVersions.length, SPORTS.length * 2);
  for (const id of Object.keys(versions)) {
    const hash = id.match(/TemplateVersion([0-9a-f]{8})/)![1];
    assert.ok(flowVersions.some((f) => f.includes(`FlowVersion${hash}`)), `a flow version is republished with template ${hash}`);
  }
  // A run campaign cannot be updated, so campaigns are replaced with the content, and old template
  // versions are retained until nothing references them.
  for (const id of Object.keys(t.findResources('AWS::ConnectCampaignsV2::Campaign'))) assert.match(id, /Campaign[0-9a-f]{8}/, id);
  for (const v of Object.values(versions)) assert.equal(v.DeletionPolicy, 'Retain');
  const flows = Object.values(t.findResources('AWS::Connect::ContactFlow')).map((f) => JSON.stringify(f.Properties.Content));
  for (const id of Object.keys(versions)) assert.ok(flows.some((c) => c.includes(id)), `a flow sends template version ${id}`);
});

test('Customer Profiles keeps its own matching off and the data store on', () => {
  templates[1]!.hasResourceProperties('AWS::CustomerProfiles::Domain', {
    Matching: { Enabled: false }, RuleBasedMatching: { Enabled: false }, DataStore: { Enabled: true },
  });
});

test('every reviewed cdk-nag exception is still needed and carries a reason', () => {
  for (const r of REVIEWED_FINDINGS) {
    assert.ok(r.reason.length > 20, `${r.finding} has no real reason`);
    const used = violations.some((v) => r.finding.test(v.ruleName) && v.violatingResources.some((c) => r.path.test(c.constructPath ?? "")));
    assert.ok(used, `stale exception: ${r.finding}`);
  }
});

test('the load test stack can never send a push', () => {
  const t = Template.fromStack(loadTest);
  const fns = Object.values(t.findResources('AWS::Lambda::Function'));
  assert.equal(fns.length, 2);
  for (const fn of fns) assert.equal(fn.Properties.Environment.Variables.PUSH_ENABLED, 'false');
  const actions = JSON.stringify(Object.values(t.findResources('AWS::IAM::Policy')).map((p) => p.Properties.PolicyDocument));
  assert.doesNotMatch(actions, /mobiletargeting|connect-campaigns|ses:|connect:/);
  assert.equal(Object.keys(t.findResources('AWS::Pinpoint::App')).length, 0);
});

test('the batched push design reads the snapshot from S3 and takes concurrency per run', () => {
  const t = Template.fromStack(loadTest);
  const defs = Object.values(t.findResources('AWS::StepFunctions::StateMachine'))
    .map((m) => JSON.stringify(m.Properties.DefinitionString));
  const batched = defs.find((d) => d.includes('BatchedFanMap'));
  assert.ok(batched);
  for (const part of ['JSONL', 'MaxConcurrencyPath', 'MaxItemsPerBatchPath', 'EXPRESS', 'ResultWriter']) assert.ok(batched.includes(part), part);
});

test('the fan pipeline cannot start itself and no Lambda invokes Lambda', () => {
  const identity = templates[2]!;
  const allRules = Object.entries(identity.findResources('AWS::Events::Rule'));
  const rules = allRules.filter(([id]) => id.startsWith('PipelineDropArrived')).map(([, r]) => r);
  assert.equal(rules.length, 1);
  assert.equal(JSON.stringify(rules[0]!.Properties.Targets).includes('Gate'), true, 'manifests start the gate, not the pipeline');
  const key = JSON.stringify(rules[0]!.Properties.EventPattern.detail.object.key);
  assert.match(key, /pipeline\/input\/\*\/\*\/\*\/manifest\.json/);
  const fns = Object.entries(identity.findResources('AWS::Lambda::Function'));
  const pipelineRoles = fns.filter(([, f]) => /pipeline/.test(JSON.stringify(f.Properties.FunctionName)))
    .map(([, f]) => JSON.stringify(f.Properties.Role));
  assert.equal(pipelineRoles.length, 6, 'prepare, build, writer, finalise, eraser and preferences');
  for (const [id, policy] of Object.entries(identity.findResources('AWS::IAM::Policy'))) {
    if (!/Pipeline(Prepare|Build|Writer|Finalise|Eraser|Preferences)Role/.test(id)) continue;
    for (const st of policy.Properties.PolicyDocument.Statement) {
      const actions = [st.Action].flat();
      assert.ok(!actions.some((a: string) => a.startsWith('lambda:')), `${id} must not invoke Lambda`);
      if (actions.includes('s3:PutObject')) assert.doesNotMatch(JSON.stringify(st.Resource), /pipeline\/input/, `${id} writes the trigger prefix`);
    }
  }
  const machines = Object.entries(identity.findResources('AWS::StepFunctions::StateMachine'))
    .filter(([id]) => id.startsWith('Pipeline')).map(([, m]) => m);
  assert.equal(machines.length, 3, 'the pipeline, its gate and erasure');
  const def = JSON.stringify(machines.map((m) => m.Properties.DefinitionString));
  for (const part of ['startMatchingJob', 'getMatchingJob', 'WaitForMatching', 'MatchingTimedOut', 'WriteProfiles', 'WriteObjects',
    'AllSystemsDelivered', 'ExecutionAlreadyExistsException', 'listObjectsV2']) {
    assert.ok(def.includes(part), part);
  }
});

test('pipeline limits are validated', () => {
  assert.deepEqual(pipelineLimits(), DEFAULT_PIPELINE_LIMITS);
  assert.equal(pipelineLimits({ concurrency: '8' }).concurrency, 8);
  for (const bad of [{ concurrency: '0' }, { batchSize: '1000' }, { maxStaleFraction: '2' }, { maxStale: 'x' }]) {
    assert.throws(() => pipelineLimits(bad), /Pipeline limit/);
  }
});

test('ingest lands every source raw and Transform can never write the raw zone', () => {
  const identity = templates[2]!;
  const policies = Object.entries(identity.findResources('AWS::IAM::Policy'));
  const transform = policies.find(([id]) => id.startsWith('IngestTransformRole'))!;
  for (const st of transform[1].Properties.PolicyDocument.Statement) {
    const actions = [st.Action].flat();
    assert.ok(!actions.some((a: string) => a.startsWith('lambda:')), 'Transform must not invoke Lambda');
    if (actions.includes('s3:PutObject')) {
      assert.doesNotMatch(JSON.stringify(st.Resource), /\/raw\//, 'Transform must not write raw/');
      assert.match(JSON.stringify(st.Resource), /pipeline\/input/);
    }
  }
  const rules = Object.values(identity.findResources('AWS::Events::Rule')).map((r) => JSON.stringify(r.Properties.EventPattern));
  assert.ok(rules.some((r) => r.includes('raw/*/*/*/_READY')), 'upload feeds complete on _READY');
  assert.ok(rules.some((r) => r.includes('AppFlow End Flow Run Report')), 'AppFlow feeds complete on the run report');
  const streams = Object.values(identity.findResources('AWS::KinesisFirehose::DeliveryStream'));
  assert.equal(streams.length, SPORTS.length, 'one app event stream per sport');
  for (const st of streams) {
    const dest = st.Properties.ExtendedS3DestinationConfiguration;
    assert.match(dest.Prefix, /^raw\/[a-z]+-app\/stream\/events\/!\{timestamp:yyyyMMdd\}\/$/);
    assert.ok(dest.EncryptionConfiguration.KMSEncryptionConfig, 'raw events are encrypted with the deployment key');
  }
  const flows = Object.values(identity.findResources('AWS::AppFlow::Flow'));
  assert.equal(flows.length, SPORTS.length * 3, 'membership members, consents and activity per sport');
  for (const f of flows) assert.match(f.Properties.DestinationFlowConfigList[0].DestinationConnectorProperties.S3.BucketPrefix, /^raw\//);
  assert.equal(Object.keys(identity.findResources('AWS::Scheduler::Schedule')).length, SPORTS.length);
});

test('working data expires but the fan_id crosswalk never does', () => {
  const foundation = templates[0]!;
  const bucket = Object.values(foundation.findResources('AWS::S3::Bucket')).find((b) => b.Properties.LifecycleConfiguration?.Rules.some((r: any) => r.Prefix === 'raw/'))!;
  const rules = bucket.Properties.LifecycleConfiguration.Rules;
  assert.ok(rules.every((r: any) => r.ExpirationInDays === undefined || r.Prefix), 'no bucket-wide expiry');
  assert.ok(!rules.some((r: any) => /^pipeline\/(state|config)/.test(r.Prefix ?? '')));
});

test('erasure waits for in-flight pipeline runs and keeps identifiers out of execution history', () => {
  const identity = templates[2]!;
  const machine = Object.entries(identity.findResources('AWS::StepFunctions::StateMachine')).find(([id]) => id.startsWith('PipelineErasure'))!;
  const def = JSON.stringify(machine[1].Properties.DefinitionString);
  for (const part of ['SuppressRecords', 'PipelineRunsInFlight', 'WaitForPipelineRun', 'DeleteFan']) assert.ok(def.includes(part), part);
  assert.ok(def.indexOf('SuppressRecords') < def.indexOf('DeleteFan'));
  assert.doesNotMatch(def, /email/i, 'the request is read from S3, not passed through the workflow');
  const eraser = Object.entries(identity.findResources('AWS::IAM::Policy')).find(([id]) => id.startsWith('PipelineEraserRole'))!;
  const actions = JSON.stringify(eraser[1].Properties.PolicyDocument.Statement.map((st: any) => st.Action));
  for (const a of ['profile:DeleteProfile', 'dynamodb:DeleteItem', 's3:DeleteObject']) assert.ok(actions.includes(a), a);
  assert.doesNotMatch(actions, /lambda:|PutProfileObject/);
});

test('the fast opt-out path is private, retried and dead-lettered', () => {
  const identity = templates[2]!;
  const buses = Object.values(identity.findResources('AWS::Events::EventBus'));
  assert.equal(buses.length, 1);
  assert.equal(Object.keys(identity.findResources('AWS::Events::EventBusPolicy')).length, 0, 'no cross-account or public bus policy');
  const queues = Object.entries(identity.findResources('AWS::SQS::Queue'));
  const main = queues.find(([id]) => id.startsWith('PipelinePreferenceChanges'))!;
  assert.equal(main[1].Properties.RedrivePolicy.maxReceiveCount, 5);
  for (const [, q] of queues) assert.equal(q.Properties.SqsManagedSseEnabled, true);
  const mapping = Object.values(identity.findResources('AWS::Lambda::EventSourceMapping'))[0]!;
  assert.deepEqual(mapping.Properties.FunctionResponseTypes, ['ReportBatchItemFailures']);
  const policy = Object.values(identity.findResources('AWS::IAM::ManagedPolicy')).find((p) => /preference-centre/.test(JSON.stringify(p.Properties.ManagedPolicyName)))!;
  const st = policy.Properties.PolicyDocument.Statement;
  assert.equal(st.length, 1);
  assert.equal(st[0].Action, 'events:PutEvents');
  assert.equal(st[0].Condition.StringEquals['events:detail-type'], 'Fan Preference Changed');
});

test('every Guidance Lambda function has its own execution role', () => {
  const roles = templates.flatMap((t) => Object.entries(t.findResources('AWS::Lambda::Function')))
    .map(([id, fn]) => [id, JSON.stringify(fn.Properties.Role)] as const);
  const byRole = new Map<string, string[]>();
  for (const [id, role] of roles) byRole.set(role, [...(byRole.get(role) ?? []), id]);
  const shared = [...byRole.values()].filter((ids) => ids.length > 1);
  assert.deepEqual(shared, []);
});
