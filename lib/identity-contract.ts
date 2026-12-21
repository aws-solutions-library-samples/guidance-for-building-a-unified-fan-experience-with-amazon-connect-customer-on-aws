// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import { createHash } from 'node:crypto';
import * as fs from 'node:fs';
import * as path from 'node:path';

/** One column of the identity contract (config/identity.json). */
export interface IdentityField {
  readonly name: string;
  /** Entity Resolution schema mapping input type, such as NAME_FIRST, EMAIL_ADDRESS or DATE. */
  readonly type: string;
  readonly matchKey?: string;
  readonly required: boolean;
  readonly hashOutput?: boolean;
  readonly description: string;
}

/** One rule-based matching rule: records match when every key is equal after standardisation. */
export interface IdentityRule {
  readonly name: string;
  readonly matchingKeys: readonly string[];
  readonly why: string;
}

export interface IdentityContract {
  readonly sourceSystems: readonly string[];
  readonly fields: readonly IdentityField[];
  readonly rules: readonly IdentityRule[];
  readonly standardise: { readonly defaultCountryCode: string; readonly dateFormats: readonly string[] };
}

const CONTRACT_PATH = path.join(__dirname, '..', '..', 'config', 'identity.json');
const NAME = /^[a-z][a-z0-9_]{0,62}$/;
const RULE_NAME = /^[A-Za-z][A-Za-z0-9]{0,254}$/;

/** Reads and checks the identity contract. Throws with a reason a deployer can act on. */
export function loadIdentityContract(file = CONTRACT_PATH): IdentityContract {
  const contract = JSON.parse(fs.readFileSync(file, 'utf8')) as IdentityContract;
  const names = contract.fields.map((f) => f.name);
  const keys = new Set(contract.fields.flatMap((f) => (f.matchKey ? [f.matchKey] : [])));
  const problems: string[] = [];
  for (const required of ['record_id', 'source_system']) {
    if (!names.includes(required)) problems.push(`field ${required} is required`);
  }
  if (contract.fields.find((f) => f.name === 'record_id')?.type !== 'UNIQUE_ID') problems.push('record_id must be UNIQUE_ID');
  if (new Set(names).size !== names.length) problems.push('field names must be unique');
  for (const f of contract.fields) if (!NAME.test(f.name)) problems.push(`field name ${f.name} must be lowercase snake_case`);
  if (!contract.rules.length) problems.push('at least one rule is required');
  if (contract.rules.length > 15) problems.push('Entity Resolution allows at most 15 rules');
  for (const r of contract.rules) {
    if (!RULE_NAME.test(r.name)) problems.push(`rule name ${r.name} must be letters and digits`);
    if (!r.matchingKeys.length) problems.push(`rule ${r.name} has no matching keys`);
    for (const k of r.matchingKeys) if (!keys.has(k)) problems.push(`rule ${r.name} uses ${k}, which is not a match key`);
  }
  if (problems.length) throw new Error(`config/identity.json: ${problems.join('; ')}`);
  return contract;
}

/**
 * A short hash of the fields. A schema mapping cannot change while a workflow uses it, so its
 * name carries this hash: changing the fields creates a new mapping and repoints the workflow.
 */
export function fieldsHash(contract: IdentityContract): string {
  return createHash('sha256').update(JSON.stringify(contract.fields.map((f) => [f.name, f.type, f.matchKey ?? '']))).digest('hex').slice(0, 8);
}
