// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { createHash } from 'node:crypto';

/**
 * Deployment settings. Everything a deployer may change lives here or in CDK context
 * (`cdk deploy -c deploymentName=myclub`), never scattered through the stacks.
 */
export interface Fan360Config {
  /** Short lowercase name used as the prefix for every resource. */
  readonly deploymentName: string;
  readonly account: string;
  readonly region: string;
  /**
   * Amazon Connect instance aliases are unique across all of AWS, so the alias carries a
   * short hash of account and Region. Same inputs, same alias: redeploys are stable.
   */
  readonly connectInstanceAlias: string;
  readonly customerProfilesDomainName: string;
  /** Connect's default email domain for the instance: <alias>.email.connect.aws */
  readonly emailDomain: string;
  /** Sender address for every journey. */
  readonly senderEmailAddress: string;
  /** Days before Customer Profiles expires a profile with no new data. */
  readonly profileExpirationDays: number;
  readonly tags: Record<string, string>;
}

/** Regions where Connect, Customer Profiles and outbound campaigns are all available. */
export const SUPPORTED_REGIONS = [
  'us-east-1', 'us-west-2', 'ca-central-1', 'eu-west-2', 'eu-central-1',
  'ap-southeast-2', 'ap-northeast-1', 'ap-northeast-2', 'ap-southeast-1', 'af-south-1',
] as const;

const NAME = /^[a-z][a-z0-9-]{1,19}$/;

export function loadConfig(input: { deploymentName?: string; account?: string; region?: string }): Fan360Config {
  const deploymentName = input.deploymentName ?? 'fan360';
  if (!NAME.test(deploymentName)) {
    throw new Error(`deploymentName "${deploymentName}" must be 2-20 characters: lowercase letters, digits and hyphens, starting with a letter.`);
  }
  const account = input.account;
  const region = input.region;
  if (!account || !/^\d{12}$/.test(account)) {
    throw new Error('Set the target account: run with AWS credentials so CDK_DEFAULT_ACCOUNT resolves, or pass -c account=123456789012.');
  }
  if (!region || !(SUPPORTED_REGIONS as readonly string[]).includes(region)) {
    throw new Error(`Region "${region}" is not supported. Use one of: ${SUPPORTED_REGIONS.join(', ')}.`);
  }
  const suffix = createHash('sha256').update(`${account}:${region}:${deploymentName}`).digest('hex').slice(0, 8);
  return {
    deploymentName,
    account,
    region,
    connectInstanceAlias: `${deploymentName}-${suffix}`,
    // Connect's service-linked role may only use domains named amazon-connect-* (AWS
    // managed policy AmazonConnectServiceLinkedRolePolicy). Any other name breaks the admin
    // website's Customer Profiles pages and campaign sends with AccessDenied.
    customerProfilesDomainName: `amazon-connect-${deploymentName}-fans`,
    emailDomain: `${deploymentName}-${suffix}.email.connect.aws`,
    senderEmailAddress: `fans@${deploymentName}-${suffix}.email.connect.aws`,
    profileExpirationDays: 366,
    tags: { Project: 'sample-fan-360', Deployment: deploymentName },
  };
}
