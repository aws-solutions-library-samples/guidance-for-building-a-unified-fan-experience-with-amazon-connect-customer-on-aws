// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
'use strict';

// Gives a Connect instance its default email domain, <alias>.email.connect.aws, the way the
// console's "Add domain" button does. CloudFormation covers the SES identity itself; this
// handler does the two steps it cannot:
//   1. SES identity policies letting Connect, and the instance's service role, send as the domain
//   2. The SES_IDENTITY integration association, retried while a new IAM role propagates
// isComplete then holds the stack until Amazon SES reports the domain verified for sending.
// On a new account DKIM for <alias>.email.connect.aws can take an hour or more, and Connect
// refuses the sender address ("Invalid domain for email address") until it has finished.
// Idempotent, so redeploys and retried events are safe. Nothing here invokes itself.

// nosemgrep: javascript.lang.correctness.useless-assign.useless-assignment -- false positive: separate destructured imports
const { SESv2Client, GetEmailIdentityCommand, UpdateEmailIdentityPolicyCommand, CreateEmailIdentityPolicyCommand, DeleteEmailIdentityPolicyCommand } = require('@aws-sdk/client-sesv2');
const { ConnectClient, DescribeInstanceCommand, ListIntegrationAssociationsCommand, CreateIntegrationAssociationCommand, DeleteIntegrationAssociationCommand } = require('@aws-sdk/client-connect');

const ses = new SESv2Client({});
const connect = new ConnectClient({});
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const isNotFound = (err) => ['NotFoundException', 'ResourceNotFoundException'].includes(err && err.name);

function policy(principal, identityArn) {
  return JSON.stringify({
    Version: '2012-10-17',
    Statement: [{ Effect: 'Allow', Principal: principal, Action: ['ses:SendRawEmail', 'ses:GetEmailIdentity'], Resource: identityArn }],
  });
}

async function putPolicy(domain, name, doc) {
  try {
    await ses.send(new CreateEmailIdentityPolicyCommand({ EmailIdentity: domain, PolicyName: name, Policy: doc }));
  } catch (err) {
    if (err.name !== 'AlreadyExistsException') throw err;
    await ses.send(new UpdateEmailIdentityPolicyCommand({ EmailIdentity: domain, PolicyName: name, Policy: doc }));
  }
}

async function findAssociation(instanceId, identityArn) {
  const out = await connect.send(new ListIntegrationAssociationsCommand({ InstanceId: instanceId, IntegrationType: 'SES_IDENTITY' }));
  return (out.IntegrationAssociationSummaryList || []).find((a) => a.IntegrationArn === identityArn);
}

exports.handler = async (event) => {
  const { InstanceId: instanceId, Domain: domain, IdentityArn: identityArn } = event.ResourceProperties;
  const physicalId = `connect-email-domain-${instanceId}`;
  const names = ['AmazonConnectSESPolicy', `AmazonConnectSESPolicy-${instanceId}`];
  console.log(event.RequestType, domain);

  if (event.RequestType === 'Delete') {
    try {
      const assoc = await findAssociation(instanceId, identityArn);
      if (assoc) await connect.send(new DeleteIntegrationAssociationCommand({ InstanceId: instanceId, IntegrationAssociationId: assoc.IntegrationAssociationId }));
    } catch (err) { if (!isNotFound(err)) console.warn('association delete:', err.name, err.message); }
    for (const name of names) {
      try { await ses.send(new DeleteEmailIdentityPolicyCommand({ EmailIdentity: domain, PolicyName: name })); } catch (err) {
        if (!isNotFound(err)) console.warn('policy delete:', err.name, err.message);
      }
    }
    return { PhysicalResourceId: physicalId };
  }

  const instance = await connect.send(new DescribeInstanceCommand({ InstanceId: instanceId }));
  const serviceRole = instance.Instance.ServiceRole;
  await putPolicy(domain, names[0], policy({ Service: 'connect.amazonaws.com' }, identityArn));
  await putPolicy(domain, names[1], policy({ AWS: serviceRole }, identityArn));

  if (!(await findAssociation(instanceId, identityArn))) {
    // A freshly created AmazonConnectEmailSESAccessRole can take a short while to be visible.
    let lastError;
    for (let attempt = 1; attempt <= 8; attempt += 1) {
      try {
        await connect.send(new CreateIntegrationAssociationCommand({ InstanceId: instanceId, IntegrationType: 'SES_IDENTITY', IntegrationArn: identityArn }));
        lastError = undefined;
        break;
      } catch (err) {
        lastError = err;
        console.log(`associate attempt ${attempt} failed: ${err.name}: ${err.message}`);
        await sleep(10000);
      }
    }
    if (lastError) throw lastError;
  }
  return { PhysicalResourceId: physicalId, Data: { Domain: domain } };
};

// Polled by the CDK Provider framework every minute, for up to two hours.
exports.isComplete = async (event) => {
  if (event.RequestType === 'Delete') return { IsComplete: true };
  const { Domain: domain } = event.ResourceProperties;
  const out = await ses.send(new GetEmailIdentityCommand({ EmailIdentity: domain }));
  const dkim = (out.DkimAttributes && out.DkimAttributes.Status) || 'UNKNOWN';
  console.log(`${domain}: verifiedForSending=${out.VerifiedForSendingStatus} dkim=${dkim}`);
  if (dkim === 'FAILED') throw new Error(`DKIM verification failed for ${domain}. Delete the stack and deploy again.`);
  return { IsComplete: out.VerifiedForSendingStatus === true };
};
