# Guidance for Building a Unified Fan Experience with Amazon Connect Customer Profiles and Entity Resolution

## Table of Contents

1. [Overview](#overview)
    - [Architecture](#architecture)
    - [Cost](#cost)
2. [Prerequisites](#prerequisites)
    - [Operating System](#operating-system)
3. [Deployment Steps](#deployment-steps)
4. [Deployment Validation](#deployment-validation)
5. [Running the Guidance](#running-the-guidance)
6. [Next Steps](#next-steps)
7. [Cleanup](#cleanup)
8. [FAQ, known issues, additional considerations, and limitations](#faq-known-issues-additional-considerations-and-limitations)
9. [Revisions](#revisions)
10. [Notices](#notices)
11. [Authors](#authors)

## Overview

This Guidance demonstrates how sports organizations resolve one identity per fan across ticketing,
membership, retail and app systems, build a Fan 360 in Amazon Connect Customer Profiles, and run
email and app push journeys that honor each fan's latest channel preference. It ships three sport
packs (cricket, rugby and soccer) that deploy the same three journey shapes from configuration,
so you can adapt it to your own sport and clubs.

> This is sample code, for non-production usage. You should work with your security and legal teams
> to meet your organizational security, regulatory and compliance requirements before deployment.

### What problem does this Guidance solve?

Fan data usually lives in separate systems that disagree on who a fan is. Ticketing has "Sam" with an
old email address, membership has "Samantha" with a new one, and the app knows a device. Marketing
teams then struggle to build an audience such as "lapsed members who accept marketing email", and
they cannot easily show that a fan's latest preference was honored when a message went out.

### How does this Guidance solve it?

- **One identity.** AWS Entity Resolution matches records across source systems, on email, phone or name
  and date of birth, and gives each person one fan ID. Customer Profiles matching is turned off, so there is a single identity authority.
- **See it run.** A local demo console lights the architecture from its own AWS calls as each journey
  runs, with a phone showing the message the demo fan would receive.
- **One profile.** Resolved fans, channel preferences, devices and interactions load into Customer
  Profiles. Each preference becomes a profile attribute such as `can_email_marketing`.
- **Preference-aware audiences.** Every segment includes a channel preference rule; a unit test fails
  the build if one does not.
- **Three journey shapes per sport.** A scheduled email, an event-triggered email and a recommended app
  push, all generated from `sports/<sport>.json`.
- **Nothing reaches a real fan.** Fans are synthetic. Each journey has a send segment limited to one
  demo fan whose address is a plus-addressed variant of yours, campaigns deploy dormant, and push runs
  in dry-run mode.

### Journeys in each sport pack

| Sport | Scheduled email | Event-triggered email | App push with Predictive Insights |
|---|---|---|---|
| Cricket | `cricket-winback`: lapsed members | `cricket-rainout`: ticket credit when a match is abandoned | `cricket-next-game`: next fixture for families with juniors |
| Rugby | `rugby-renewal`: season-ticket holders | `rugby-home-win`: merchandise offer after a home win | `rugby-test-presale`: pre-sale fixture for active members |
| Soccer | `football-second-game`: first-time attendees | `football-basket`: reminder when an app basket is abandoned | `football-kids-clinic`: clinic for families with juniors |

### AWS services in this Guidance

| Service | Role |
|---|---|
| [AWS Entity Resolution](https://aws.amazon.com/entity-resolution/) | Rule-based matching across source systems |
| [Amazon Connect Customer](https://aws.amazon.com/connect/) | Customer Profiles, segments, event triggers, Predictive Insights and outbound campaigns |
| [Amazon Simple Email Service (Amazon SES)](https://aws.amazon.com/ses/) | Delivers campaign email from the instance's email domain |
| [Amazon AppFlow](https://aws.amazon.com/appflow/) | Imports the item catalog from Amazon S3 into Customer Profiles |
| [Amazon EventBridge](https://aws.amazon.com/eventbridge/) | Starts the fan pipeline when a source export lands in Amazon S3 |
| [AWS Step Functions](https://aws.amazon.com/step-functions/) | Runs the fan pipeline (match, build, load) and the batched push lane |
| [AWS Lambda](https://aws.amazon.com/lambda/) | Validates and builds fan profiles in the pipeline; rechecks preference and decides each push |
| [Amazon DynamoDB](https://aws.amazon.com/dynamodb/) | Encrypted record of every push decision |
| [AWS End User Messaging](https://aws.amazon.com/end-user-messaging/) | App push through Apple and Google push services |
| [Amazon S3](https://aws.amazon.com/s3/), [AWS KMS](https://aws.amazon.com/kms/), [IAM](https://aws.amazon.com/iam/) | Encrypted, private storage with least-privilege access |

### Architecture

![Reference architecture. Fan source systems export records to Amazon S3. AWS Entity Resolution reads them through an AWS Glue table and assigns one fan ID per person. Resolved fans load into Customer Profiles in Amazon Connect Customer, and Amazon AppFlow imports the item catalog. Segments combine sport audiences with preferences, Predictive Insights recommends items, and outbound campaigns send email through Amazon SES. A push lane of AWS Step Functions, AWS Lambda, Amazon DynamoDB and AWS End User Messaging sends app push. AWS KMS and IAM secure the data.](assets/images/architecture-overview.png)

1. Source systems land records raw in an Amazon Simple Storage Service (Amazon S3) bucket by file upload, Amazon AppFlow or Amazon Data Firehose, and a transform step maps them onto one data contract.
2. AWS Key Management Service (AWS KMS) encrypts fan data. AWS Identity and Access Management (IAM) roles give least-privilege access.
3. When every system has delivered, Amazon EventBridge starts AWS Step Functions. AWS Entity Resolution reads the records through an AWS Glue table and assigns one ID per fan.
4. When matching finishes, Step Functions loads the fans into Customer Profiles in Amazon Connect Customer. Amazon AppFlow imports the item catalog.
5. Segments combine each sport's audience with the fan's latest preference. Opt-outs arrive in seconds through Amazon EventBridge and Amazon Simple Queue Service (Amazon SQS).
6. Predictive Insights recommends items from AI models trained on fan interactions.
7. The marketing team starts outbound campaigns that email a segment on a schedule or when an event trigger fires.
8. Outbound campaigns send each email through Amazon Simple Email Service (Amazon SES), which delivers it to fans.
9. A segment snapshot in Amazon S3 starts the push workflow, which decides fans in batches. This sample caps a run at 100 fans; [docs/SCALING.md](docs/SCALING.md) shows production settings.
10. An AWS Lambda function validates each fan's push preference, gets a recommendation and records the decision in Amazon DynamoDB.
11. AWS End User Messaging delivers push notifications to fans who have opted in to them.

The [implementation guide](docs/implementation-guide/README.md) covers the design, the five workflows and
how to add a sport pack in depth, and [Well-Architected considerations](docs/guidance/WELL-ARCHITECTED.md)
explains each pillar.

### Cost

You are responsible for the cost of the AWS services used while running this Guidance. As of December
2026, the cost for running this Guidance with the default settings in the US East (N. Virginia) Region is
approximately $4.50 per month for processing about 2,400 source records (500 fans per sport, three sport
packs), with one pipeline run and one day of journeys in the month.

We recommend creating a [Budget](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-managing-costs.html)
through [AWS Cost Explorer](https://aws.amazon.com/aws-cost-management/aws-cost-explorer/) to help manage
costs. Prices are subject to change. For full details, refer to the pricing webpage for each AWS service
used in this Guidance.

### Sample Cost Table

The following table provides a sample cost breakdown for deploying this Guidance with the default
parameters in the US East (N. Virginia) Region for one month.

| AWS service | Dimensions | Cost [USD] |
|---|---|---|
| AWS Entity Resolution | One matching run over about 2,400 records, at $0.25 per 1,000 records | $0.60 |
| Amazon Connect Customer Profiles | About 1,540 profiles used on one day, at $0.005 per profile per day | $2.30 |
| Amazon Connect outbound campaigns | Six demo emails, at $0.002 per email plus Amazon SES delivery | Under $0.10 |
| Predictive Insights (billed as Customer Profiles usage) | Three demo fans a run | Under $0.01 |
| AWS End User Messaging Push | Dry run; the first 1,000,000 notifications per month are free | $0.00 |
| AWS KMS | One customer managed key | $1.00 |
| AWS Lambda, AWS Step Functions, Amazon DynamoDB, Amazon S3, Amazon AppFlow, Amazon CloudWatch Logs | Requests and storage at the sample's volumes | About $0.50 |
| **Total** | | **About $4.50 per month** |

The default data set is 500 fans and about 2,300 interactions per sport, the smallest that trains
Predictive Insights and gives every journey a real audience. Generate more with `--fans` and
`--interactions-per-fan` for better recommendations; cost grows with profiles and records. Each extra
pipeline run adds the Entity Resolution figure, and each day you use the profiles adds the Customer
Profiles figure. One sport pack costs about a third of those two figures. Predictive Insights moves to
$0.01 per profile a day, for profiles that get predictive insights, on 14 March 2027. No phone number is
claimed.

## Prerequisites

### Operating System

These deployment instructions are optimized to work on **macOS** or **Amazon Linux 2023**. Deployment on
another operating system, such as Windows, may require additional steps; on Windows, use the Windows
Subsystem for Linux.

Install the following before you deploy:

- [Node.js](https://nodejs.org/) 22 or 24, with npm.
- Python 3.9 or later, with `boto3`: `python3 -m pip install boto3`.
- The [AWS CLI v2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html),
  configured with credentials for the target account.
- Git.

On Amazon Linux 2023:

```bash
sudo dnf install -y nodejs22 nodejs22-npm python3-pip git
python3 -m pip install --user boto3
```

The AWS CDK CLI is installed with the project dependencies by `npm ci`, so it does not need a global
install.

### AWS account requirements

- Permission to create the resources above, including IAM roles.
- Room for one Amazon Connect instance. New accounts allow two; `npm run preflight` checks this.
- **Amazon SES production access before you send email.** Everything deploys and validates without it,
  but campaign sends fail with an `AccessDenied` error that has no message. Request production access in
  the Amazon SES console; AWS reviews the request, usually within a day.

### aws cdk bootstrap

This Guidance uses aws-cdk. If you are using aws-cdk for the first time, bootstrap once per account and Region, from the cloned repository after `npm ci` (step 1 below). The CDK
app runs from compiled output, so build it first:

```bash
npm run build
npx cdk bootstrap aws://ACCOUNT_ID/us-east-1
```

### Service limits

The Guidance creates one Amazon Connect instance, and new accounts allow two. AWS Entity Resolution runs
one matching job per account at a time by default, so sport packs queue behind each other. The
[implementation guide](docs/implementation-guide/README.md#quotas) lists every quota that affects the
Guidance, with a link to the Service Quotas console for each.

### Supported Regions

The Guidance was built and tested in US East (N. Virginia), `us-east-1`. The deploy refuses Regions where
Amazon Connect Customer, Customer Profiles and outbound campaigns are not all available (`SUPPORTED_REGIONS`
in `lib/config.ts`). Check AWS Entity Resolution, Predictive Insights and AWS End User Messaging Push
availability before you deploy elsewhere.

## Deployment Steps

Predictive Insights cannot create its schema until interaction and catalog data exist, so the first
deployment runs in two stages. `npm run deploy` detects which stage it is in.

1. Clone the repository and install dependencies.
   ```bash
   git clone https://github.com/aws-solutions-library-samples/guidance-for-building-a-unified-fan-experience-with-amazon-connect-customer-profiles.git
   cd guidance-for-building-a-unified-fan-experience-with-amazon-connect-customer-profiles
   npm ci
   export AWS_REGION=us-east-1
   ```
2. Deploy the infrastructure. This runs the tests and preflight checks, deploys three stacks, then stops
   and prints the next commands. On a new account the stack waits until Amazon SES has verified the
   Amazon Connect email domain (up to two hours; about 10 minutes in our fresh-account test). The stage
   took 14 to 25 minutes in testing. Use an address you own: the demo
   fans receive at `you+cricket-hero1@example.com` and similar addresses.
   ```bash
   export FAN360_RECIPIENT=you@example.com
   npm run deploy
   ```
3. Generate the synthetic fans for all three sport packs (local, a few seconds).
   ```bash
   npm run data
   ```
4. Land each sport's source data in Amazon S3 the way each system would: ticketing and retail upload CSV
   exports, membership arrives through Amazon AppFlow, and the club app streams events through Amazon
   Data Firehose. Transform standardizes each system in AWS, and when all four have delivered the fan
   pipeline runs Entity Resolution and loads Customer Profiles. Entity Resolution runs one job per account
   at a time, so the three sports queue; about 15 minutes each in testing.
   ```bash
   npm run land -- all --wait
   ```
   `npm run drop -- all --wait` is a faster shortcut that delivers straight to the pipeline and skips the
   landing paths and Transform.
5. Deploy the second stage. It loads the item catalog, creates the recommender and waits for training
   (1.5 to 2 hours in testing). Customer Profiles builds its recommendation tables a few minutes after the
   first catalog and interaction data arrive, so on a new account the first attempt can fail with
   "Required data table for _catalogItem is missing" (or _webAnalytics); the deploy retries every five minutes, up to six times. Training runs outside
   AWS CloudFormation, and the push journeys use a fallback item until it finishes.
   ```bash
   npm run deploy
   ```

### Deploy one sport, or add sports later

A deployment includes every sport pack unless you choose. Most organizations start with their own sport,
so set `FAN360_SPORTS` on the first deployment, for example `FAN360_SPORTS=rugby npm run deploy`. One sport
lands in about a third of the time and costs about a third as much in Entity Resolution and Customer
Profiles. Every later `npm run deploy` keeps the sports already deployed, and the scripts and demo console
work with those sports only (`all` means every deployed sport).

To add a sport, list the deployed ones and the new one:

```bash
FAN360_SPORTS=rugby,cricket npm run deploy
```

The deploy adds that sport's matching workflow, landing paths, segments, campaigns and push journey. If
`generated-data/<sport>` exists, it then imports the sport's catalog items, lands its data and retrains the
shared recommender on every sport's interactions (about an hour in testing), checking that the new sport's
items are in the model and retraining once more if they are not; otherwise it prints those commands. The other sports keep
running while it does. Removing a sport deletes its journeys and matching workflow (its fan profiles stay),
so `npm run deploy` refuses unless you add `-- --allow-removal`.

To deploy a second copy in the same account, set `DEPLOYMENT_NAME` (2 to 20 lowercase letters, digits
and hyphens) for every command. `deployment/deploy.sh` runs these steps without input for automated
validation.

### Ingest: raw, then Transform

Every source lands raw in Amazon S3 in its own format, under `raw/<sport>-<system>/`, and Transform maps it
onto the data contract. `config/sources.json` says, per source system, how it lands and which of its
columns hold each contract field, with value codes (`Y` to `opted_in`) and timestamp formats:

| If the source... | It lands through | A feed is complete when |
|---|---|---|
| Exports files | A CSV upload to `raw/<source>/<batch>/<feed>/` (by the vendor, a script or AWS Transfer Family) | An empty `_READY` file follows the files |
| Has an API with an AppFlow connector | An Amazon AppFlow flow per object, writing `raw/<source>/appflow/<feed>/` | AppFlow reports the run finished |
| Sends events | `PutRecordBatch` to the source's Amazon Data Firehose stream, writing JSON Lines to `raw/<source>/stream/<feed>/<yyyyMMdd>/` | A schedule closes yesterday's folder at 00:30 UTC |

Transform runs in AWS Step Functions with one Lambda function. It maps the feed, keeps the latest row per
key (a stream repeats a fan's profile, and Firehose delivers at least once), and once every feed of a
system is in, writes the system's delivery and manifest to the fan pipeline below. The sample lands each
system differently (ticketing and retail upload, membership through AppFlow, the app through Firehose);
`scripts/land.py --sport cricket --wait` fabricates each system's own format from the generated fans and
lands it every way. The AppFlow flows read the S3 connector as a stand-in for a SaaS source: swap the
flow's source for your connector and keep everything else.

### The fan pipeline

In production each source system (ticketing, membership, retail, the app) writes its own export, on its
own schedule, to `s3://<data bucket>/pipeline/input/<sport>/<batch>/<system>/`: `identity.csv` and any
of `attributes.csv`, `preferences.csv`, `devices.csv`, `interactions.csv` and `clubs.csv`, then
`manifest.json` last with the system's record count. Nothing runs on a laptop:

1. Each manifest's Amazon S3 event reaches Amazon EventBridge, which runs a small gate workflow in AWS
   Step Functions. The gate lists the batch's manifests and, once every expected system has delivered
   (`-c pipelineSystems=` to change which), starts the pipeline. The run is named after the sport and
   batch, so two systems landing together start it once.
2. A Lambda function checks each system's export against its manifest and the data contract (record
   count, columns, no records from another system, no orphan rows, no duplicate IDs), merges them and
   writes the standardized identity records that AWS Entity Resolution reads through its AWS Glue table.
3. The workflow starts the sport's matching job and polls it. If another job is running (one per
   account by default), it waits and retries.
4. A Lambda function turns the match output into profiles, preferences, devices and interactions,
   keeping each fan's `fan_id` stable from the previous run. It refuses a run that would remove more
   than 25 existing fans or 5% of the sport, whichever is larger (`-c pipelineMaxStale=`, `-c pipelineMaxStaleFraction=`).
5. Two Distributed Maps write the objects to Customer Profiles in batches, profiles first.
6. The last step removes fans that no longer exist and only then saves the new `fan_id` crosswalk, so a
   failed run leaves the previous one in force. A failed run can be redriven from the failed step.

**Full or changes-only exports.** Each source system declares `"mode": "snapshot"` (the default: its export
holds everything it knows) or `"delta"` (only rows that changed, plus `deletions.csv` listing record IDs it
no longer holds) in `config/sources.json`, and Transform writes it into the manifest. The pipeline keeps
each system's last good state under `pipeline/state/<sport>/current/<system>/`, applies a delta to it, and
promotes the new state only when the run finishes. A system with nothing to send delivers an empty delta.
A delta needs one snapshot first.

**Right to erasure.** `python3 scripts/erase.py --sport cricket --email someone@example.com` (or
`--fan-id`) erases a fan: their records are suppressed for every later run, then, once no pipeline run of
the sport is in flight, their Customer Profiles profile, pipeline state and push decisions are deleted. The
email never enters execution history, and the receipt in `pipeline/erasure/receipts/` holds counts and
hashes only. Erase the person in your source systems too.

`scripts/drop.py` delivers each system's export from local files for the sample and for testing
(`--stagger 15` spaces the systems out, `--systems ticketing` delivers one). The deployment's demo fans
are configuration, kept in `pipeline/config/<sport>/heroes.json`, not part of any export. `scripts/identity.py`
and `scripts/load_profiles.py` remain as developer shortcuts that do the same work from your machine.

## Deployment Validation

Each command checks a journey without changing or sending anything:

```bash
python3 scripts/journey.py all all --recipient you@example.com
python3 scripts/push.py all --recipient you@example.com --require-predictive
```

- `journey.py` checks all six email campaigns: each is dormant, its send segment holds exactly one
  profile, and that profile is the expected demo fan.
- `push.py` exports each sport's push send segment to encrypted S3, confirms it holds only that sport's
  demo fan, runs the push workflow and requires a `DRY_RUN` decision with a Predictive Insights
  recommendation.

You can also open the Amazon Connect admin website from the `ConnectAdminUrl` stack output and see the
segments, event triggers and campaigns for each sport.

## Running the Guidance

### Watch it in the demo console

The demo console is a local web page that shows the architecture and lights each service as the
console's own AWS calls reach it, with a phone beside it showing the message the demo fan would receive.

```bash
npm run console -- --recipient you@example.com
```

Open `http://127.0.0.1:8360`, select **Preflight** and wait for **READY**, then pick a sport and step
through its scenes: every system's export arriving and the pipeline run it started; one fan resolved from several systems into one profile; the scheduled email; the event-triggered email; the app push
with its Predictive Insights pick; and the guardrails. Each scene runs live, shows the business audience
next to the one-person send audience, and lights a map of the resources it touched. Select **Reset**
between runs.

Every scene is a dry run. The console listens on 127.0.0.1 only and calls AWS as the
`Fan360ConsoleOperator` role, which can read and run dry runs but cannot start a campaign, send email or
push, or write fan data. The trace lists each call's service, operation, resource, role, latency and
outcome, never request or response bodies. To send, use the command the console prints, as in the next
section. See [console/README.md](console/README.md).

### Send a journey's first email

Campaigns deploy with a dormant schedule in 2099. To send one, repeat its dry run with `--send` and the
exact phrase the dry run prints:

```bash
python3 scripts/journey.py rugby scheduled --recipient you@example.com --send \
  --confirm-send 'SEND rugby-renewal'
python3 scripts/journey.py cricket event --recipient you@example.com --send \
  --confirm-send 'SEND cricket-rainout'
```

The script repeats its checks, moves the schedule to now and starts the campaign. For an event journey it
waits for the campaign to run, then writes one synthetic `FanEvent` for that sport's demo fan, which the
event trigger matches.

### Turn on push for one test device

The push lane never sends unless you change code:

1. Add an APNs or FCM channel to the End User Messaging Push application the stack creates.
2. Put your test device token on the sport's third demo fan's `FanDevice` object.
3. In `lib/push-channel.ts`, set `PUSH_ENABLED` to `'true'` and `ALLOWED_TOKEN_SHA256` to the SHA-256
   hash of that token. The worker refuses every other token.
4. Run `npm run deploy`, then `python3 scripts/push.py cricket --recipient you@example.com`.

## Next Steps

- **Add your own sport or club.** See [Bring your own sport](#bring-your-own-sport).
- **Use your own fan data.** Map your ticketing, membership, retail and app exports onto the data
  contract, check them, and run the same pipeline on them. See [Use your own data](#use-your-own-data).
- **Plan for production volume.** [docs/SCALING.md](docs/SCALING.md) measures the push lane to 50,000 fans,
  shows the quota that limits it, and includes a load test you can run in your own account.
- **Add channels.** Outbound campaigns also send SMS and WhatsApp; each needs its own origination
  identity or business account.
- **Process events in real time.** See [Extending to real time](#extending-to-real-time).

### Extending to real time

The sample loads fans in batches. Each source system's export is matched and loaded when it lands, usually
nightly. Some parts already act within seconds. An event trigger starts its campaign as soon as a
`FanEvent` object is written, and the push worker rereads each fan's push preference just before it
decides. Two common cases need more than that.

**A fan buys a ticket and should hear about that sport straight away.** Have the ticketing system write
the purchase to Customer Profiles when it happens, with `PutProfileObject` or through the
[Customer Profiles Kinesis integration](https://docs.aws.amazon.com/connect/latest/adminguide/customer-profiles-kinesis-integration.html),
which reads a Kinesis data stream through an EventBridge pipe. Write it as a `FanEvent`, and an event
trigger on purchases can start a welcome journey for that sport. Write it as a `FanInteraction` too, and
Predictive Insights can use it. Its documentation says some personalization types learn from a user's
most recent activity when events are streamed. The purchase needs a profile to attach to. For a fan the
pipeline already knows, look the profile up by email or `fan_id`. A first-time buyer gets a profile at the
next pipeline run, when Entity Resolution can match them properly.

**A fan unsubscribes and should stop hearing from you at once.** This path is built. The preference
center puts a `Fan Preference Changed` event on the deployment's preferences bus, using the IAM policy in
the `PreferenceCentrePolicyArn` stack output (it allows that one event on that one bus). The event queues
in Amazon SQS, and a Lambda function updates the fan's `can_<channel>_<purpose>` attribute and
`FanPreference` object in Customer Profiles. In testing an opt-out reached the profile in under 4 seconds,
and the journey's send segment dropped from one fan to none. Every segment includes a preference rule, so
the next campaign run and the push worker's recheck honor it.

```bash
python3 scripts/preference.py --sport cricket --email fan@example.com --channel email --state opted_out --wait
```

The change is also recorded for the pipeline, which compares it with the source exports by `updated_at`.
A nightly export cut before the opt-out cannot undo it, and a later change in a source system still wins.
A change that cannot be applied is retried five times, then kept in the `PreferenceDeadLetterQueueUrl`
queue, so an opt-out is never dropped silently. Erasing a fan removes their real-time record too.

Ticket purchases written in real time need a scoped writer role of their own, sized against the
`PutProfileObject` quota in [docs/SCALING.md](docs/SCALING.md).

### Bring your own sport

Nothing in the stacks is specific to cricket, rugby or soccer. A sport pack in `sports/` is one
JSON file: clubs and venues, a catalog of fixtures, merchandise and experiences, membership tiers, three demo
fans, and three journeys. The stacks, segments, campaigns, event triggers and push lane are all built from
those files, so a new sport is a new file and two list entries, not new code. For example:

| Sport | Scheduled email | Event-triggered email | App push with Predictive Insights |
|---|---|---|---|
| American football | Season-ticket renewal | Merchandise offer after a playoff win | Next home game for families |
| Basketball | Win back lapsed members | Ticket offer when a star player returns from injury | Courtside experience for top spenders |

To add one, copy a pack to `sports/<sport>.json`, change its content, and add the sport to `SPORTS` in
`lib/sports.ts` and `data-generator/generate.py`. `npm test` fails if a send segment can reach anyone but
its demo fan, or a business audience is empty. The [implementation guide](docs/implementation-guide/README.md#add-a-sport-pack) has the full
procedure.

### Use your own data

The Guidance runs on synthetic fans until you point it at your own exports. Start with a small extract,
and work with your security, privacy and legal teams before you load real personal data.

```bash
cp -r examples/own-data my-data                     # a worked example: three systems, their own columns
python3 scripts/import.py --mapping my-data/mapping.json --check          # counts only, writes nothing
python3 scripts/import.py --mapping my-data/mapping.json --out imported-data
python3 scripts/identity.py --sport cricket --data imported-data          # match and read the report first
python3 scripts/match_report.py --sport cricket --data imported-data --review 20
python3 scripts/drop.py --sport cricket --data imported-data --wait       # then load through the pipeline
```

- **One contract.** [`config/identity.json`](config/identity.json) defines the identity columns and the
  matching rules. The stack builds the Entity Resolution schema mapping and rules from it, so changing a
  rule is a config change and a redeploy.
- **Three rules by default:** same email; same phone and surname; same full name and date of birth. The
  last joins a fan whose email and phone differ in every system. Date of birth is hashed in the matching
  output and never loaded into Customer Profiles.
- **A report before you load.** Real data has no answer key, so `match_report.py` shows records to fans,
  the rule behind each group, groups that look like two people, and likely splits, with a masked review
  sample.
- **Only your test people can be messaged.** List up to three consenting colleagues in the mapping. They
  become the demo fans; everyone else loads with `is_demo_recipient=false`, which no send segment admits.

[docs/DATA-CONTRACT.md](docs/DATA-CONTRACT.md) has every column, format and allowed value.

## Cleanup

```bash
npm run destroy
```

This deletes the three stacks, the data bucket and the Amazon Connect instance, which cannot be
recovered. The AWS KMS key is scheduled for deletion after seven days. Delete `generated-data/` locally
when you no longer need it.

## FAQ, known issues, additional considerations, and limitations

**Known issues**


- **The recommender reports the default schema.** CloudFormation has no property to select a custom
  recommender schema, so the stack creates `fan-recommendations` but the recommender uses the domain
  default. Training and recommendations still work.
- **The segment snapshot role trusts `profile.amazonaws.com` without conditions.** Customer Profiles
  assumes the role without source context, so `aws:SourceArn` and `aws:SourceAccount` conditions break
  snapshot export. The role can write only the push journeys' prefixes and use only this deployment's key.
- **A domain allows one item catalog.** To move from one catalog object type to another, deploy once with
  `-c itemCatalog=false`, then deploy normally.
- **Event-triggered campaigns reject entry limits.** Each event trigger limits a fan to one invocation a
  day instead.

**Troubleshooting**

| Symptom | Cause and fix |
|---|---|
| Campaign runs but sends nothing; `connect:SendOutboundEmail` AccessDenied | Amazon SES is in the sandbox. Request production access. |
| First `npm run deploy` stops after the first stage | Expected on a new account. Run steps 3 to 6. |
| `journey.py` reports a send segment estimate other than 1 | Profiles were loaded with a different `--recipient`, or not loaded. |
| Recommender stays in training | Training took 1 to 2 hours in testing. `npm run predictive -- train` waits, and push journeys use a fallback item until it is `ACTIVE`. |
| Second stage reports "Required data table for _catalogItem is missing" (or _webAnalytics) | Customer Profiles has not built its recommendation tables yet. The deploy retries for up to 25 minutes; if it still fails, wait a few minutes and run `npm run deploy` again. |
| `Fan360Engagement` waits a long time at `EmailDomainAssociation` on a new account | The stack waits, up to two hours, for Amazon SES to verify the Connect email domain (`<alias>.email.connect.aws`), because Connect refuses the sender address until then. If it times out, wait for the "DKIM setup SUCCESS" email and run `npm run deploy` again. |
| A deployment fails with file or lock errors in `node_modules` or `cdk.out` | The repository is in a folder that a sync client (OneDrive, Dropbox) is backing up. Clone it to an unsynced folder. |

**Where the sample data comes from**

All data in this repository is fictional. No customer, fan or third-party data is included.

- **`sports/*.json`:** each sport pack's clubs, venues, suburbs, fixtures, merchandise, membership tiers and
  journeys were written by hand for this Guidance. Every name is invented, and each pack states that its
  clubs, venues, suburbs and people are fictional.
- **`generated-data/`** (not committed): `data-generator/generate.py` creates the fans when you run
  `npm run data`. It uses only the Python standard library with a fixed random seed, so it produces the same
  files every time. Names come from short, self-written lists. Email addresses use the reserved
  `example.com`, `example.net` and `example.org` domains, and phone numbers use the 555-0100 to 555-0199
  range reserved for fictional use.
- **`examples/own-data/exports/`:** a small, hand-written example of what three source systems' exports might
  look like, with each system's own column names and formats. It follows the same rules: invented names,
  reserved email domains and 555-01xx phone numbers.

**Additional considerations**

- This Guidance creates an Amazon Connect instance and a customer managed AWS KMS key, which are billed
  while they exist, whether or not you run the journeys.
- Campaigns deploy with a dormant schedule, and the push lane runs in dry-run mode. Nothing is sent to a
  fan until you follow [Send a journey's first email](#send-a-journeys-first-email) or
  [Turn on push for one test device](#turn-on-push-for-one-test-device).
- See [docs/THREAT-MODEL.md](docs/THREAT-MODEL.md) for the security design and accepted risks, and
  [SECURITY.md](SECURITY.md) to report a security issue.

For any feedback, questions, or suggestions, please use the
[issues tab](https://github.com/aws-solutions-library-samples/guidance-for-building-a-unified-fan-experience-with-amazon-connect-customer-profiles/issues)
under this repo.

## Revisions

| Version | Date | Change |
|---|---|---|
| 1.0.0 | December 2026 | Initial release with cricket, rugby and soccer sport packs. |

## Notices

Customers are responsible for making their own independent assessment of the information in this
Guidance. This Guidance: (a) is for informational purposes only, (b) represents AWS current product
offerings and practices, which are subject to change without notice, and (c) does not create any
commitments or assurances from AWS and its affiliates, suppliers or licensors. AWS products or services
are provided "as is" without warranties, representations, or conditions of any kind, whether express or
implied. AWS responsibilities and liabilities to its customers are controlled by AWS agreements, and this
Guidance is not part of, nor does it modify, any agreement between AWS and its customers.

This library is licensed under the MIT-0 License. See the [LICENSE](LICENSE) file.

## Authors

- Mike Garbuz
- Lindy Anderson
