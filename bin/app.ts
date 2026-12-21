#!/usr/bin/env node
// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { App, Tags } from 'aws-cdk-lib';
import { loadConfig } from '../lib/config';
import { EngagementStack } from '../lib/engagement-stack';
import { FoundationStack } from '../lib/foundation-stack';
import { IdentityStack } from '../lib/identity-stack';
import { LoadTestStack } from '../lib/load-test-stack';
import { selectSports } from '../lib/sports';

const app = new App();
const config = loadConfig({
  deploymentName: app.node.tryGetContext('deploymentName') ?? process.env.DEPLOYMENT_NAME,
  account: app.node.tryGetContext('account') ?? process.env.CDK_DEFAULT_ACCOUNT,
  region: app.node.tryGetContext('region') ?? process.env.CDK_DEFAULT_REGION,
});
const env = { account: config.account, region: config.region };
// Which sport packs to deploy. `npm run deploy` keeps the deployed set unless FAN360_SPORTS changes it.
const sports = selectSports(app.node.tryGetContext('sports') ?? process.env.FAN360_SPORTS);
const prefix = config.deploymentName.replace(/(^|-)([a-z])/g, (_, __, c: string) => c.toUpperCase());

const foundation = new FoundationStack(app, `${prefix}Foundation`, {
  env, config, description: 'Guidance for Building a Unified Fan Experience with Amazon Connect Customer Profiles and Entity Resolution (SO9736): encryption key and data bucket (sample code, not for production)',
});
new EngagementStack(app, `${prefix}Engagement`, {
  env, config, key: foundation.key, dataBucket: foundation.dataBucket,
  createSesAccessRole: app.node.tryGetContext('createSesAccessRole') !== 'false',
  createPredictiveModel: app.node.tryGetContext('predictiveModel') !== 'false',
  createItemCatalog: app.node.tryGetContext('itemCatalog') !== 'false',
  sports,
  description: 'Guidance for Building a Unified Fan Experience with Amazon Connect Customer Profiles and Entity Resolution (SO9736): Connect instance, Customer Profiles, message templates, outbound campaigns',
});

new IdentityStack(app, `${prefix}Identity`, {
  env, config, key: foundation.key, dataBucket: foundation.dataBucket,
  sports,
  description: 'Guidance for Building a Unified Fan Experience with Amazon Connect Customer Profiles and Entity Resolution (SO9736): Entity Resolution workflows per sport pack',
});

// Opt-in and short-lived: measures push lane throughput, never sends. See docs/SCALING.md.
if (app.node.tryGetContext('loadTest') === 'true') {
  new LoadTestStack(app, `${prefix}LoadTest`, {
    env, config, key: foundation.key, dataBucket: foundation.dataBucket, sports,
    description: 'Guidance for Building a Unified Fan Experience with Amazon Connect Customer Profiles and Entity Resolution (SO9736): push lane load test, dry run only (destroy after use)',
  });
}

for (const [k, v] of Object.entries(config.tags)) Tags.of(app).add(k, v);
// AWS Solutions (cdk-nag) checks run in `npm test`, which gates every deploy.
