// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
'use strict';

// Turns on Amazon Connect outbound campaigns (V2) for an instance and wires it to the
// Customer Profiles domain and the message templates knowledge base. CloudFormation has
// no resource for this, so it is a custom resource behind the CDK Provider framework:
// onEvent starts the work, isComplete is polled by the framework's own state machine
// until onboarding finishes, with a total timeout. Nothing here invokes itself.
//
// Every step is idempotent, so a redeploy or a retried event is safe.

// nosemgrep: javascript.lang.correctness.useless-assign.useless-assignment -- false positive: separate destructured imports
const {
  ConnectCampaignsV2Client, StartInstanceOnboardingJobCommand, GetInstanceOnboardingJobStatusCommand,
  DeleteInstanceOnboardingJobCommand, PutConnectInstanceIntegrationCommand, DeleteConnectInstanceIntegrationCommand,
} = require('@aws-sdk/client-connectcampaignsv2');
const {
  ConnectClient, ListIntegrationAssociationsCommand, CreateIntegrationAssociationCommand,
  DeleteIntegrationAssociationCommand,
} = require('@aws-sdk/client-connect');

const campaigns = new ConnectCampaignsV2Client({});
const connect = new ConnectClient({});

const isNotFound = (err) => ['ResourceNotFoundException', 'NotFoundException'].includes(err && err.name);

function props(event) {
  const p = event.ResourceProperties;
  for (const k of ['InstanceId', 'KmsKeyArn', 'DomainArn', 'KnowledgeBaseArn', 'ObjectTypeNames']) {
    if (!p[k]) throw new Error(`Missing property ${k}`);
  }
  return p;
}

async function templatesAssociation(instanceId, kbArn) {
  const out = await connect.send(new ListIntegrationAssociationsCommand({ InstanceId: instanceId, IntegrationType: 'Q_MESSAGE_TEMPLATES' }));
  return (out.IntegrationAssociationSummaryList || []).find((a) => a.IntegrationArn === kbArn);
}

async function onboardingStatus(instanceId) {
  try {
    const out = await campaigns.send(new GetInstanceOnboardingJobStatusCommand({ connectInstanceId: instanceId }));
    return out.connectInstanceOnboardingJobStatus;
  } catch (err) {
    if (isNotFound(err)) return undefined;
    throw err;
  }
}

async function onCreateOrUpdate(event) {
  const p = props(event);
  if (!(await templatesAssociation(p.InstanceId, p.KnowledgeBaseArn))) {
    await connect.send(new CreateIntegrationAssociationCommand({
      InstanceId: p.InstanceId, IntegrationType: 'Q_MESSAGE_TEMPLATES', IntegrationArn: p.KnowledgeBaseArn,
    }));
    console.log('associated message templates knowledge base');
  }
  const status = await onboardingStatus(p.InstanceId);
  if (!status || status.status === 'FAILED') {
    await campaigns.send(new StartInstanceOnboardingJobCommand({
      connectInstanceId: p.InstanceId,
      encryptionConfig: { enabled: true, encryptionType: 'KMS', keyArn: p.KmsKeyArn },
    }));
    console.log('started outbound campaigns onboarding');
  }
  return { PhysicalResourceId: `outbound-campaigns-${p.InstanceId}` };
}

async function onDelete(event) {
  const p = event.ResourceProperties;
  const steps = [
    () => campaigns.send(new DeleteConnectInstanceIntegrationCommand({
      connectInstanceId: p.InstanceId, integrationIdentifier: { customerProfiles: { domainArn: p.DomainArn } },
    })),
    () => campaigns.send(new DeleteConnectInstanceIntegrationCommand({
      connectInstanceId: p.InstanceId, integrationIdentifier: { qConnect: { knowledgeBaseArn: p.KnowledgeBaseArn } },
    })),
    () => campaigns.send(new DeleteInstanceOnboardingJobCommand({ connectInstanceId: p.InstanceId })),
    async () => {
      const assoc = await templatesAssociation(p.InstanceId, p.KnowledgeBaseArn);
      if (assoc) {
        await connect.send(new DeleteIntegrationAssociationCommand({
          InstanceId: p.InstanceId, IntegrationAssociationId: assoc.IntegrationAssociationId,
        }));
      }
    },
  ];
  for (const step of steps) {
    try { await step(); } catch (err) {
      // The instance is deleted right after this resource, so a leftover is cleaned up there.
      if (!isNotFound(err)) console.warn('delete step failed, continuing:', err.name, err.message);
    }
  }
  return { PhysicalResourceId: event.PhysicalResourceId };
}

exports.onEvent = async (event) => {
  console.log('event', event.RequestType, event.LogicalResourceId);
  return event.RequestType === 'Delete' ? onDelete(event) : onCreateOrUpdate(event);
};

exports.isComplete = async (event) => {
  if (event.RequestType === 'Delete') return { IsComplete: true };
  const p = props(event);
  const status = await onboardingStatus(p.InstanceId);
  console.log('onboarding status', status && status.status, status && status.failureCode);
  if (!status || status.status === 'IN_PROGRESS') return { IsComplete: false };
  if (status.status === 'FAILED') throw new Error(`Outbound campaigns onboarding failed: ${status.failureCode}`);

  await campaigns.send(new PutConnectInstanceIntegrationCommand({
    connectInstanceId: p.InstanceId,
    integrationConfig: { customerProfiles: { domainArn: p.DomainArn, objectTypeNames: p.ObjectTypeNames } },
  }));
  await campaigns.send(new PutConnectInstanceIntegrationCommand({
    connectInstanceId: p.InstanceId,
    integrationConfig: { qConnect: { knowledgeBaseArn: p.KnowledgeBaseArn } },
  }));
  console.log('outbound campaigns integrated with Customer Profiles and message templates');
  return { IsComplete: true };
};
