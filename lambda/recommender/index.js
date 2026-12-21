// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
'use strict';

// Creates the Customer Profiles Predictive Insights recommender and returns at once.
// AWS::CustomerProfiles::Recommender waits for the recommender to finish training, which took
// over an hour on a new account and timed out the stack. Training is asynchronous, so the
// deployment moves on: `npm run predictive -- train` starts and waits for it outside
// CloudFormation, and the push worker uses a fallback item until it is ACTIVE.
// Idempotent: an existing recommender with the same name is kept. Nothing here invokes itself.
// Deletion is the one wait: DeleteRecommender returns while the recommender is still DELETING
// (about 20 minutes in testing), and the item catalog cannot be deleted until it has gone, so
// isComplete holds a Delete until GetRecommender reports it missing.

const {
  CustomerProfilesClient, CreateRecommenderCommand, GetRecommenderCommand,
  UpdateRecommenderCommand, DeleteRecommenderCommand,
} = require('@aws-sdk/client-customer-profiles');

const profiles = new CustomerProfilesClient({});
const isNotFound = (err) => ['ResourceNotFoundException', 'NotFoundException'].includes(err && err.name);

async function exists(domainName, recommenderName) {
  try {
    await profiles.send(new GetRecommenderCommand({ DomainName: domainName, RecommenderName: recommenderName }));
    return true;
  } catch (err) {
    if (isNotFound(err)) return false;
    throw err;
  }
}

exports.handler = async (event) => {
  const p = event.ResourceProperties;
  const physicalId = `${p.DomainName}/${p.RecommenderName}`;
  const config = JSON.parse(p.RecommenderConfig);
  console.log(event.RequestType, physicalId);

  if (event.RequestType === 'Delete') {
    try {
      await profiles.send(new DeleteRecommenderCommand({ DomainName: p.DomainName, RecommenderName: p.RecommenderName }));
    } catch (err) {
      if (!isNotFound(err)) throw err;
    }
    return { PhysicalResourceId: physicalId };
  }

  if (await exists(p.DomainName, p.RecommenderName)) {
    if (event.RequestType === 'Update' && event.OldResourceProperties.RecommenderConfig !== p.RecommenderConfig) {
      await profiles.send(new UpdateRecommenderCommand({
        DomainName: p.DomainName, RecommenderName: p.RecommenderName, RecommenderConfig: config, Description: p.Description,
      }));
    }
    return { PhysicalResourceId: physicalId };
  }

  await profiles.send(new CreateRecommenderCommand({
    DomainName: p.DomainName,
    RecommenderName: p.RecommenderName,
    RecommenderRecipeName: p.RecommenderRecipeName,
    RecommenderConfig: config,
    Description: p.Description,
    Tags: JSON.parse(p.Tags),
  }));
  return { PhysicalResourceId: physicalId };
};

// Polled by the CDK Provider framework. Create and Update finish at once; Delete waits for the
// recommender to disappear.
exports.isComplete = async (event) => {
  if (event.RequestType !== 'Delete') return { IsComplete: true };
  const p = event.ResourceProperties;
  const gone = !(await exists(p.DomainName, p.RecommenderName));
  console.log(`${p.DomainName}/${p.RecommenderName}: ${gone ? 'deleted' : 'still deleting'}`);
  return { IsComplete: gone };
};
