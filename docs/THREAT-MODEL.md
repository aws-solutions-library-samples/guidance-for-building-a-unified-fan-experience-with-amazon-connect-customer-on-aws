# Threat model

Scope: the three stacks in this repository and the deployer scripts, as deployed by
`npm run deploy` into an account the deployer owns, with all three sport packs. Last reviewed 3 November 2026. Includes the local demo console (`console/`).

## What the sample protects

| Asset | Where it lives | Sensitivity in the sample | Sensitivity if adapted |
|---|---|---|---|
| Fan profiles, preferences, fan events, devices, interactions | Customer Profiles domain (KMS) | Synthetic | Personal data |
| Source files, Entity Resolution input, source extract and output, segment snapshots, item catalog | S3 data bucket (KMS) | Synthetic | Personal data |
| Push decisions | DynamoDB outbox (KMS, point-in-time recovery) | Synthetic profile IDs | Personal data |
| Deployer's email address | Customer Profiles (demo fans only) | Real | Real |
| Ability to send messages | Outbound campaigns, End User Messaging Push | Real reputation and cost | Real |

## Trust boundaries

1. **Deployer workstation to AWS APIs.** The deployer's own credentials run CDK and the scripts.
2. **AWS services acting for the account.** Connect, outbound campaigns, Customer Profiles,
   Entity Resolution, AppFlow and Step Functions assume roles the stacks create.
3. **Browser to the demo console.** A local page talks to a server on 127.0.0.1, which calls AWS as the
   `Fan360ConsoleOperator` role.
4. **AWS to the outside world.** Email leaves through Amazon SES; push would leave through APNs or
   FCM. Nothing in the stacks accepts inbound traffic.

## Threats and mitigations

| # | Threat (STRIDE) | Mitigation | Verified by |
|---|---|---|---|
| T1 | A message reaches a real person who did not ask for it (information disclosure, repudiation) | Synthetic fans use reserved `example.*` addresses. Campaigns read only send segments that require `is_demo_recipient=true`. Campaigns deploy dormant. The send command requires an exact phrase and an estimate of exactly one demo fan | `stacks.test.ts` segment and campaign tests; `test_journey.py` |
| T2 | A fan who opted out is messaged | Every segment includes a preference rule; the push worker re-reads the preference just before acting | `stacks.test.ts` "every segment honors a preference"; push worker code |
| T3 | Push reaches a device other than the deployer's | `PUSH_ENABLED=false` by default; when enabled, only a token whose SHA-256 matches `ALLOWED_TOKEN_SHA256` is sent; generated tokens are invalid | `stacks.test.ts` push lane test; `test_data_generator.py` |
| T4 | Data is exposed publicly (information disclosure) | No public endpoints or ingress; S3 Block Public Access, TLS-only bucket policy, SSE-KMS | `stacks.test.ts` "nothing is reachable from the internet" |
| T5 | A service role is used beyond its purpose (elevation of privilege) | Roles are scoped to one bucket prefix, one key, one domain or one instance. Wildcards are reviewed with reasons in `lib/nag.ts` | cdk-nag tests, including the stale-exception check |
| T6 | Confused deputy on the segment snapshot role | Accepted risk: Customer Profiles assumes the role without source context, so conditions break it. Impact is limited to writing the push journeys' S3 prefixes with this deployment's key | Limitation in README |
| T7 | Runaway sends or cost (denial of service, cost) | the push workflow rejects a snapshot over the deploy-time fan cap (100 by default) before reading any fan, and the cap, concurrency and batch size cannot be set by the caller; no Lambda can invoke Lambda; scheduled email campaigns allow one entry per fan per year and event triggers fire at most once per fan per day | `stacks.test.ts` push lane and Lambda tests |
| T8 | Profile data leaks into logs | Step Functions logs errors only, without execution data; push lane log groups use the deployment's KMS key; deploy-time handler logs use CloudWatch Logs default encryption and hold no profile data; all keep one month | `stacks.test.ts` push lane test |
| T9 | A deploy role starts a campaign without the deployer | No deployed role holds `connect-campaigns:StartCampaign` | `stacks.test.ts` "deployed roles cannot start an outbound campaign" |
| T10 | Tampering with the supply chain | Dependencies pinned in `package-lock.json`; CI actions pinned to commit SHAs; Lambda code uses the runtime's AWS SDK and bundles nothing | `.github/workflows/ci.yml` |
| T12 | Another machine or a web page reaches the demo console (spoofing, tampering) | Binds 127.0.0.1 only and refuses other addresses; rejects requests whose `Host` is not the loopback address (DNS rebinding); state changes need the page's `Origin` and a per-start token; strict Content Security Policy; serves an allow list of static files | `test_console.py` bind and request tests |
| T13 | The console sends or changes fan data | Runs as `Fan360ConsoleOperator`, which allows only reads, estimates, snapshots and the dry-run workflow, and explicitly denies StartCampaign, UpdateCampaignSchedule, SendMessages, SES sends, PutProfileObject and DeleteProfile. Scenes call `journey.run` with `send=False` only | `stacks.test.ts` operator role test; `test_console.py` |
| T15 | The console shows fan records on screen (information disclosure) | The identity scene reads the demo fan's own synthetic records and preference ledger from S3 and Customer Profiles and renders them in the browser on 127.0.0.1. Nothing is logged or traced; the operator role can read only this deployment's bucket prefixes and domain. With real fan data, restrict the scene to a consented test person | Operator role policy; `test_console.py` trace tests |
| T14 | Fan data reaches the console trace or its logs | Trace events hold service, operation, resource name, role, latency and outcome only. Resource names come from an allow list of identifier parameters, and values with `@` are dropped. The server logs method and path only | `test_console.py` trace tests, including a stubbed botocore client |
| T16 | Real personal data is committed, printed or over-shared during import (information disclosure) | `scripts/import.py --check` reports counts only and never a value; `--out` inside the repository must be the git-ignored `imported-data` or `my-data`; the match report masks names, emails, phones and dates unless `--reveal`; date of birth is hashed in the Entity Resolution output and not loaded into Customer Profiles | `test_own_data.py` (report has no values, output folder, masking, no date of birth on profiles); `stacks.test.ts` hashed output |
| T17 | Matching merges two real people, so one person's messages or data reach another (tampering, disclosure) | No single-attribute rule on name or date of birth; the name rule needs first name, surname and date of birth; the match report flags groups with clearly different surnames or birth dates before profiles load | `test_own_data.py` (no mixed groups in any sport; a different Sam Okoye is not merged) |
| T18 | An imported person who did not consent is messaged | Only listed test people become demo recipients; every other imported fan loads with `is_demo_recipient=false`, which every send segment excludes | `test_own_data.py`; `stacks.test.ts` send segment test |
| T19 | An erased fan's data is reloaded or kept (privacy, compliance) | `scripts/erase.py` starts the erasure workflow: it adds the fan's record IDs and email hashes to `pipeline/erasure/suppressed.csv`, which every pipeline run applies before matching, waits until no run of the sport is in flight, then deletes the Customer Profiles profile, the pipeline state rows, the crosswalk rows and the push decisions. The request (which holds the email) is read from S3 and deleted, so it never enters Step Functions history; the receipt holds counts and hashes only. Accepted: source systems keep their own copies, and transient raw, staging, work and matching files remain until the lifecycle rules expire them (14 to 30 days) |
| T20 | A partial or changes-only export deletes most fans | Each system's manifest declares `snapshot` or `delta`. A delta is applied to the system's last good state (upserts, plus `deletions.csv`), so a small export removes only what it lists; a delta with no previous state is refused. The build step refuses any run that would remove more than the cap (25 fans or 5%), and state is promoted only when the run finishes |
| T21 | A forged or replayed preference change opts fans in or out (spoofing, tampering) | Only principals given the `fan360-preference-centre` policy can put events on the private preferences bus, and only the one detail type; there is no bus policy, endpoint or public route. The writer validates every field against the data contract, finds exactly one profile of the named sport, and ignores a change older than the one already held, so a replay cannot reverse a newer opt-out. Failed changes dead-letter for 14 days. Accepted: a holder of the policy can change any fan's preference, as the preference center must |
| T11 | Resources are left behind and keep costing | Every resource uses a destroy removal policy; buckets empty on delete | `npm run destroy` |

## Accepted risks for a sample

- The snapshot role trust policy (T6).
- The operator role trusts the account, so any principal in the account allowed to assume it can. It
  grants only reads and dry runs, with one-hour sessions.
- The deployer runs the scripts with their own, typically broad, credentials. A production
  system would run journeys from a pipeline with a scoped role.
- Customer Profiles stores the deployer's email address on the demo fans until the stacks are
  destroyed.

## If you adapt this for real fan data

The own-data path (`docs/DATA-CONTRACT.md`) is for small, consented extracts while you evaluate. Before
production:

Treat every asset as personal data. Add a data retention plan, access logging on the bucket,
alarms on send volume and outbox `SENT` counts, a reviewed consent model with your legal team,
and deploy from a pipeline rather than a workstation.
