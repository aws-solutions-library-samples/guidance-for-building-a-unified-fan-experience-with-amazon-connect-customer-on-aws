// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * Checks the target account before a deploy, so a clone-and-run fails fast with a fix
 * rather than half-way through CloudFormation. Read-only.
 */
import { execFileSync } from 'node:child_process';
import { loadConfig, SUPPORTED_REGIONS } from '../lib/config';

type Check = { name: string; run: () => string };

function aws(...args: string[]): string {
  return execFileSync('aws', [...args, '--output', 'json'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] });
}

const stackName = `${(process.env.DEPLOYMENT_NAME ?? 'fan360').replace(/(^|-)([a-z])/g, (_, __, c: string) => c.toUpperCase())}Engagement`;

function stackOwnsInstance(instanceId: string): boolean {
  try {
    const out = JSON.parse(aws('cloudformation', 'describe-stack-resource', '--stack-name', stackName, '--logical-resource-id', 'Instance'));
    const detail = out.StackResourceDetail;
    return String(detail.PhysicalResourceId ?? '').includes(instanceId) && !String(detail.ResourceStatus).startsWith('DELETE');
  } catch {
    return false;
  }
}

const region = process.env.AWS_REGION ?? process.env.AWS_DEFAULT_REGION ?? process.env.CDK_DEFAULT_REGION;
const checks: Check[] = [
  { name: 'Credentials', run: () => `account ${JSON.parse(aws('sts', 'get-caller-identity')).Account}` },
  {
    name: 'Region',
    run: () => {
      if (!region || !(SUPPORTED_REGIONS as readonly string[]).includes(region)) {
        throw new Error(`set AWS_REGION to one of ${SUPPORTED_REGIONS.join(', ')}`);
      }
      return region;
    },
  },
  {
    name: 'CDK bootstrap',
    run: () => `version ${JSON.parse(aws('ssm', 'get-parameter', '--name', '/cdk-bootstrap/hnb659fds/version')).Parameter.Value}`,
  },
  {
    name: 'SES production access (needed to send email)',
    run: () => {
      const account = JSON.parse(aws('sesv2', 'get-account'));
      if (account.ProductionAccessEnabled) return 'granted';
      const review = account.Details?.ReviewDetails?.Status;
      // Not fatal: everything deploys, but Connect refuses email sends until this is granted.
      return `NOT granted${review ? ` (review ${review})` : ''}: deploys work, email sends will be denied. See README`;
    },
  },
  {
    name: 'Connect instance quota',
    run: () => {
      const quota = JSON.parse(aws('service-quotas', 'get-service-quota', '--service-code', 'connect', '--quota-code', 'L-AA17A6B9')).Quota.Value;
      const instances: Array<{ InstanceAlias?: string }> = JSON.parse(aws('connect', 'list-instances')).InstanceSummaryList ?? [];
      const account = JSON.parse(aws('sts', 'get-caller-identity')).Account;
      const alias = loadConfig({ deploymentName: process.env.DEPLOYMENT_NAME, account, region }).connectInstanceAlias;
      const existing = instances.find((i) => i.InstanceAlias === alias) as { Id?: string } | undefined;
      if (existing) {
        if (!stackOwnsInstance(existing.Id ?? '')) {
          throw new Error(`instance ${alias} (${existing.Id}) exists but no deployed stack owns it, usually left by a failed first deploy. `
            + `Delete it, then deploy again: aws connect delete-instance --instance-id ${existing.Id}`);
        }
        return `${alias} already exists; this deploy updates it`;
      }
      const used = instances.length;
      if (used >= quota) throw new Error(`${used} of ${quota} instances used; delete one or request a quota increase`);
      return `${used} of ${quota} used`;
    },
  },
];

let failed = false;
for (const c of checks) {
  try {
    console.log(`  ok    ${c.name}: ${c.run()}`);
  } catch (err) {
    failed = true;
    const msg = err instanceof Error ? err.message.split('\n').find((l) => l.trim()) ?? err.message : String(err);
    console.log(`  FAIL  ${c.name}: ${msg}`);
  }
}
console.log(failed ? 'NOT READY' : 'READY');
process.exit(failed ? 1 : 0);
