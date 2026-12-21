# Threat model

Guidance for Building a Unified Fan Experience with Amazon Connect Customer Profiles and Entity Resolution.

Scope: the three stacks in this repository (`Fan360Foundation`, `Fan360Identity`, `Fan360Engagement`),
the deployer scripts in `scripts/` and the local demo console in `console/`, as deployed by `npm run deploy`
into an account the deployer owns, with all three sport packs. The optional `Fan360LoadTest` stack is in
scope only for T7 and T9. Last reviewed 22 December 2026.

The model answers the four threat modeling questions: what are we building, what can go wrong, what are we
doing about it, and did we do a good enough job.

## 1. What are we building?

A sample that resolves one identity per fan across ticketing, membership, retail and app systems, keeps one
profile per fan with their channel preferences, and runs email and app push journeys that honor those
preferences. It ships with synthetic fans only.

### How data flows

1. **Ingest.** Source systems land raw records in a private S3 bucket: CSV uploads, Amazon AppFlow flows and
   Amazon Data Firehose streams. A transform workflow (AWS Step Functions and AWS Lambda) maps each feed onto
   one data contract and writes a delivery and a manifest per system.
2. **Match.** When every system has delivered, Amazon EventBridge starts the fan pipeline. A Lambda function
   checks each delivery against its manifest and the contract, then AWS Entity Resolution matches the
   records through an AWS Glue table and gives each person one match ID.
3. **Load.** A Lambda function turns match groups into fans with stable `fan_id`s and writes profiles,
   preferences, devices and interactions to Customer Profiles in Amazon Connect Customer. Pipeline state and
   the `fan_id` crosswalk are promoted only when the run succeeds.
4. **Activate.** Segments combine each journey's audience with a preference rule. Outbound campaigns send
   email through Amazon SES on a schedule or from an event trigger. A push lane (Step Functions, Lambda,
   Amazon DynamoDB, AWS End User Messaging Push) reads a segment snapshot, rechecks each fan's push
   preference, asks Predictive Insights for an item and records every decision.
5. **Preference changes and erasure.** A preference center puts change events on a private EventBridge bus;
   Amazon SQS queues them for a Lambda writer, with a dead-letter queue. An erasure workflow removes a fan
   from every later run and deletes their data across the solution.

### What it protects

| Asset | Where it lives | Sensitivity in the sample | Sensitivity if adapted |
|---|---|---|---|
| Fan profiles, preferences, fan events, devices, interactions | Customer Profiles domain (customer managed KMS key) | Synthetic | Personal data |
| Source files, Entity Resolution input and output, segment snapshots, item catalog, pipeline state | S3 data bucket (KMS key, versioned, access logged) | Synthetic | Personal data |
| Push decisions | DynamoDB outbox (KMS key, point-in-time recovery) | Synthetic profile IDs | Personal data |
| Preference changes in flight | EventBridge bus and SQS queues (SSE-SQS) | Synthetic | Personal data |
| Deployer's email address | Customer Profiles (demo fans only) | Real | Real |
| Ability to send messages | Outbound campaigns, Amazon SES, End User Messaging Push | Real reputation and cost | Real |

### Trust boundaries

1. **Deployer workstation to AWS APIs.** The deployer's own credentials run CDK and the scripts.
2. **AWS services acting for the account.** Amazon Connect, outbound campaigns, Customer Profiles, Entity
   Resolution, AppFlow, Firehose, EventBridge and Step Functions assume roles the stacks create, or use the
   KMS key through conditioned key policy statements.
3. **Preference center to the preferences bus.** A same-account writer that holds the
   `fan360-preference-centre` policy.
4. **Browser to the demo console.** A local page talks to a server on 127.0.0.1, which calls AWS as the
   `Fan360ConsoleOperator` role.
5. **AWS to the outside world.** Email leaves through Amazon SES; push would leave through APNs or FCM.
   Nothing in the stacks accepts inbound traffic from the internet.

## 2. What can go wrong?

Threats are grouped by the STRIDE category that best describes them. Each is addressed in section 3.

| # | Threat | STRIDE |
|---|---|---|
| T1 | A message reaches a real person who did not ask for it | Information disclosure, repudiation |
| T2 | A fan who opted out is messaged | Information disclosure |
| T3 | Push reaches a device other than the deployer's | Information disclosure |
| T4 | Data is exposed publicly, or read in transit | Information disclosure |
| T5 | A service role is used beyond its purpose | Elevation of privilege |
| T6 | Confused deputy on the segment snapshot role | Elevation of privilege |
| T7 | Runaway sends or cost | Denial of service |
| T8 | Profile data leaks into logs | Information disclosure |
| T9 | A deployed role starts a campaign without the deployer | Elevation of privilege |
| T10 | The supply chain is tampered with | Tampering |
| T11 | Resources are left behind and keep costing | Denial of service (cost) |
| T12 | Another machine or a web page reaches the demo console | Spoofing, tampering |
| T13 | The console sends or changes fan data | Elevation of privilege |
| T14 | Fan data reaches the console trace or its logs | Information disclosure |
| T15 | The console shows fan records on screen | Information disclosure |
| T16 | Real personal data is committed, printed or over-shared during import | Information disclosure |
| T17 | Matching merges two real people | Tampering, information disclosure |
| T18 | An imported person who did not consent is messaged | Information disclosure |
| T19 | An erased fan's data is reloaded or kept | Information disclosure (privacy) |
| T20 | A partial or changes-only export deletes most fans | Tampering, denial of service |
| T21 | A forged or replayed preference change opts fans in or out | Spoofing, tampering |
| T22 | A malformed or oversized delivery from a source system corrupts profiles | Tampering |
| T23 | The KMS key is used by a principal other than the services that need it | Elevation of privilege |

## 3. What are we doing about it?

| # | Mitigation | Verified by |
|---|---|---|
| T1 | Synthetic fans use reserved `example.*` addresses. Campaigns read only send segments that require `is_demo_recipient=true`, and deploy with a dormant schedule. The send command needs an exact confirmation phrase and an estimate of exactly one demo fan | `stacks.test.ts` segment and campaign tests; `test_journey.py` |
| T2 | Every segment includes a preference rule. The push worker reads the preference again just before it acts | `stacks.test.ts` "every segment honors a preference"; push worker code |
| T3 | `PUSH_ENABLED=false` by default. When enabled, only a token whose SHA-256 matches `ALLOWED_TOKEN_SHA256` is sent; generated tokens are invalid | `stacks.test.ts` push lane test; `test_data_generator.py` |
| T4 | No public endpoints or ingress. S3 Block Public Access on both buckets. Bucket and queue policies deny requests without TLS. Data at rest uses the customer managed key (rotation on), or SSE-S3 for the access-log bucket and SSE-SQS for the queues | `stacks.test.ts` "nothing is reachable from the internet"; cfn_nag |
| T5 | Every Lambda function has its own execution role. Roles are scoped to one bucket prefix, one key, one domain or one instance. Each wildcard is reviewed with a reason in `lib/nag.ts` or next to the role | cdk-nag tests, including the stale-exception check and "every Guidance Lambda function has its own execution role" |
| T6 | Accepted risk: Customer Profiles assumes the role without source context, so `aws:SourceArn` and `aws:SourceAccount` conditions break snapshot export. Impact is limited to writing the push journeys' S3 prefixes with this deployment's key | Known issue in the README |
| T7 | The push workflow rejects a snapshot over the deploy-time fan cap (100 by default) before reading any fan, and the cap, concurrency and batch size cannot be set by the caller. No Lambda can invoke a Lambda. Scheduled email campaigns allow one entry per fan per year, and event triggers fire at most once per fan per day | `stacks.test.ts` push lane and Lambda tests |
| T8 | Functions log step names, counts and status only. Step Functions logs errors only, without execution data. Guidance log groups use the deployment's KMS key; the CDK custom-resource handler log groups use CloudWatch Logs default encryption and hold no profile data. All keep one month | `stacks.test.ts` push lane test; content security review |
| T9 | No deployed role holds `connect-campaigns:StartCampaign` | `stacks.test.ts` "deployed roles cannot start an outbound campaign" |
| T10 | Dependencies are pinned in `package-lock.json`, and `.npmrc` waits 7 days before resolving newly published versions. CI actions are pinned to commit SHAs. Lambda code uses the runtime's AWS SDK and bundles no third-party libraries | `.github/workflows/ci.yml`; npm audit; Grype |
| T11 | Every resource uses a destroy removal policy, and buckets empty on delete | `npm run destroy` |
| T12 | The console binds 127.0.0.1 only and refuses other addresses. It rejects requests whose `Host` is not the loopback address (DNS rebinding). State changes need the page's `Origin` and a per-start token. A strict Content Security Policy applies, and only an allow list of static files is served | `test_console.py` bind and request tests |
| T13 | The console runs as `Fan360ConsoleOperator`, which allows only reads, estimates, snapshots and the dry-run workflow, and explicitly denies StartCampaign, UpdateCampaignSchedule, SendMessages, SES sends, PutProfileObject and DeleteProfile. Scenes call `journey.run` with `send=False` only | `stacks.test.ts` operator role test; `test_console.py` |
| T14 | Trace events hold service, operation, resource name, role, latency and outcome only. Resource names come from an allow list of identifier parameters, and values containing `@` are dropped. The server logs method and path only | `test_console.py` trace tests, including a stubbed botocore client |
| T15 | The identity scene reads the demo fan's own synthetic records and preference ledger and renders them in the browser on 127.0.0.1. Nothing is logged or traced, and the operator role can read only this deployment's bucket prefixes and domain. With real fan data, restrict the scene to a consented test person | Operator role policy; `test_console.py` trace tests |
| T16 | `scripts/import.py --check` reports counts only, never a value. `--out` inside the repository must be the git-ignored `imported-data` or `my-data`. The match report masks names, emails, phones and dates unless `--reveal`. Date of birth is hashed in the Entity Resolution output and not loaded into Customer Profiles | `test_own_data.py`; `stacks.test.ts` hashed output |
| T17 | No single-attribute rule matches on name or date of birth; the name rule needs first name, surname and date of birth. The match report flags groups with clearly different surnames or birth dates before profiles load | `test_own_data.py` (no mixed groups in any sport; a different Sam Okoye is not merged) |
| T18 | Only listed test people become demo recipients. Every other imported fan loads with `is_demo_recipient=false`, which every send segment excludes | `test_own_data.py`; `stacks.test.ts` send segment test |
| T19 | `scripts/erase.py` starts the erasure workflow. It adds the fan's record IDs and email hashes to `pipeline/erasure/suppressed.csv`, which every pipeline run applies before matching, waits until no run of the sport is in flight, then deletes the Customer Profiles profile, the pipeline state rows, the crosswalk rows, the preference-change records and the push decisions. The request, which holds the email, is read from S3 and deleted, so it never enters Step Functions history; the receipt holds counts and hashes only | `test_fan_pipeline.py` erasure tests |
| T20 | Each system's manifest declares `snapshot` or `delta`. A delta is applied to the system's last good state, so a small export removes only what it lists, and a delta with no previous state is refused. The build step refuses any run that would remove more than 25 fans or 5% of the sport, and state is promoted only when the run finishes | `test_fan_pipeline.py` |
| T21 | Only principals with the `fan360-preference-centre` policy can put events on the private preferences bus, and only the one source and detail type; there is no bus policy, endpoint or public route. The writer validates every field against the data contract, finds exactly one profile of the named sport, and ignores a change older than the one already held, so a replay cannot reverse a newer opt-out. Failed changes dead-letter for 14 days | `test_fan_pipeline.py` preference tests |
| T22 | Each delivery is checked against its manifest and the data contract before it is used: record count, columns, no records from another system, no orphan rows, no duplicate IDs. A failed check stops the run before any profile changes | `test_fan_pipeline.py` |
| T23 | The key policy grants Amazon Connect Customer services through `kms:ViaService` and `kms:CallerAccount`, the outbound campaigns service-linked role through an `aws:PrincipalArn` pattern (its name has a random suffix), Customer Profiles through `aws:SourceAccount`, and CloudWatch Logs through the log-group encryption context. The conditioned `*` principal is documented for cfn_nag on the key | cfn_nag (0 failures); `lib/foundation-stack.ts` |

## 4. Did we do a good enough job?

For a sample that holds synthetic data and sends only to the deployer, yes:

- **Every threat has a mitigation and a check.** Each mitigation above is enforced by a unit test, a CDK
  assertion or a scanner, so a change that weakens one fails the build.
- **The code was scanned and reviewed.** cdk-nag AwsSolutions passes with every exception justified. cfn_nag,
  Bandit, Semgrep, detect-secrets, npm audit, pip-audit and Grype report no open issues in the Guidance's own
  code and dependencies. A content security review of every tracked file found no credentials, account IDs,
  internal URLs, personal data or real customers.
- **The design was tested.** The stacks were deployed to a fresh account and updated in place, and every
  email and push journey passed its dry run.

### Accepted risks

- The segment snapshot role trust policy (T6).
- The operator role trusts the account, so any principal in the account that is allowed to assume it can. It
  grants only reads and dry runs, with one-hour sessions.
- A holder of the preference-center policy can change any fan's preference, as a preference center must
  (T21).
- Erasure does not reach the source systems, which keep their own copies. Transient raw, staging, work and
  matching files remain until lifecycle rules expire them, after 7 to 30 days (T19).
- The deployer runs the scripts with their own, typically broad, credentials. A production system would run
  journeys from a pipeline with a scoped role.
- Customer Profiles stores the deployer's email address on the demo fans until the stacks are destroyed.
- The sample creates no CloudWatch alarms, AWS Config rules or CloudTrail data events, and Lambda functions
  do not use X-Ray active tracing. These are account and operations choices that a production deployment
  should make.

### If you adapt this for real fan data

The own-data path (`docs/DATA-CONTRACT.md`) is for small, consented extracts while you evaluate. Before
production:

- Treat every asset as personal data, and agree a data retention plan and a consent model with your security,
  privacy and legal teams.
- Add alarms on send volume, outbox `SENT` counts and the preference dead-letter queue.
- Enable AWS CloudTrail data events for the bucket and table, and consider Amazon Macie on the data bucket.
- Deploy and run journeys from a pipeline with scoped roles, not from a workstation.
- Review this model again whenever you add a source system, a channel or a service.
