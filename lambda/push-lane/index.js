// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
'use strict';

const crypto = require('node:crypto');
// nosemgrep: javascript.lang.correctness.useless-assign.useless-assignment -- false positive: separate destructured imports
const {
  CustomerProfilesClient,
  SearchProfilesCommand,
  ListProfileObjectsCommand,
  GetProfileRecommendationsCommand,
} = require('@aws-sdk/client-customer-profiles');
// nosemgrep: javascript.lang.correctness.useless-assign.useless-assignment -- false positive: separate destructured imports
const { DynamoDBClient, PutItemCommand } = require('@aws-sdk/client-dynamodb');
const { PinpointClient, SendMessagesCommand } = require('@aws-sdk/client-pinpoint');

// Adaptive retries back off and slow the client when Customer Profiles throttles, so a large
// run slows down to the quota instead of failing. The recommender throttles first.
const profiles = new CustomerProfilesClient({ retryMode: 'adaptive', maxAttempts: 10 });
// Counts SDK attempts per Customer Profiles call, so a batch can report how often it was
// throttled and retried. A Lambda environment runs one invocation at a time.
const usage = { calls: 0, attempts: 0, retryDelayMs: 0, byOperation: {} };
profiles.middlewareStack.add((next, context) => async (args) => {
  const operation = (context.commandName || 'unknown').replace(/Command$/, '');
  const counts = usage.byOperation[operation] || (usage.byOperation[operation] = { calls: 0, attempts: 0, failed: 0 });
  const tally = (metadata, failed) => {
    const attempts = (metadata && metadata.attempts) || 1;
    usage.calls += 1;
    usage.attempts += attempts;
    usage.retryDelayMs += (metadata && metadata.totalRetryDelay) || 0;
    counts.calls += 1;
    counts.attempts += attempts;
    if (failed) counts.failed += 1;
  };
  try {
    const result = await next(args);
    tally(result.output.$metadata, false);
    return result;
  } catch (error) {
    tally(error.$metadata, true);
    throw error;
  }
}, { step: 'initialize', name: 'countAttempts' });
const dynamodb = new DynamoDBClient({});
const pinpoint = new PinpointClient({});
const PROFILE_ID = /^[a-f0-9]{32}$/;
// Built from sports/*.json at synth time: { sport: { title, bodyPrefix, candidates } }.
const JOURNEYS = require('./journeys.json');
const PUSH_CHANNELS = new Set(['APNS', 'APNS_SANDBOX', 'GCM']);

function required(name) {
  const value = process.env[name];
  if (!value) throw new Error(`${name} is required`);
  return value;
}

function hash(value) {
  return crypto.createHash('sha256').update(value).digest('hex');
}

async function getProfile(profileId) {
  const response = await profiles.send(new SearchProfilesCommand({
    DomainName: required('DOMAIN_NAME'), KeyName: '_profileId', Values: [profileId], MaxResults: 2,
  }));
  const matches = response.Items || [];
  if (matches.length !== 1) throw new Error(`Expected one profile for ${profileId}, found ${matches.length}`);
  return matches[0];
}

async function getDevice(profileId) {
  const response = await profiles.send(new ListProfileObjectsCommand({
    DomainName: required('DOMAIN_NAME'),
    ProfileId: profileId,
    ObjectTypeName: required('DEVICE_OBJECT_TYPE'),
    MaxResults: 100,
  }));
  return (response.Items || [])
    .map((item) => JSON.parse(item.Object))
    .filter((item) => item.is_demo_device === 'true' && PUSH_CHANNELS.has(item.platform))
    .sort((a, b) => a.device_id.localeCompare(b.device_id))[0];
}

async function getRecommendation(profileId, candidates) {
  try {
    const response = await profiles.send(new GetProfileRecommendationsCommand({
      DomainName: required('DOMAIN_NAME'),
      ProfileId: profileId,
      RecommenderName: required('RECOMMENDER_NAME'),
      CandidateIds: candidates,
      MaxResults: 1,
      MetadataConfig: { MetadataColumns: ['Name', 'Category', 'Attributes.club', 'Attributes.venue'] },
    }));
    const recommendation = (response.Recommendations || [])[0];
    if (recommendation && recommendation.CatalogItem) {
      return {
        id: recommendation.CatalogItem.Id,
        name: recommendation.CatalogItem.Name || recommendation.CatalogItem.Id,
        source: 'predictive-insights',
      };
    }
  } catch (error) {
    // Training is asynchronous. A clean deployment still demonstrates the complete dry-run
    // path while the recommender is inactive, without logging the profile or service payload.
    if (!['BadRequestException', 'ResourceNotFoundException'].includes(error.name)) throw error;
  }
  return { id: candidates[0], name: candidates[0], source: 'training-fallback' };
}

async function sendPush(device, title, body) {
  if (process.env.PUSH_ENABLED !== 'true') return 'DRY_RUN';
  const expected = process.env.ALLOWED_TOKEN_SHA256 || '';
  if (!expected || hash(device.token) !== expected) return 'HELD_ALLOWLIST';

  const channel = device.platform;
  const message = { Action: 'OPEN_APP', Body: body, Title: title, SilentPush: false };
  const configuration = channel.startsWith('APNS') ? { APNSMessage: message } : { GCMMessage: message };
  const response = await pinpoint.send(new SendMessagesCommand({
    ApplicationId: required('PUSH_APPLICATION_ID'),
    MessageRequest: {
      Addresses: { [device.token]: { ChannelType: channel } },
      MessageConfiguration: configuration,
    },
  }));
  const result = response.MessageResponse && response.MessageResponse.Result
    ? response.MessageResponse.Result[device.token]
    : undefined;
  if (!result || result.StatusCode >= 300) throw new Error('End User Messaging Push did not accept the message');
  return 'SENT';
}

async function record(decision) {
  const item = Object.fromEntries(Object.entries(decision).map(([key, value]) => [key, { S: String(value) }]));
  await dynamodb.send(new PutItemCommand({ TableName: required('OUTBOX_TABLE_NAME'), Item: item }));
}

async function decide(profileId, executionId) {
  if (!PROFILE_ID.test(profileId || '') || !executionId) throw new Error('profileId and executionId are required');

  const profile = await getProfile(profileId);
  const attributes = profile.Attributes || {};
  const journey = Object.prototype.hasOwnProperty.call(JOURNEYS, attributes.sport) ? JOURNEYS[attributes.sport] : undefined;
  let status = journey ? 'HELD_PREFERENCE' : 'HELD_NO_JOURNEY';
  let recommendation = { id: '', name: '', source: 'not-requested' };
  const title = journey ? journey.title : '';
  let body = journey ? 'Push held because the fan has not opted in.' : 'Push held because the fan has no push journey.';

  // Re-check the preference now: the fan may have opted out after the snapshot was taken.
  if (journey && attributes.can_push_marketing === 'true') {
    recommendation = await getRecommendation(profileId, journey.candidates);
    body = `${journey.bodyPrefix}${recommendation.name}`;
    const device = await getDevice(profileId);
    status = device ? await sendPush(device, title, body) : 'NO_DEVICE';
  }

  const decision = {
    profile_id: profileId,
    execution_id: executionId,
    sport: attributes.sport || '',
    status,
    recommendation_id: recommendation.id,
    recommendation_name: recommendation.name,
    recommendation_source: recommendation.source,
    title,
    body,
    created_at: new Date().toISOString(),
  };
  await record(decision);
  return decision;
}

// One fan per invocation: the bounded sample lane (at most 100 fans, five in parallel).
exports.handler = async (event) => decide(event && event.profileId, event && event.executionId);

// A batch of fans per invocation, from a Distributed Map with an ItemBatcher. Fans in a batch
// run BATCH_PARALLELISM at a time. Returns counts only, so results stay small at any scale.
exports.batchHandler = async (event) => {
  const items = (event && event.Items) || [];
  const executionId = event && event.BatchInput && event.BatchInput.executionId;
  if (!items.length || items.length > 1000) throw new Error('Items must hold 1 to 1000 fans');
  const parallelism = Math.max(1, Math.min(10, Number(process.env.BATCH_PARALLELISM || '5')));
  Object.assign(usage, { calls: 0, attempts: 0, retryDelayMs: 0, byOperation: {} });
  const statuses = {};
  let next = 0;
  async function lane() {
    while (next < items.length) {
      const item = items[next];
      next += 1;
      const decision = await decide(item && item.profileId, executionId);
      statuses[decision.status] = (statuses[decision.status] || 0) + 1;
    }
  }
  await Promise.all(Array.from({ length: Math.min(parallelism, items.length) }, lane));
  return { fans: items.length, statuses, ...usage };
};
