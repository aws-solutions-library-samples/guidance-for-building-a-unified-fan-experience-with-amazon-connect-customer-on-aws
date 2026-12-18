# Well-Architected considerations

Guidance for Building a Unified Fan Experience with Amazon Connect Customer Profiles and Entity Resolution. Contributors: Mike Garbuz,
Lindy Anderson.

The [AWS Well-Architected Framework](https://aws.amazon.com/architecture/well-architected/) helps you
understand the pros and cons of the decisions you make when building systems in the cloud. Each pillar
below lists the services involved, how they help, and why that matters for a sports organization running
fan journeys.

## Operational excellence

**What:** AWS Cloud Development Kit (AWS CDK), AWS Step Functions, Amazon EventBridge and Amazon
CloudWatch Logs.

**How:** Every resource deploys from code, and `npm run deploy` runs unit, infrastructure and AWS
Solutions (cdk-nag) tests first. Each source system's columns and value codes, the matching rules and
each sport's journeys live in configuration files, so adding a source system, a rule or a sport is a
configuration change. The ingest, the fan pipeline, erasure and the push lane each run in Step Functions,
which keeps a step-by-step history with AWS X-Ray tracing and logs to CloudWatch Logs for one month. A
failed pipeline run can be redriven from the step that failed. Every journey has a dry-run command that
checks the campaign, the send audience and the expected recipient without changing anything.

**Why:** Fan data arrives from systems the marketing team does not control, on schedules that change
across a season. A visible history for every run, and a safe rehearsal before every send, let a team find
what went wrong and change audiences without manual console work or surprise sends.

## Security

**What:** AWS Key Management Service (AWS KMS), AWS Identity and Access Management (IAM), Amazon Simple
Storage Service (Amazon S3) Block Public Access, and Customer Profiles preference attributes.

**How:** One customer managed key encrypts the data bucket, the Customer Profiles domain, everything
Amazon Data Firehose and AppFlow write, function environments, segment snapshots and the push decision
table. The Firehose streams and the preference queues use service-managed encryption. The
bucket blocks public access and refuses requests without TLS. IAM roles are scoped to one bucket prefix,
one key, one profile domain or one Amazon Connect instance, and the infrastructure tests fail on any
unreviewed wildcard. The preference center's policy allows one event type on one event bus. Nothing is
reachable from the internet, and the demo console listens on 127.0.0.1 only with a role that cannot send
or write fan data. Every segment includes a channel preference rule, an opt-out reaches the profile within
seconds, and the push function reads the preference again immediately before it acts. Erasure suppresses
a fan's records for every later run, keeps the email address out of execution history, and records counts
and hashes only.

**Why:** Fan records are personal data, often about children in family memberships. Least-privilege
access and encryption limit the impact of a mistake. Honoring an opt-out at once, and erasing a fan on
request, are what privacy law and fans expect.

## Reliability

**What:** Step Functions Distributed Map, Amazon Simple Queue Service (Amazon SQS) dead-letter queues,
Amazon DynamoDB point-in-time recovery, and S3 versioning.

**How:** The pipeline starts only when every expected source system has delivered, checks each delivery
against its manifest and the data contract, and refuses a run that would remove more than 25 fans or 5% of
a sport. It saves the new fan ID crosswalk only after Customer Profiles has loaded, so a failed run leaves
the previous one in force. When another Entity Resolution job is running, the pipeline waits and retries
for about four hours. Preference changes queue in Amazon SQS, are retried five times, and then wait in a
dead-letter queue, so an opt-out is never dropped silently. The push lane stops before reading any fan if
a snapshot exceeds its cap, and records every decision, including holds and missing devices, in DynamoDB.
Loads use each fan's stable ID, so a rerun updates profiles instead of duplicating them. Fan ID state and
configuration in S3 never expire, and old object versions are kept for seven days.

**Why:** A source system that sends half an export, or a run that fails halfway, should not delete fans,
give them new IDs or message them twice. Each guard turns a partial failure into a stopped run that you
can inspect and rerun.

## Performance efficiency

**What:** AWS Entity Resolution rule-based matching, Step Functions Distributed Map with Express child
workflows, Customer Profiles segments and Customer Profiles Predictive Insights.

**How:** Entity Resolution matches records in batch across every source system before they reach Customer
Profiles, so profiles load already merged. Two Distributed Maps write profile objects in batches of 100
with a concurrency of 4, about 70 objects per second, below the `PutProfileObject` rate of 100 per second.
The push lane decides fans in batches of 25 in Express child workflows, measured at 85.9 fans per second
over 50,000 fans. Segments are evaluated by Customer Profiles rather than custom queries, and one
recommender serves every sport. The batch sizes and concurrency are deployment settings, and
`docs/SCALING.md` in the repository gives production values.

**Why:** Fan engagement peaks around match days, ticket releases and the start of a season. Batching and
managed services keep that work within each service's quota, so a bigger audience takes longer rather
than failing.

## Cost optimization

**What:** Amazon Connect outbound campaigns, Customer Profiles, AWS Lambda, Step Functions and DynamoDB
on-demand capacity.

**How:** Outbound campaigns charge per message, and Customer Profiles charges only for profiles used in a
day, so idle days cost close to nothing beyond the key. Every Lambda function and workflow runs only when
data lands or a journey runs, with reserved concurrency that caps each one. Delta loads send only rows
that changed. Working data in S3 expires after 14 or 30 days, depending on its prefix. No phone number is
claimed, and `npm run destroy` removes everything.

**Why:** Fan engagement follows the fixture calendar. Paying per message and per run keeps cost in line
with the season instead of peak capacity.

## Sustainability

**What:** AWS Lambda on Arm-based AWS Graviton processors, and serverless managed services throughout.

**How:** Every Lambda function the Guidance defines runs on Graviton. (The AWS CDK helpers that
run once during deployment use their defaults.) There are no always-on servers: ingest,
matching, loading and the push lane run only when they have work, and delta loads process only what
changed. Lifecycle rules delete working data that is no longer needed.

**Why:** Running compute only for real work, on more energy-efficient processors, and storing only what
you need reduces the energy behind each fan message.
