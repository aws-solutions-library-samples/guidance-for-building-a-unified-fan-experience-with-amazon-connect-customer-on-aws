# Guidance for Building a Unified Fan Experience with Amazon Connect Customer Profiles and Entity Resolution

## Implementation guide

This implementation guide details how to deploy and adapt Guidance for Building a Unified Fan Experience with Amazon Connect Customer Profiles and Entity Resolution. Sports organizations hold fan data in separate ticketing, membership, retail and app systems, which makes it hard to target fans and to show that each fan's latest channel preference was honored. This Guidance lands every source system's data in Amazon Simple Storage Service (Amazon S3) and resolves one identity per fan in an event-driven pipeline. It builds a Fan 360 profile in Amazon Connect Customer Profiles, then runs the same three preference-aware journeys for cricket, rugby and soccer. Teams can start from a working pattern and adapt it to their use case through configuration changes with the same infrastructure baseline.

## Guidance overview

This section describes the problem the Guidance solves and the approach it takes.

### The fan data challenge

A sports organization meets the same fan in many places. The fan buys a ticket from the ticketing provider, renews a membership with the organization, orders a shirt from the online store, and follows the match in the club app or on TV. Each of these systems is usually separated from the other, sometimes provided by different vendors, and each keeps its own record of the fan with its own identifier. Over time the records drift apart. The fan uses a work email for tickets and a personal email for the store, the app stores the date of birth in a different format, and only one system records a phone number.

When the records cannot be joined, the organization has many partial views of the fan and no complete one. This has direct consequences on fan engagement:

- **Audiences are inaccurate.** The same person appears several times, so audience counts are inflated, a fan can receive the same message twice, and campaign results are hard to measure.
- **Consent is hard to prove.** Each system records its own marketing preference, and they disagree. Without one current answer per fan and channel, the organization risks contacting a fan who has opted out and cannot show which preference applied when a message was sent.
- **Each campaign is a project.** Building an audience such as "lapsed members who accept marketing email" means exporting data from several systems, joining it by hand and loading it into a sending tool. The work is repeated for every campaign and depends on data and engineering teams.
- **The moments that matter are missed.** Many of the best opportunities to engage a fan are short-lived: the days after a first visit, a match that is abandoned for rain, a basket left in the online store on match day. A process that joins data in a weekly or nightly batch can only react after the moment has passed.
- **Personalization is limited.** Recommending the next fixture, product or experience requires collecting the fan's interactions in one place.

This Guidance gives sports organizations a starting point for precise, personalized fan engagement. It builds one trusted profile per fan and keeps it up to date automatically. Activation journeys then use that profile to reach the right fan at the right moment, through the channel the fan has agreed to.

## Solution concepts

This section introduces the functional components of the Guidance and explains how they work together to take a fan from separate source records to a personalized message. It focuses on the role of each component. The Architecture overview and the sections that follow describe how each component is built.

### The fan data lifecycle

The Guidance organizes fan data into a lifecycle of four stages. Each stage depends on the one before it, and each removes one of the problems described in the previous section.

*Table 1: The four stages of the fan data lifecycle*

| **Stage** | **What happens** | **Why it matters** |
|---|---|---|
| Ingest and process | Each source system delivers its data to AWS, and an automated pipeline checks and maps it onto one common format | Fan data changes every day. Automating processing keeps profiles current without manual exports and gives every system the same quality checks |
| Match | Records from different systems that describe the same person are linked and given a unique fan ID | Without matching, one fan counts as several, consent conflicts cannot be settled, and interactions stay split across records |
| Store the profile | The resolved fan, their preferences, devices and interactions are held in one managed profile | Storing the fan profile in a service that holds segments and campaigns provides a single source of truth for all activation journeys |
| Activate | Segments are groups of fans who match a business goal and accept communications over a channel. Campaigns reach them by email or app push notifications | This is where the unified profile produces value: relevant, timely messages that respect each fan's choices |

**Ingest and automate processing.** Source systems deliver data on their own schedules and in their own formats. Processing it by hand does not scale beyond a few systems and introduces delay and errors. The Guidance processes each source system's delivery automatically as soon as it completes, validates it against a common data contract, and starts fan matching only when every input system has delivered. Profiles therefore stay current, and a delivery that is incomplete or malformed is stopped before it can change any fan profile.

**Match records into one fan.** Matching is what turns several partial records into one fan. Everything that follows depends on it. An audience counts each person once only if records are matched. The latest preference wins only if all of a fan's preferences belong to the same fan. A recommendation draws on every interaction only if those interactions are linked to one profile. The Guidance keeps each fan's unique ID stable when matching jobs run on incremental data being delivered, so a fan's history and campaign membership carry over from one run to the next.

**Store the unified profile in a managed service.** A unified profile is only as useful as the tools that can act on it. Amazon Connect Customer Profiles stores the profile and evaluates segments, runs event triggers, produces recommendations and starts campaigns. Marketing teams can act on the profile directly, and every activation journey reads the same current data, including the fan's latest communication preferences.

**Activate the profile.** Activation uses the profile to reach fans. Segments define which group of eligible fans should receive a message, and campaigns define how and when the message is sent. Because every segment includes a channel preference rule, consent is applied at the point where the segment audience is built, and the push notification path checks consent again just before each notification is sent.

### Key components and how they work together

The following components implement the lifecycle. Each one prepares the input that the next one needs.

#### Data ingestion and the delivery manifest

You can ingest raw data to Amazon S3 in different ways for different source systems: file uploads for systems which allow exports, ingestion through an Amazon AppFlow connector from a software as a service (SaaS) application, or streaming events to Amazon Data Firehose stream. A transform step maps each source system's columns, codes and date formats onto one data contract, so that every later stage works with the same fields regardless of the source.

This Guidance needs to know when a delivery is complete. A system's export can consist of several files that arrive over minutes or hours, and processing the first file before the last one has arrived would produce an incomplete or inconsistent profile. The Guidance solves this with a manifest, a small file written last for each delivery. It records the source system, the batch ID and the number of records. It also records whether the delivery is a full snapshot or only the changes since the previous one.

The manifest is what makes the pipeline event driven. Writing the manifest to Amazon S3 emits an event that Amazon EventBridge routes to an AWS Step Functions workflow, which checks whether every expected source system has delivered raw data for the same batch id. When the last manifest file is available, the processing pipeline starts. There is no fixed schedule to wait for and no process that polls for new files. The manifest also gives the pipeline the information it needs to check each delivery before it is accepted, for example that the record count matches what the system declared.

#### Record matching with AWS Entity Resolution

AWS Entity Resolution is a managed service that matches, links and enhances related records ingested from multiple applications, channels and data stores. It offers three matching techniques: rule-based matching, machine learning-based matching, and data service provider-led matching, which requires a license agreement with the provider. This Guidance uses rule-based matching, because rules can be read, reviewed and explained, which matters when the result decides who receives a marketing message.

AWS Entity Resolution processes input data with a matching workflow. The workflow reads input records from Amazon S3 through AWS Glue Data Catalog tables. A schema mapping tells the service which fields hold names, email addresses, phone numbers and dates of birth. The workflow then applies matching rules in priority order. In this Guidance the rules match fan records based on three priorities. First rule matches records with the same email address, secondly records with the same phone number and surname, and finally, records with the same full name and date of birth. Each time the workflow runs, it creates a matching job. The job reads the standardized records, applies the rules and writes its output to Amazon S3, where records of the same fan are recorded with a unique match ID. Each match group also records the number of the rule that produced it, so a privacy or marketing team can see why records were linked.

The processing pipeline starts a matching job when a batch delivery is complete and waits for it to finish. It then turns each group of matched records into one fan with a stable fan ID, ready to be loaded into the fan profile.

#### Amazon Connect Customer Profiles as the unified fan profile

Amazon Connect Customer Profiles stores a unified profile for each customer, combining attributes from many source systems with the history of their interactions. In this Guidance it holds the single profile for each fan, and it is the system of record that every activation journey reads.

Amazon Connect Customer Profiles suits this role for three reasons:

- **It is designed for profile data from many sources.** Each profile holds standard attributes, such as name, email address and phone number, together with dynamic custom attributes such as membership status or number of matches attended. Related data is stored as profile objects attached to the profile, so a fan's communication preferences, devices and interactions each keep their own structure while belonging to one fan.
- **It is the right place for communication preferences.** Each communication preference is stored as a profile object and as a profile attribute, such as `can_email_marketing`. Because segments and campaigns read the same profile, the latest preference applies everywhere as soon as it is updated. When a fan opts out of a communication preference, the change reaches the profile within seconds.
- **It is integrated with engagement and service.** Segments, event triggers, Amazon Connect Customer Profiles Predictive Insights recommendations and outbound campaigns all work directly on Amazon Connect Customer Profiles data. Agents see the same profile, with its attributes and contact history, in the Amazon Connect agent workspace. The profile does not need to be copied into a separate marketing tool, so there is no second copy to keep in sync.

Amazon Connect Customer Profiles can also resolve identities itself. This Guidance turns that feature off so that AWS Entity Resolution remains the single authority that decides which records belong to the same fan.

#### Customer Profiles segments

A segment is a group of fan profiles defined by rules based on their attributes, for example "club members with lapsed account and who accept marketing email". Segments in Amazon Connect Customer Profiles are evaluated against the current profile data, so membership of a segment changes as fans' attributes and preferences change, without anyone rebuilding the list.

Segments are what make the profile actionable. They translate a business goal, such as winning back lapsed members, into a precise audience that a campaign can use. Because they are built from resolved fans, each fan counts once. Because every segment in this Guidance includes a channel preference rule, a fan who has not agreed to receive communication from a channel is excluded from the segment audience before any campaign message is prepared.

#### Segments and activation

Activation connects a segment to a channel and a moment. In a manual process, a marketer would export a list, clean it, check consent and upload it to a sending tool for every campaign. Amazon Connect Customer Profiles automates these steps: an outbound campaign reads its audience from a segment and refreshes it on a schedule. An event trigger can start an activation journey when a fan does something that matters. The marketing team defines the audience and the message once. The service updates the segment audience based on profiles and applies the rules each time the activation runs.

Each activation use case in this Guidance starts from a segment that combines a business audience with a consent rule:

*Table 2: Activation use cases, their audiences and when fans are contacted*

| **Use case** | **Audience (segment)** | **When the fan is contacted** |
|---|---|---|
| Turn a first visit into a habit | First-time attendees who accept marketing email | On a schedule during the season |
| Recover a lost purchase | Fans who accept marketing email | When the fan abandons a basket in the app |
| Recommend the next experience | Active club members with children, who accept push notifications | When the marketing team plans the next family activation |

To keep the demonstration contained, each journey has two segments. The business segment shows the real number of fans eligible for the journey. The send segment limits delivery to one demo fan. In demo mode, a campaign sends only to the one fan in its send segment. In production, you send a campaign to all eligible members of a business segment, with no need for the extra restriction rules of the demo that create the send segment.

#### Activation campaigns

The Guidance maps each use case to one of three journey shapes, chosen by channel and trigger:

- **Scheduled email.** An outbound campaign in Amazon Connect reads its segment on a schedule and sends an email to the segment audience through Amazon Simple Email Service (Amazon SES). This shape suits journeys that follow the sporting calendar, such as season-ticket renewals or a nudge after a fan's first match. A fan enters the journey at most once in a set period.
- **Event-triggered email.** Amazon Connect Customer Profiles event trigger watches for a specific event recorded in a fan's profile, such as an abandoned basket, a rained-off match or a home win, and starts the campaign for that fan within minutes. This shape suits journeys where timing decides whether the message is useful.
- **Personalized app push.** Outbound campaigns do not send mobile push notifications, so the Guidance adds a push lane for those. The segment is exported to Amazon S3, and an AWS Step Functions workflow processes the fans in batches. For each fan, an AWS Lambda function checks the push preference and asks Predictive Insights for the most relevant item. It records the decision in Amazon DynamoDB and, when sending is turned on, sends the notification through AWS End User Messaging. This shape suits recommendations, where each fan receives a different offer, based on their previous interactions.

Every sport in the Guidance uses the same three shapes, defined in one configuration file per sport. You can configure new journeys for one sport, or add a new sport of interest, by describing its segment, trigger and message, which does not require new infrastructure.

### How the components complete the journey

Taken together, the components form one path from source systems to fan engagement. Ingestion and the manifest make sure that complete, validated data starts the pipeline as soon as it arrives. AWS Entity Resolution turns that data into one fan ID per person. Amazon Connect Customer Profiles holds that fan data, with current preferences, in the place where marketing works. Segments turn business goals into consent-aware audiences, and campaigns reach those audiences at the right moment through email or app push notifications. Each stage relies on the stage before it, so an improvement in data quality at the start, such as a new source system or a better matching rule, reaches every journey without changing the journeys themselves.

## Architecture overview

This section shows the reference architecture, explains each numbered step, and describes the workflows that run it.

### Reference architecture

![Reference architecture. Source systems land records in Amazon S3, AWS Entity Resolution assigns one fan ID per person, Customer Profiles in Amazon Connect holds the fan profile, outbound campaigns send email through Amazon SES, and a push lane of AWS Step Functions, AWS Lambda, Amazon DynamoDB and AWS End User Messaging sends app push.](images/reference-architecture.png)

*Figure 1: Reference architecture. The numbers match the architecture steps that follow.*

### Architecture steps

The numbers match the numbered steps in Figure 1.

1. Source systems land raw records in an Amazon Simple Storage Service (Amazon S3) bucket by file upload, Amazon AppFlow or Amazon Data Firehose, and a transform step maps them onto one data contract.
2. AWS Key Management Service (AWS KMS) encrypts fan data. AWS Identity and Access Management (IAM) roles give least-privilege access.
3. When every system has delivered, Amazon EventBridge starts AWS Step Functions. AWS Entity Resolution reads the records through an AWS Glue table and assigns one ID per fan.
4. When matching finishes, Step Functions loads the fans into Customer Profiles in Amazon Connect. Amazon AppFlow imports the item catalog.
5. Segments combine each sport's audience with the fan's latest preference. Opt-outs arrive in seconds through Amazon EventBridge and Amazon Simple Queue Service (Amazon SQS).
6. Predictive Insights recommends items from AI models trained on fan interactions.
7. The marketing team starts outbound campaigns that email a segment on a schedule or when an event trigger fires.
8. Outbound campaigns send each email through Amazon Simple Email Service (Amazon SES), which delivers it to fans.
9. A segment snapshot in Amazon S3 starts the push workflow, which processes fans in batches.
10. An AWS Lambda function validates each fan's push preference, gets a recommendation and records the decision in Amazon DynamoDB.
11. AWS End User Messaging delivers push notifications to fans who have opted in to them.

### How a journey is run

![How a journey runs. A segment selects fans who accept the channel, then email goes through an outbound campaign and Amazon SES, and push goes through a segment snapshot, a preference recheck and AWS End User Messaging.](images/how-a-journey-runs.png)

*Figure 2: The preference check runs twice, once when the audience is built and again just before each push notification.*

### Journey steps

The numbers match the numbered steps in Figure 2.

1. Each segment combines the sport's audience with the fan's latest channel preference, such as `can_email_marketing`. The business segment shows the real audience. The send segment also requires `is_demo_recipient`, so only the demo fan qualifies.
2. An outbound campaign reads the send segment and emails it through Amazon SES. Campaigns deploy dormant and send only when you confirm.
3. For app push, the segment is exported to Amazon S3 as a snapshot encrypted with AWS KMS. AWS Step Functions reads it in batches of 25, up to the fan cap.
4. An AWS Lambda function reads each fan's `can_push_marketing` preference again and asks Predictive Insights for a recommendation. It then sends, holds or records a dry run, and saves the decision in Amazon DynamoDB.

### Orchestration deep dive: the five workflows

This section dives deep into the orchestration that connects source systems to fan engagement. Each stage of the fan data lifecycle described in Solution concepts is orchestrated with an AWS Step Functions workflow (state machine). The section describes each workflow in turn: what starts it, the steps it runs, what it produces, and how it hands over to the next one.

The Guidance deploys five workflows. Their names start with the deployment name, fan360 by default.

*Table 3: The five workflows, what starts each one and what it produces*

| **Workflow** | **Stage** | **Started by** | **Produces** |
|---|---|---|---|
| `fan360-ingest-transform` | Ingest | A feed's completion signal: an upload's `_READY` file, an Amazon AppFlow end-of-run event, or the nightly close of a stream | One system's delivery and its `manifest.json` under `pipeline/input/` prefix in Amazon S3 |
| `fan360-pipeline-gate` | Ingest | The creation of each `manifest.json`, through Amazon EventBridge | One run of the fan pipeline, once every expected source system has delivered |
| `fan360-pipeline` | Match, build and load | The `fan360-pipeline-gate` pipeline | Fan profiles and objects in Amazon Connect Customer Profiles, and the promoted crosswalk file |
| `fan360-push-lane` | Activate | A push run, after a segment snapshot is exported to Amazon S3 | One push notification decision per fan in Amazon DynamoDB, and the notification when sending is turned on |
| `fan360-erasure` | Data subject rights | An erasure request written to Amazon S3, for example by `scripts/erase.py` | The fan's records suppressed for every later run, then their profile, pipeline state and push notification decisions deleted |

The first three workflows run in sequence; each one started by the output of the one before. The push lane runs whenever the marketing team runs a push notification journey; on profiles the pipeline has already loaded. The erasure workflow runs on request and coordinates with the pipeline so that an erased fan cannot be loaded again.

The workflows share these design rules:

- **No Lambda function invokes another.** Workflows are started by Amazon S3 events through EventBridge, by schedules, or by another workflow's SDK call.
- **No run can start itself.** `fan360-ingest-transform` reads only from the `raw/` prefix in Amazon S3 and writes only to the `pipeline/staging/` and `pipeline/input/` prefixes. No downstream operation can write to `raw/` or `pipeline/input/` prefixes.
- **Fan data stays out of logs.** Every workflow logs errors only and excludes execution data, so fan records never enter Amazon CloudWatch Logs or the execution history.
- **A failed run changes nothing.** The previous state stays in force, and a failed run can be re-run from the step that failed.

#### fan360-ingest-transform: from raw source data to a system delivery

Each source system lands its raw data in an encrypted Amazon S3 bucket, in its own format. The ingestion pattern depends on the source system:

- A system that exports files uploads CSV files to S3 prefix `raw/<sport>-<system>/<batch>/<feed>/` and writes an empty `_READY` file last.
- A system with an [Amazon AppFlow](https://docs.aws.amazon.com/appflow/latest/userguide/what-is-appflow.html) connector runs one flow per object, which writes to S3 prefix `raw/<sport>-<system>/appflow/<feed>/`.
- A system that produces streaming events calls the `PutRecordBatch` API of an [Amazon Data Firehose](https://docs.aws.amazon.com/firehose/latest/dev/what-is-this-service.html) stream. The stream writes JSON Lines to a new Amazon S3 folder each day, in S3 prefix `raw/<sport>-<system>/stream/<feed>/<yyyyMMdd>/`.

**Trigger.** Each landing path has its own completion signal, which tells this Guidance that a feed is complete:

- For a file upload, an EventBridge rule matches the Object Created S3 event of the `_READY` file.
- For AppFlow, an EventBridge rule matches the flow's successful end-of-run report.
- For a stream, an Amazon EventBridge Scheduler schedule runs at 00:30 UTC every day and closes the previous day's folder. For a continuous stream, the schedule gives one checkpoint a day. Change the schedule for more frequent checkpoints.

Each signal starts one execution of the `fan360-ingest-transform` workflow for that one feed.

**Steps.**

1. **Identify the feed.** A Choice state reads which of the three signals started the run and works out the source, the feed, the batch and the raw folder to read. For a stream, the batch is the previous day's date, mapped to an Amazon S3 prefix.
2. **Map and deliver.** One AWS Lambda function maps the source's columns, value codes and timestamp formats onto the data contract, as defined for each source system in the `config/sources.json` file provided with this Guidance. It keeps the latest row per key, because a stream repeats a fan's profile and Firehose delivers at least once. It stages the mapped feed under S3 prefix `pipeline/staging/`. When every feed that the system sends is staged for the batch, the function writes the system's delivery to S3 prefix `pipeline/input/<sport>/<batch>/<system>/`, with a `manifest.json` file written last.

**Output.** One delivery per source system and batch. The `manifest.json` file, final output written, records the sport, batch and system, the number of records, the files, the landing path, and whether the delivery is a new snapshot or a delta.

**Snapshots and deltas.** Each source system declares in `config/sources.json`, and Transform writes into its manifest, whether a delivery is a snapshot (a full output of all system data, the default) or a delta (only new changed rows, plus a `deletions.csv` file listing record IDs the system no longer holds). A system with no changes delivers an empty delta. The fan pipeline applies deltas, as described in the `fan360-pipeline` workflow below.

#### fan360-pipeline-gate: wait for every source system

Source systems deliver independently and at different times. The `fan360-pipeline-gate` (gate) makes sure the fan pipeline runs once per batch, and only when every expected system has delivered.

**Trigger.** An EventBridge rule matches the Object Created event of any `manifest.json` under the S3 prefix `pipeline/input/`. Every system's delivery therefore runs the gate once.

**Steps.**

1. **Check the manifest.** The gate reads the sport, batch and system from the object key. It ignores any object that is not a delivery manifest for a known sport and system.
2. **Find the last completed run.** The gate reads when the batch last completed a pipeline run. Only deliveries newer than that run count, so a manifest left over from an earlier run cannot complete a new batch on its own. This also lets a system deliver a correction for a batch.
3. **Count deliveries.** The gate lists the batch's manifests with an Amazon S3 SDK call and counts the systems that have delivered since the last completed run. If any expected system is missing, the gate ends and waits for the next manifest.
4. **Start the pipeline.** When every expected system has delivered, the gate starts the `fan360-pipeline` workflow. It names the run after the sport, the batch and the time of the newest manifest. Deliveries that land together therefore start one run: Step Functions refuses a second execution with the same name, and the gate treats that as already started.

The gate has no Lambda function. It uses Amazon S3 and Step Functions SDK calls only.

#### fan360-pipeline: match, build and load the fan profiles

The `fan360-pipeline` turns the batch's deliveries into one profile per fan, created in Amazon Connect Customer Profiles.

**Trigger.** The `fan360-pipeline-gate` starts `fan360-pipeline` providing the sport and relevant batch to process as input.

**Steps.**

1. **Check and merge.** A Lambda function prepares the data before the matching job:
   - It checks each delivery against its `manifest.json` file and the data contract: the record count, the columns, the source origin of records, make sure no rows for records the system does not hold are present, and no duplicate IDs.
   - It applies each delivery to the system's last good state, stored in S3 at the prefix `pipeline/state/<sport>/current/<system>/`. When processing a full snapshot, the state is fully replaced. When processing incremental data from a delta, rows are upserted by key, the communication preference with the latest `updated_at` value is used moving forward (opting out wins a tie), and records listed for deletions are removed. A delta with no earlier snapshot is refused.
   - It removes fans that have been erased or marked for suppression.
   - It writes the standardized identity records, with phones in E.164 format, emails in lowercase and dates of birth as YYYY-MM-DD, as the input to AWS Entity Resolution.
2. **Match.** The workflow starts the sport's AWS Entity Resolution matching job with an SDK call. AWS Entity Resolution runs one matching job per AWS account at a time by default. A batch for a second sport in the same account waits until the first sport's job finishes. The workflow retries the start with a growing interval for up to about four hours. It then checks the matching job status while in progress every 30 seconds and fails the run if the matching job fails or runs for more than two hours. No Lambda function waits for the job.
   - The matching job applies the rules defined in the configuration file `config/identity.json`, in priority order. As priority it matches records with the same email address, as second priority records with the same phone number and surname and finally records with the same full name and date of birth. The date of birth is hashed in the matching job output and never loaded into Amazon Connect Customer Profiles. The job writes its output to Amazon S3, which includes: every input record, with the match\_ID of the fan it belongs to, populated for every record.
3. **Build.** A Lambda function turns the matching job output into fan profiles in Amazon Connect Customer Profiles, with attributes like preferences, devices and interactions for each fan. AWS Entity Resolution creates new match IDs on every run, even for the same fan, whether the deliveries are snapshots or deltas. This Guidance therefore keeps a crosswalk reference from each source record to a unique `fan_id` and gives a group of matched records from the AWS Entity Resolution job the `fan_id` that most of its records already had from previous runs. When two groups of records merge, the `fan_id` from the larger group of records is kept; when a group of records splits, the larger group keeps the `fan_id`, and the smaller one gets a new `fan_id` that no fan has had before. The build refuses a run that would remove more than 25 existing fan profiles or 5% of the registered fans for a specific sport, whichever is larger.
4. **Load.** Two Distributed Map states in the workflow write the objects to Amazon Connect Customer Profiles in batches, through a writer Lambda function. Fan profiles are written first, followed by their attribute objects, so every preference, device and interaction is attached to the right fan. The batch size and concurrency are set at deploy time.
5. **Finish.** A Lambda function removes fans that no source system holds any more, within the same limit as the build step. It then promotes the new system state and crosswalk, and records the completed run so that later gate runs count only newer deliveries. The gate does not wait for the pipeline: it ends as soon as it has started the run.

**Output.** One `FanProfile` object per fan and one `FanPreference` object per fan, channel and purpose in Amazon Connect Customer Profiles. Each preference also becomes a profile attribute, such as `can_push_marketing`, which segments filter on. Customer Profiles matching stays off, so AWS Entity Resolution remains the single component that decides which records belong to the same fan.

#### fan360-push-lane: decide and send app push notifications

Outbound campaigns send email outreach to fans, but do not send mobile push notifications, and AWS End User Messaging Push has no audiences of its own. The `fan360-push-lane` workflow (push lane) joins the two: it reads a Customer Profiles segment in Amazon Connect Customer Profiles and decides, fan by fan, whether to send a notification and what to recommend.

**Trigger.** A push run first exports the fan segment as an encrypted snapshot to Amazon S3, under the prefix `segment-snapshots/`. When the export finishes, the run starts the workflow with the location of the snapshot's summary file. In the Guidance, `scripts/push.py` and the demo console can be used to trigger the push run. You can integrate the script in your marketing team processes as needed.

**Steps.**

1. **Count the fans.** The workflow reads the snapshot summary and counts the fans in it. The fan cap is the most fans one push run processes, 100 by default. It stops a wrong or oversized segment from reaching more fans than intended. If the snapshot holds more fans than the cap, the run stops before it reads any fan. To raise the cap for production, see below.
2. **Read the snapshot.** Two nested Distributed Map states read the snapshot's files directly from Amazon S3, one file at a time, so no profile ID passes through the workflow input.
3. **Decide each fan.** A worker Lambda function processes the fans in batches. For each fan, it reads the profile, looks up the push journey for the fan's sport (the activities and activation messages related to a sport), and checks the push notification preference of the fan again. For a fan who accepts push notifications, it asks Predictive Insights to rank the journey's candidate items, such as children's clinics for soccer. It then builds the notification from the journey's title and the top-ranked item and writes the decision to Amazon DynamoDB.
4. **Send.** When deploying this Guidance, sending is off by default, so each decision is recorded as a dry run. When sending is turned on, the function sends the notification through AWS End User Messaging for fans whose latest preference recorded is to accept push notifications.

**Output.** One push notification decision per fan is stored in Amazon DynamoDB, which records why the fan did or did not receive a message. When push sending is turned on, the workflow also sends each notification through AWS End User Messaging.

You set the fan cap, batch size and concurrency at deploy time with `-c pushMaxFans=`, `-c pushBatchSize=` and `-c pushConcurrency=` (100, 25 and 5 by default). In a load test with the fan cap raised to 50,000 fans, the lane processed 80 fans per second, limited by the Recommendation API's request rate.

**Recommendations.** Predictive Insights trains a recommender on the interactions and the item catalog in one Amazon Connect Customer Profiles domain. Each sport has a list of "items" created, which represents a list of experiences and recommendations that can be sent to customers. All sports share one Customer Profiles domain, so one item catalog and one recommender serve every sport. Amazon AppFlow imports the item catalog from Amazon S3, where it is stored as a CSV file. Each push journey passes its own candidate catalog items when it asks for a recommendation, so the recommender ranks only that sport's experiences. In your implementation, you can customize the catalog based on the experiences you want to offer to your fans.

#### fan360-erasure: remove a fan on request

The `fan360-erasure` (erasure) workflow applies a fan's right to be forgotten across this Guidance.

**Trigger.** A privacy portal, ticketing tool or script writes the request to Amazon S3 and starts the workflow with the request ID only, so the fan's email never enters the execution history. In the Guidance, `scripts/erase.py` does both.

**Steps.**

1. **Suppress.** A Lambda function adds the fan's record IDs and email hashes to a suppression list that every pipeline run applies, so the fan's records cannot be loaded again.
2. **Wait for the pipeline.** The workflow checks every minute whether a `fan360-pipeline` run for the same sport is in progress, because a run already past its checks could load the fan again. If a run is still in progress after six hours, the erasure fails with the records already suppressed, and the request can be run again.
3. **Delete.** The function deletes the fan's profile in Amazon Connect Customer Profiles, the pipeline state, crosswalk and preference-change records, and the push notification decisions from Amazon DynamoDB.

**Output.** A receipt that holds counts and hashes only. Source systems keep their own copies, and the fan must be erased there too. The Guidance does not affect any record in the source systems. Copies of the fan's old source records can remain in this Guidance's own working files in Amazon S3 (raw, staging, work and matching files) until those files expire, after 30 days at most. The suppression list stops them from being loaded again. These expiry periods are sample defaults set in the stack. Shorten them to meet your retention policy.

#### Components that run outside the workflows

Some parts of this Guidance react to events directly and do not run as Step Functions workflows:

- **Near-real-time preferences.** A preference center is the club's own website or app page where fans choose what they hear about and how. It is not part of this Guidance. The preference center puts a `Fan Preference Changed` event on this Guidance's private EventBridge event bus, using an IAM policy the stack creates that allows that one event on that one bus. The event queues in Amazon SQS, and a Lambda function updates the fans can\_\<channel\>\_\<purpose\> attribute and `FanPreference` object, ignoring a change older than the one already held. In testing, an opt-out reached the profile in under 4 seconds. Each change is also recorded for the fan pipeline, which merges it with the source exports by `updated_at`, so a nightly export cut before the opt-out cannot undo it. A change that cannot be applied is retried five times, then kept in a dead-letter queue for 14 days. In testing, `scripts/preference.py` stands in for the preference center.
- **Segments.** A segment is the group of fans a journey targets. Its rules combine the journey's audience, such as first-time attendees, with the fan's consent for the channel, such as `can_email_marketing`, so every fan in it can be contacted. Each journey has two segment definitions in Customer Profiles. The business segment holds the journey's sport, consent and audience rules, and its size is the real audience. The send segment has the same rules plus two more: the fan must be flagged as a demo recipient and must be the journey's chosen demo fan. It therefore holds at most one fan, a synthetic demo fan who also meets every business rule and whose address is a plus-addressed variant of the deployer's. Campaigns read only the send segment. You can show a stakeholder the real audience size while the campaign reaches only the deployer. In production, a campaign reads the business segment to send a notification to all eligible fans. The send segment exists only for the demo. Remove its two demo rules in production.
- **Email journeys.** Amazon Connect runs the email journeys. Scheduled journeys are outbound campaigns sourced from a send segment in demo mode, refreshed hourly and limited to one entry per fan per year. Event journeys use a Customer Profiles event trigger on the `FanEvent` object type, which matches the sport and event type and is filtered by the send segment. The trigger expires events after 15 minutes and fires at most once per fan per day.

### AWS services in this Guidance

*Table 4: AWS services used in this Guidance and their roles*

| **AWS service** | **Role** | **Description** |
|---|---|---|
| [Amazon S3](https://aws.amazon.com/s3/) | Core | Object storage layer for raw zone, deliveries, matching input and output, segment snapshots and pipeline state |
| [AWS Entity Resolution](https://aws.amazon.com/entity-resolution/) | Core | Rule-based matching that assigns one ID per fan across source systems |
| [Amazon Connect](https://aws.amazon.com/connect/) | Core | Central location for Customer Profiles, segments, event triggers, Predictive Insights and outbound campaigns |
| [AWS Step Functions](https://aws.amazon.com/step-functions/) | Core | Workflow orchestration across this Guidance. Workflows include transform, the pipeline gate, the fan pipeline, erasure and the push lane |
| [AWS Lambda](https://aws.amazon.com/lambda/) | Core | Core event-driven compute primitive used for all operations in transform, delivery checks, profile build, batch writes, near-real-time preferences, erasure and push decisions |
| [Amazon EventBridge](https://aws.amazon.com/eventbridge/) | Core | Default event bus for event driven workflows. Starts the gate when a delivery lands, closes stream folders nightly, and carries preference changes |
| [Amazon SES](https://aws.amazon.com/ses/) | Core | Managed Email Service, delivers campaign email from the instance's email domain |
| [Amazon AppFlow](https://aws.amazon.com/appflow/) | Supporting | Managed service for ingesting data from SaaS source systems with an AppFlow connector. Imports the item catalog of personalized fan activities to propose, as a CSV file |
| [Amazon Data Firehose](https://aws.amazon.com/firehose/) | Supporting | Managed service for streaming data ingestion. Lands event streams as JSON items in Amazon S3 |
| [AWS Glue](https://aws.amazon.com/glue/) | Supporting | Provides AWS Glue Data Catalog tables, used to register the schema mapped to Amazon S3 objects. AWS Entity Resolution reads source record schemas from the AWS Glue Data Catalog |
| [Amazon SQS](https://aws.amazon.com/sqs/) | Supporting | Managed queue service, used to process any fan preference change coming from external events, with a dead-letter queue |
| [Amazon DynamoDB](https://aws.amazon.com/dynamodb/) | Supporting | NoSQL serverless database, used to record every push notification decision for all fans |
| [AWS End User Messaging](https://aws.amazon.com/end-user-messaging/) | Supporting | Managed communication service which sends app push notifications through Apple and Google push services |
| [AWS KMS](https://aws.amazon.com/kms/) | Supporting | AWS Key Management Service, used to store and operate one customer managed key which encrypts fan data at rest |
| [IAM](https://aws.amazon.com/iam/) | Supporting | IAM roles apply least-privilege scoping to each service in the backend Guidance and the demo console |

### AWS Well-Architected design considerations

The [AWS Well-Architected Framework](https://aws.amazon.com/architecture/well-architected/) helps you understand the pros and cons of the decisions you make when building systems in the cloud. Each pillar below lists the AWS services that contribute to it (What), how they help (How), and why that matters for a sports organization managing its fans at scale (Why).

#### Operational excellence

**What:** AWS Cloud Development Kit (AWS CDK), AWS Step Functions, Amazon EventBridge and Amazon CloudWatch Logs.

**How:** The Guidance deploys every resource as infrastructure as code, and `npm run deploy` runs unit, infrastructure and AWS Solutions (cdk-nag) tests first. Each source system's columns and value codes, the AWS Entity Resolution matching rules and each sport's activation journeys live in configuration files, so adding a source system, changing a matching rule or supporting a new sport is a configuration change. The ingest, fan pipeline, erasure and push lane each run as an AWS Step Functions workflow, which keeps a step-by-step history of every run with AWS X-Ray tracing, and logs to Amazon CloudWatch Logs for one month. A failed pipeline run can be re-run from the step that failed. Every activation journey has a dry-run command that checks the campaign, the send audience and the expected recipient without changing anything.

**Why:** This Guidance ingests fan data from systems the marketing team does not control, on schedules that change across a season. A visible history for every run, and a safe rehearsal before every send, let a team find what went wrong and change audiences without manual work in the AWS Management Console.

#### Security

**What:** AWS Key Management Service (AWS KMS), AWS Identity and Access Management (IAM), Amazon Simple Storage Service (Amazon S3) Block Public Access, and Customer Profiles preference attributes.

**How:** One customer managed key in AWS KMS encrypts data at rest in the data bucket, the Customer Profiles domain, everything Amazon Data Firehose and Amazon AppFlow write, function environments, segment snapshots and the push decision table. Amazon Data Firehose streams and the preference queues use service-managed encryption. The Amazon S3 bucket blocks public access and refuses connections without TLS. IAM roles limit each workflow to one bucket prefix, one key, one profile domain or one Amazon Connect instance, and the infrastructure tests fail on any unreviewed wildcard in the IAM policies attached to those IAM roles. The preference center's policy allows one event type on one event bus. Nothing in this Guidance is reachable from the internet: the demo console listens on 127.0.0.1 only, with a role that cannot send messages or write fan data. To give internal users access, you would need to add an authentication layer in front of it first. Every segment includes a channel preference rule, an opt-out reaches the profile within seconds, and the push notification function checks each fan preference again immediately before sending communications. The erasure workflow suppresses a fan's records for every later run, keeps email addresses out of execution history and stores deleted record counts and hashes only.

**Why:** Fan records are personally identifiable information (PII), often about children in family memberships. Least-privilege access and encryption across this Guidance limit the impact of a mistake. Honoring an opt-out at once, and erasing a fan on request, are what privacy regulations and fans expect.

#### Reliability

**What:** Step Functions Distributed Map, Amazon Simple Queue Service (Amazon SQS) dead-letter queues, Amazon DynamoDB point-in-time recovery, and S3 versioning.

**How: The fan pipeline starts only when every expected source system has delivered new data, and checks each delivery against its manifest and the data contract. It refuses a run that would remove more than 25 fans or 5% of the fans already loaded for a sport, whichever is larger.** Both limits are set at deploy time with `-c pipelineMaxStale=` and `-c pipelineMaxStaleFraction=`. For a sport with one million fans, the default stops any run that would remove more than 50,000. It saves the new fan ID crosswalk only after Amazon Connect Customer Profiles has been updated, so a failed run leaves the previous one in force. When another AWS Entity Resolution matching job is running, and a request for a new matching job comes in, the second pipeline waits for the first job completion and retries for about four hours. Preference changes from fans are added to a queue in Amazon SQS, with preference updates retried five times, and messages that failed to process wait in a dead-letter queue, so an opt-out is never dropped silently. The push lane stops before reading any fan if a snapshot exceeds its fan cap (100 fans by default; see `fan360-push-lane`), and records every decision, including holds and missing devices, in DynamoDB. Loads use each fan's stable ID, so a rerun updates profiles instead of duplicating them. Fan ID state and configuration in Amazon S3 never expire, and old object versions are kept for seven days.

**Why:** A source system that sends half an export, or a run that fails halfway, should not delete fans, give them new IDs or message them twice. Each guard turns a partial failure into a stopped run that you can inspect and rerun.

#### Performance efficiency

**What:** AWS Entity Resolution rule-based matching, Step Functions Distributed Map with Express child workflows, Amazon Connect Customer Profiles segments and Predictive Insights.

**How:** AWS Entity Resolution matches records in batch across every source system before they reach Amazon Connect Customer Profiles, so each profile loads already merged. Two Step Functions Distributed Maps write profile objects in batches of 100 with a concurrency of 4, about 70 objects per second, below the Customer Profiles `PutProfileObject` rate of 100 requests per second. The push lane reviews fans in batches of 25 in Express child workflows of a Distributed Map, measured at 80 fans per second over 50,000 fans. Amazon Connect Customer Profiles evaluates the segments, so there are no custom queries, and one recommender serves every sport. The batch sizes and concurrency are deployment settings, and `docs/SCALING.md` in the repository gives more details on expected production values.

**Why:** Fan engagement peaks around match days, ticket releases and the start of a season. Batch processing and orchestration keep this Guidance within each service's quota, so a bigger fan audience takes longer instead of failing.

#### Cost optimization

**What:** Amazon Connect outbound campaigns, Customer Profiles, AWS Lambda, AWS Step Functions and Amazon DynamoDB on-demand capacity.

**How:** Outbound campaigns are charged per message, and Amazon Connect Customer Profiles charges only for the profiles this Guidance uses in a day, so idle days cost close to nothing beyond the $1 a month for the AWS KMS key. Every Lambda function and Step Functions workflow runs only when new data arrives or the marketing team runs an activation journey, with reserved concurrency that caps each one. Delta loads process only new or changed records from source systems, instead of a whole snapshot. This Guidance's working copies in Amazon S3, such as raw records, matching files and segment snapshots, expire after 30 days, and pipeline working files after 14 days. Source systems are not affected. No phone number is claimed in Amazon Connect, so there is no telephony cost. You can remove all resources the Guidance deploys with one command, `npm run destroy`.

**Why:** Fan engagement follows the fixture calendar. An event-driven architecture and per-message pricing keep cost in line with what the sports organization uses, instead of paying upfront for peak capacity.

#### Sustainability

**What:** AWS Lambda on Arm-based AWS Graviton processors, and serverless managed services.

**How:** Every Lambda function the Guidance defines runs on AWS Graviton processors. (The AWS CDK helpers that run once during deployment use their defaults). There are no always-on compute resources: ingest, matching, loading and the push lane only run when there is new data to process, and delta loads process only new or updated records from source systems. Lifecycle rules delete working data that is no longer needed, optimizing storage size and cost.

**Why:** Running compute only in response to real events, on more energy-efficient processors, and storing only what you need reduces the energy footprint of each fan message.

## Guidance components

This section lists the resources each stack deploys, and describes the demo console, the sport pack format and the push decision states.

### CloudFormation Stacks and their resources

*Table 5: CloudFormation stacks and the resources they deploy*

| **Stack** | **Resources** |
|---|---|
| `Fan360Foundation` | Customer managed AWS KMS key; private, encrypted, versioned Amazon S3 data bucket |
| `Fan360Identity` | AWS Glue Data Catalog tables and an AWS Entity Resolution matching workflow per sport; the data ingestion paths (AppFlow flows, Firehose streams, nightly schedules) and Transform; the fan pipeline, its gate and the erasure workflow; the near-real-time preferences bus, queue and writer |
| `Fan360Engagement` | Amazon Connect instance, Amazon Connect Customer Profiles domain and object types, message templates, the three activation journeys for each sport, the push lane, the item catalog, the recommender and the `Fan360ConsoleOperator` IAM role |

### Demo console

`npm run console -- --recipient you@example.com` starts a local web page at `http://127.0.0.1:8360`. The demo console draws the reference architecture and highlights each service as soon as API calls from the demo console reach it. A phone UI element mock shows the email or push notification the demo fan would receive. Six scenes walk through the complete flow, each running against the deployed Guidance in the backend. Below is a detail of the six scenes you can run from the demo console to simulate the complete flow.

*Table 6: Demo console scenes and what each one runs*

| **Scene** | **What runs** |
|---|---|
| Every system, one pipeline | Replays the latest fan pipeline run: each system's delivery at the time it landed, with its landing path and record count, the gate runs that waited and the one that started the run, and each pipeline step with its measured time. Reads delivery manifests and run history only |
| One fan, one profile | Reads the source extract and Entity Resolution output from S3 and shows the demo fan's records as each system holds them, the rule that joined them, the one profile created as a result and its preference ledger |
| Scheduled email | The same dry run as `scripts/journey.py`, run by the console: campaign state, business and send segment estimates, and a check that the send segment holds only the demo fan. |
| Event-triggered email | The same as the scheduled email scene, but the journey starts from an event from one of the source systems, through the event trigger |
| App push | The same dry run as `scripts/push.py`, run by the console: it shows how a segment snapshot is created, the snapshot check, the Step Functions run and the outbox decision coming from Predictive Insights. |
| Guardrails | The preflight check that runs before a demo. As the read-only operator role, the console confirms the Customer Profiles domain, the AWS KMS key, an active Predictive Insights recommender and a verified sending identity. It also confirms that every campaign is dormant and that each sport's three demo fans are loaded. It shows READY only when every check passes. |

Scenes are generated from a configuration file stored at `sports/<sport>.json`, so a new sport pack (see Add a sport pack) appears in the demo console's sport switcher without changes to the console code. Each scene draws a map of the backend resources it touches. A node highlights when the console's call reaches the backend system, and work a service did on its own is lit only once the console reads the result back. Preflight runs the guardrails scene and shows READY.

The console binds 127.0.0.1 only and refuses any other address. It uses the deployer's credentials once, to assume `Fan360ConsoleOperator`, a role with one-hour sessions that can read the deployment and run dry runs. Starting or rescheduling a campaign, sending email or push, and writing or deleting profile data are explicitly denied. Each call becomes a trace event with service, operation, resource name, role, latency and outcome. Request and response bodies are never recorded.

### Sport pack contract

Each sport pack defines three journeys: `scheduled`, `event` and `push`. Every journey has these fields:

- `slug`: the journey's name, used to name its resources.
- `audience`: profile attribute values that select the business audience, such as active season-ticket holders. The stack adds the channel preference rule.
- `hero`: which of the sport's three demo fans the send segment admits.
- Trigger: The scheduled journey runs on its campaign's schedule, and the event journey names the `eventType` that starts it, plus a `sample` event for testing. The push journey runs when a push run is started.
- Content: Email journeys have a `subject` and `body`. The push journey has a `title`, a `bodyPrefix` and the catalog `candidates` that Predictive Insights chooses from.

The stack builds each journey's segments, campaign or event trigger, and push configuration from these fields. For example:

`"journeys": {`

`"scheduled": { "slug": "renewal", "hero": 1,`

`"audience": { "membership_status": ["active"], "membership_tier": ["Season ticket"] },`

`"email": { "subject": "...", "body": "..." } },`

`"event": { "slug": "home-win", "hero": 2, "eventType": "home_win",`

`"sample": { "item_id": "MER-capital-hawks-home-jersey", "value": "20" },`

`"email": { "subject": "...", "body": "..." } },`

`"push": { "slug": "test-presale", "hero": 3,`

`"audience": { "app_user": ["true"], "membership_status": ["active"] },`

`"title": "Pre-sale opens today", "bodyPrefix": "Members get first access: ",`

`"candidates": { "category": "fixture" } }`

`}`

Resource names follow the slug. Segments are `<sport>-<slug>` and `<sport>-<slug>-send`, campaigns and event triggers `<sport>-<slug>`, and push snapshots under `segment-snapshots/<sport>-<slug>/`.

### Push decision states

The push lane's Lambda function records each push decision in DynamoDB, including why a fan did or did not receive a notification. Table 7 lists the possible states.

*Table 7: Push decision states recorded in Amazon DynamoDB*

| **State** | **Meaning** |
|---|---|
| `DRY_RUN` | The fan qualified for a segment and has a device preference, sending is off |
| `SENT` | End User Messaging accepted the notification for the one allowlisted fan |
| `HELD_PREFERENCE` | The fan no longer accepts marketing push notifications |
| `HELD_ALLOWLIST` | Sending is on, but the fan's device token is not the allowlisted one. The allowlist is a safety rail for this sample, so a test deployment can push only to your own device. For production, remove the token check from the push function and turn on sending for all opted-in fans. |
| `HELD_NO_JOURNEY` | The specific sport for which the push lane is triggered has no push journey. This happens if you add a new sport to the demo, but do not configure a push notification journey |
| `NO_DEVICE` | The fan has no receiving device registered for the demo |

## Plan your deployment

Before you deploy, review the prerequisites, the cost, the supported Regions and the service quotas.

### Prerequisites and limitations

**Prerequisites**

- An active AWS account with permission to create IAM roles and the services in this Guidance, and available quota for a new Amazon Connect instance (new accounts allow two).
- AWS CDK v2 bootstrapped in the target account and Region.
- Node.js 22 or 24, Python 3.9 or later with `boto3`, and the AWS Command Line Interface (AWS CLI) v2.
- An email address you own. The demo fans receive communications at plus-addressed variants of it, for example, [youremail+demofan001@yourdomain.com](mailto:youremail+demofan001@yourdomain.com).
- Amazon SES production access before you send email. Everything deploys and validates without it. See how to request production access in the A[mazon SES documentation](https://docs.aws.amazon.com/ses/latest/dg/request-production-access.html).

**Limitations**

- AWS Entity Resolution runs one matching job per account at a time by default. The Guidance provides a solution to wait for jobs to complete in case it needs to support multiple sports.
- A Customer Profiles domain allows one item catalog.
- The sample was built and tested in US East (N. Virginia) Region (`us-east-1`). See [Supported Regions](https://docs.aws.amazon.com/connect/latest/adminguide/regions.html).
- The demo provides synthetic fan data at deployment. Work with your security, privacy and legal teams before you load real personal data.

### Cost

You are responsible for the cost of the AWS services used while running this Guidance. We recommend creating a budget through [AWS Cost Explorer](https://aws.amazon.com/aws-cost-management/aws-cost-explorer/) to help manage costs. Prices are subject to change. For full details, refer to the pricing webpage for each AWS service used in this Guidance.

#### Sample cost table

The following table shows a sample cost breakdown for deploying this Guidance with the default parameters in the `us-east-1` (N. Virginia) Region, for one day of use with all three sport packs enabled. The estimate assumes the default synthetic data set being used: 500 fans and about 2,300 interactions per sport, about 2,400 source records and about 1,540 Customer Profiles in total. Prices are updated as of December 2026.

*Table 8: Sample cost of running the Guidance with the default data set*

| **AWS service** | **Dimensions** | **Cost (USD)** |
|---|---|---|
| AWS Entity Resolution | $0.25 per 1,000 records processed per run, one run processes about 2,400 records | About $0.60 per run |
| Customer Profiles | $0.005 per profile used in a day, capped at 30% of stored profiles per day | At most $2.30 per day of use |
| Outbound campaigns | $0.002 per email, plus Amazon SES delivery; sends reach demo fans only | Under $0.10 |
| Predictive Insights | Billed as Customer Profiles usage: $0.005 per profile used in a day until 14 March 2027, then $0.01 per profile a day for profiles that get predictive insights. | Under $0.01 |
| AWS End User Messaging Push | First 1,000,000 notifications per month free. The demo uses dry run by default | $0.00 |
| AWS KMS | $1 per customer managed key per month | $1.00 per month |
| Lambda, Step Functions, DynamoDB, Amazon S3, AppFlow, Firehose, CloudWatch Logs | Unit cost per request and per GB | Under $1.00 at the sample's volumes |

AWS Entity Resolution and Amazon Connect Customer Profiles prices scale with the amount of records and profiles processed. At $0.25 per 1,000 records, a nightly run over four million source records costs about $1,000, and Customer Profiles charges only for the profiles a journey or segment uses that day. Days with no use cost close to nothing beyond the $1 a month for the AWS KMS key.

### Security

When you build systems on AWS infrastructure, security responsibilities are shared between you and AWS. This [shared responsibility model](https://aws.amazon.com/compliance/shared-responsibility-model/) reduces your operational burden because AWS operates, manages and controls the components from the host operating system and virtualization layer down to the physical security of the facilities in which the services operate. For more information about AWS security, visit [AWS Cloud Security](https://aws.amazon.com/security/). This Guidance applies the following controls.

- No resource is reachable from the internet.
- One customer managed key encrypts the S3 bucket where records are stored, the Amazon Connect Customer Profiles domain, segment snapshots, the Amazon DynamoDB decision table, the Amazon Data Firehose output and all logs. The preference queues use Amazon SQS managed encryption.
- The preferences bus has no resource policy. Only a principal given the preference center policy (stack output `PreferenceCentrePolicyArn`) can put events on it, and only the one detail type.
- Step Functions logs errors only, without execution data, and the erasure request is read from S3, so a fan's email never enters execution history.
- The demo console listens on 127.0.0.1 only and runs as a read and dry-run operator role that is denied every send action.
- IAM roles are scoped to apply least privilege across this Guidance. Reviewed exceptions, with reasons, are in `lib/nag.ts`.
- The [threat model](../THREAT-MODEL.md) lists threats, mitigations and accepted risks.

This Guidance honors fan channel preferences in segmentation. It makes no claim of compliance with any privacy or marketing law. Work with your legal team on consent before you use real fan data.

### Data retention

Amazon Connect Customer Profiles deletes a profile that has not been updated for 366 days. In this Guidance's data bucket in Amazon S3, the copies of ingested raw records, delivery records and metadata, matching job input and output, and segment snapshots expire after 30 days, and the pipeline's working files after 14 days. These are this Guidance's working copies only. Records in your source systems are never deleted. The expiry periods are sample defaults set in the stack; change them to match your retention policy. The system state and `fan_id` crosswalk under `pipeline/state/` never expire, because the pipeline reuses each fan's ID on later runs. The DynamoDB push notification decision table has point-in-time recovery enabled. The erasure flow removes a fan's record from this Guidance (see Architecture overview). `npm run destroy` is one command you can use to delete all resources from your AWS account and data in it.

### Supported Regions

The deploy refuses Regions where Amazon Connect, Customer Profiles and outbound campaigns are not all available. Confirm AWS Entity Resolution, Predictive Insights and AWS End User Messaging Push availability for any Region other than US East (N. Virginia).

Check that these services are available in the Region you choose to deploy in. Amazon Connect features differ by Region, so check each one.

*Table 9: Services to check before you deploy outside US East (N. Virginia)*

| **AWS service** | **Supported Regions** |
|---|---|
| Amazon Connect | [Connect availability by Region](https://docs.aws.amazon.com/connect/latest/adminguide/regions.html#amazonconnect_region) |
| Amazon Connect Customer Profiles | [Customer Profiles availability by Region](https://docs.aws.amazon.com/connect/latest/adminguide/regions.html#customerprofiles_region) |
| Predictive Insights | [Predictive Insights API availability by Region](https://docs.aws.amazon.com/connect/latest/adminguide/regions.html#customerprofiles_predictiveinsightsregion) |
| Outbound campaigns | [Outbound campaigns availability by Region](https://docs.aws.amazon.com/connect/latest/adminguide/regions.html#campaigns_region) |
| AWS Entity Resolution | [AWS Entity Resolution endpoints and quotas](https://docs.aws.amazon.com/general/latest/gr/entity-resolution.html) |
| Amazon Simple Email Service (Amazon SES) | [Amazon SES endpoints and quotas](https://docs.aws.amazon.com/general/latest/gr/ses.html) |
| AWS End User Messaging | [AWS End User Messaging endpoints and quotas](https://docs.aws.amazon.com/general/latest/gr/end-user-messaging.html) |

### Quotas

*Table 10: Service quotas that affect the Guidance*

| **Quota** | **Default** | **Impact** |
|---|---|---|
| Amazon Connect instances per account | 2 | One instance per deployment; preflight checks it |
| Customer Profiles domain object types per domain | 1 | One item catalog per domain |
| Entity Resolution concurrent matching jobs | 1 per account | Batches for different sports queue; the pipeline waits and retries for about four hours. Ask for a quota increase if you are planning to support multiple sports, or clubs match nightly |
| `PutProfileObject` API rate | 100 per second per account | The pipeline loads about 70 objects per second with its default concurrency of 4, so a million fans with seven objects each take about a day |
| `GetProfileRecommendations` API rate | Not published; about 80 per second measured | Sets push throughput; see the scaling guide in the repository (`docs/SCALING.md`) |
| Amazon SES sandbox | On for new accounts | Sends fail until production access is granted, see [AWS documentation](https://docs.aws.amazon.com/ses/latest/dg/request-production-access.html) on how to activate production access. |

## Deploy the Guidance

Guidance deployment takes around three hours on a new account, most of it waiting on two AWS processes. The first stage usually takes 15 to 25 minutes. On a new account, this includes Amazon SES verifying the Amazon Connect email domain. If verification is slow, the stack waits up to two hours for it to be completed.

At the end of the second stage, Predictive Insights trains the recommender, which can take 1 to 2 hours. The [README](../../README.md) file provided with the code base has every command to deploy this Guidance step by step.

### Deploy the infrastructure

*Table 11: Tasks to deploy the infrastructure*

| **Task** | **Description** | **Skills required** |
|---|---|---|
| Clone and install | Clone the repository, run **`npm ci`** and set the `AWS_REGION`. On a new account, run **`npm run build`** and then **`npx cdk bootstrap aws://ACCOUNT_ID/us-east-1`** once, because the CDK app runs from compiled output. | Developer |
| Deploy the first stage | Set `FAN360_RECIPIENT` to an address you own and run **`npm run deploy`**. It runs the tests and preflight checks, deploys the stacks and stops with the next commands. The stage usually takes 15 to 25 minutes. On a new account, this includes waiting for Amazon SES to verify the Amazon Connect email domain, because Amazon Connect refuses the sender address until the domain is verified. The stack waits at most two hours for verification. | AWS administrator |

### Load the fans

*Table 12: Tasks to load the synthetic fans*

| **Task** | **Description** | **Skills required** |
|---|---|---|
| Generate the synthetic fans | Run `npm run data` to seed the demo Guidance with 500 fans and their source records per sport. | Developer |
| Ingest records from every source system | Run `npm run land -- all --wait`. Each synthetic system data lands raw by upload, AppFlow or Firehose, Transform pipeline maps it to data contract, and the fan pipeline runs Entity Resolution and loads Customer Profiles. Three sports are processed with the synthetic data, a sport queues for Entity Resolution; about 15 minutes per sport. | Data engineer |

### Deploy the recommender and validate

*Table 13: Tasks to deploy the recommender and validate the journeys*

| **Task** | **Description** | **Skills required** |
|---|---|---|
| Deploy the second stage | Run **`npm run deploy`** again. It loads the item catalog and creates the Amazon Connect Customer Profiles recommender without waiting for training. Amazon Connect Customer Profiles builds its recommendation tables a few minutes after the first catalog and interaction data arrive, so on a new account the first attempt can be refused; the deploy retries every five minutes, up to six times. It then runs **`npm run predictive -- train`**, which waits until the recommender is ACTIVE, which can take 1 to 2 hours. Until then the push journeys use a fallback item, so everything else can be tested. | AWS administrator |
| Validate the email journeys | Run `scripts/journey.py all` with your email address. It confirms each campaign is dormant and the send segment holds exactly the expected demo fan, associated with your email address. | Developer |
| Validate the push journeys | After training finishes, run `s`**`cripts/push.py all --require-predictive`**. It requires a `DRY_RUN` decision with an Predictive Insights recommendation for each sport. | Developer |
| Watch it run | Run `npm run console`, open `http://127.0.0.1:8360`, select **Preflight** and wait for **READY**. | Developer, marketing operations |

### Send real email (optional)

*Table 14: Tasks to send a journey's first email*

| **Task** | **Description** | **Skills required** |
|---|---|---|
| Request Amazon SES production access | In the Amazon SES console in your deployment Region, [request production access](https://docs.aws.amazon.com/ses/latest/dg/request-production-access.html). The Guidance deploys and validates without it, but campaigns fail with connect:`SendOutboundEmail` AccessDenied error until production access is granted. AWS usually reviews the request within a day. | AWS administrator |
| Rehearse the send | Run `python3` **`scripts/journey.py`** **`rugby scheduled --recipient you@example.com`**. It repeats the dry-run checks and prints the exact confirmation phrase, for example SEND rugby-renewal. | Developer |
| Send to the demo fan | Run the same command with **`--send`** **`--confirm-send 'SEND rugby-renewal'`**. The script checks again, moves the dormant schedule to now and starts the campaign. Only the journey's demo fan receives the email, at a plus-addressed variant of your address (you+rugby-hero1@example.com). For an event journey (rugby event), the script waits for the campaign to run, then writes one synthetic `FanEvent` that the event trigger matches. | Marketing operations |

### Choose which sports to deploy

A deployment includes every sport pack unless you choose. Most organizations start with their own sport. You can set the `FAN360_SPORTS` parameter on the first deployment. Later deployments keep the sports already deployed, and the scripts and demo console work with the initially selected sports only.

*Table 15: Tasks to deploy, add or remove a sport*

| **Task** | **Description** | **Skills required** |
|---|---|---|
| Deploy one sport | Run **`FAN360_SPORTS=rugby npm run deploy`** to deploy the first stage for Rugby only, then continue with the steps above. Landing and AWS Entity Resolution take about a third of the time and cost. Training still took about 50 minutes in testing. | AWS administrator |
| Add a sport | Run **`FAN360_SPORTS=rugby,cricket npm run deploy`**, listing the deployed sports and the new one. It adds the new sport's matching workflow, landing paths and journeys, imports its catalog items, lands its synthetic seed data and retrains the shared recommender. It then checks that the retrained recommender includes the new sport's catalog items, and retrains once more if it does not. The deployed sports keep running and keep their recommendations. | AWS administrator |
| Remove a sport | Run **`FAN360_SPORTS=rugby npm run deploy -- --allow-removal`**. This deletes segments, campaigns, event trigger and matching workflow for any sport that was deployed and is not in the `FAN360_SPORTS` list anymore. Its fan profiles stay in Customer Profiles until you erase or delete them. Without **`--allow-removal`** the deploy refuses. | AWS administrator |

## Use your own data

Use this procedure to run the Guidance on data from your own systems. Start with a small extract and review handling of personal data with your security, privacy and legal teams.

1. **Check an extract.** Copy `examples/own-data` to `my-data` (git ignores it) and edit `my-data/mapping.json` with each export's file and columns, your consent codes under `values`, and up to three consenting test people. Run `python3 scripts/import.py --mapping my-data/mapping.json --check`. It reports missing columns, field completeness, values it cannot standardize, duplicate IDs and orphan rows, as counts only.
2. **Preview the matching.** Run `import.py` again with `--out imported-data`, then `python3 scripts/identity.py --sport <sport> --data imported-data` and `python3 scripts/match_report.py --sport <sport> --data imported-data --review 20`. If the report shows groups that look like two people, tighten the rules in `config/identity.json`. If it shows likely splits, add or reorder rules. Redeploy and repeat. Nothing is loaded into Customer Profiles in this step.
3. **Describe each source.** In `config/sources.json`, give each source system its landing path (`upload`, `appflow` or `stream`), its mode (`snapshot` or `delta`), and for each feed the source column that holds each contract field, its value codes and its timestamp format. Redeploy.
4. **Connect each source.** Point each system at its landing path. A file export goes to `raw/<sport>-<system>/<batch>/<feed>/` followed by `_READY`. An AppFlow flow uses your connector in place of the sample's S3 source. An event source calls `PutRecordBatch` on the system's Firehose stream.
5. **Load.** The first batch from every system starts the pipeline. Follow it in the Step Functions console or the demo console's first scene, then run `python3 scripts/predictive.py train --retrain`.
6. **Connect the preference center.** Attach the `PreferenceCentrePolicyArn` policy to its role and have it put a `Fan Preference Changed` event for each change.

For a one-off trial without connecting systems, `python3 scripts/drop.py --sport <sport> --data imported-data --wait` delivers the imported data straight to the pipeline.

### Data contract

*Table 16: Data contract files and their columns*

| **Data** | **Columns** |
|---|---|
| Identity | `record_id`, `source_system`, `first_name`, `last_name`, `email`, `phone`, `date_of_birth`, `postcode` |
| Deletions (delta only) | `record_id` |
| Profile attributes | `membership_status`, `membership_tier`, `member_since`, `juniors`, `games_this_season`, `last_attended`, `lifetime_spend`, `app_user`, `club` |
| Preferences | `record_id`, `channel`, `purpose`, `state`, `source`, `updated_at` |
| Interactions | `record_id`, `item_id`, `event_type`, `timestamp` |
| Devices | `device_id`, `record_id`, `platform`, `token` |
| Items | `item_id`, `category`, `name`, `club`, `venue` |

The data contract in the repository lists every format and allowed value.

### Matching rules and the match report

The workflow uses the Simple rule type. Rules run in order, and a record that one rule matched is not offered to later rules. That keeps every group explainable by one rule, and it means a fan matched on email in two systems can stay apart from a third record that only phone or date of birth would join. The match report counts these as likely splits. Name alone or date of birth alone is never a rule, because either would merge strangers.

Entity Resolution's Advanced rule type adds fuzzy functions such as Levenshtein and Soundex, combined with at least one exact key. Fuzzy rules find more duplicates and more false merges, so measure them with the match report before you adopt one.

*Table 17: Sections of the match report*

| **Report section** | **What it tells you** |
|---|---|
| Records, fans, duplicates resolved | How much matching did |
| Group sizes, rule per group | Which rules do the work |
| Fans only in one system | Who each system knows that no other system does |
| Groups to check | Groups with clearly different surnames or dates of birth, or six or more records |
| Likely splits | Separate groups that share every key of a rule |
| Review sample | Matched groups, masked unless you pass `--reveal` |

## Add a sport pack

Nothing in the stacks is specific to the three shipped sports. Every segment, campaign, event trigger and push journey is generated from a sport pack, so American football, basketball, netball or your own league is a new JSON file and two list entries, with no new infrastructure code. For example:

*Table 18: Example journeys for new sports*

| **Sport** | **Scheduled email** | **Event-triggered email** | **App push with Predictive Insights** |
|---|---|---|---|
| American football | Season-ticket renewal | Merchandise offer after a playoff win (`event_type: playoff-win`) | Next home game for families |
| Basketball | Win back lapsed members | Ticket offer when a star player returns (`event_type: player-return`) | Courtside experience for top spenders |

Use this procedure to add your own sport, such as basketball, with its three journeys.

1. Copy an existing pack to `sports/basketball.json` and set `id` to `basketball`.
2. Replace `clubs`, `merch`, `experiences` and `membershipTiers` with your fictional or real values.
3. Edit the three `heroes` so each demo fan matches its journey's audience. Use `attributes` to pin a value, for example `{ "membership_tier": "Season ticket" }`.
4. Edit `journeys`: choose a slug, audience, event type, email content, push title and candidate category.
5. Add `basketball` to `SPORTS` in `lib/sports.ts` and in `data-generator/generate.py`. The scripts and the identity stack read those lists.
6. Run `npm test`. `test_sport_packs.py` fails if any send segment reaches anyone other than its demo fan, or if a business audience is empty.
7. Run `npm run data`, then `npm run land -- basketball --wait`. The pipeline matches and loads the new sport's fans.
8. Run `npm run deploy`, then `npm run predictive -- load --sport basketball` and `npm run predictive -- train --retrain`. A recommender that is already active keeps serving its current model until retraining on the new data finishes.
9. Validate with `python3 scripts/journey.py basketball all --recipient you@example.com` and `python3 scripts/push.py basketball --recipient you@example.com --require-predictive`.
10. Run `npm run console -- --recipient you@example.com`. Basketball appears in the sport switcher with its six scenes.

## Update the Guidance

Pull the latest code and run `npm run deploy`. Unchanged deployments skip the data bootstrap. If a change replaces the item catalog object type, deploy once with `-c itemCatalog=false` first, because a domain allows one catalog.

## Uninstall the Guidance

Run `npm run destroy` from the repository. The Amazon Connect instance cannot be recovered after deletion, and the AWS KMS key is scheduled for deletion after seven days.

## Troubleshooting

*Table 19: Common issues and how to fix them*

| **Issue** | **Solution** |
|---|---|
| A campaign runs but sends nothing, with `connect:SendOutboundEmail` AccessDenied | Amazon SES is in the sandbox. Request production access. |
| The first `npm run deploy` stops after the first stage | Expected on a new account. Load the fans, then run `npm run deploy` again. |
| `journey.py` reports a send segment estimate other than 1 | Profiles were loaded with a different recipient address, or not loaded. Land the data again with the same `FAN360_RECIPIENT`. |
| The pipeline does not start after a delivery | The gate waits for every expected system's `manifest.json`. Check that each system wrote its manifest last or change the expected systems with `-c pipelineSystems=`. |
| The pipeline refuses a run as stale | The run would remove more than 25 fans or 5% of the sport. Check the delivery is complete or raise `-c pipelineMaxStale=` and `-c pipelineMaxStaleFraction=` for a planned clean-up. |
| A run waits on the Entity Resolution job | Another sport's job is running. The pipeline retries for about four hours; request a quota increase for many nightly runs. |
| An opt-out does not reach the profile | Check the `PreferenceDeadLetterQueueUrl` queue. A change that fails five times waits there. |
| The recommender stays in training | Training took 1 to 2 hours in testing. `npm run predictive -- train` waits for it, and push journeys use a fallback item until it is ACTIVE. If the wait ends early, run `npm run predictive -- train` again; it resumes. |
| The demo console reports that the AWS config profile could not be found | The console's AWS credentials expired. Refresh them and restart the console. |
| The first deployment waits at the email domain | Verification usually takes about 10 minutes, but on a new account it can take over an hour to verify the Amazon Connect email domain (\<alias\>.email.connect.aws), and Amazon Connect refuses the sender address until it has. The stack waits up to two hours. If it times out, wait for the email that confirms DomainKeys Identified Mail (DKIM) setup, "DKIM setup SUCCESS", and run `npm run deploy` again. |
| A deployment fails with file errors in node\_modules or cdk.out | The repository is in a folder that OneDrive or another sync client backs up. Clone it to a folder that is not synced. |
| The second stage reports "Required data table for \_catalogItem is missing" (or \_webAnalytics) | Customer Profiles has not built its recommendation tables yet. The deploy retries for up to 25 minutes. If it still fails, wait a few minutes and run `npm run deploy` again. |
| `cdk bootstrap` reports "Cannot find module `dist/bin/app.js`" | The CDK app runs from compiled output. Run `npm run build`, then bootstrap again. |
| A script reports that a sport is not deployed | The deployment does not include that sport. The message gives the command to add it, for example `FAN360_SPORTS=rugby,cricket npm run deploy`. |

## Related resources

- [Predictive Insights in Customer Profiles](https://docs.aws.amazon.com/connect/latest/adminguide/customer-profiles-predictive-insights.html)
- [Create an outbound campaign using event triggers](https://docs.aws.amazon.com/connect/latest/adminguide/how-to-create-campaigns-using-event-triggers.html)
- [What is AWS Entity Resolution?](https://docs.aws.amazon.com/entityresolution/latest/userguide/what-is-service.html)
- [Distributed Map state in AWS Step Functions](https://docs.aws.amazon.com/step-functions/latest/dg/state-map-distributed.html)
- [What is Amazon AppFlow?](https://docs.aws.amazon.com/appflow/latest/userguide/what-is-appflow.html)
- [What is Amazon Data Firehose?](https://docs.aws.amazon.com/firehose/latest/dev/what-is-this-service.html)
- [What is AWS End User Messaging Push?](https://docs.aws.amazon.com/push-notifications/latest/userguide/what-is-service.html)
- [Amazon Pinpoint end of support](https://docs.aws.amazon.com/pinpoint/latest/userguide/migrate.html)

## Document history

*Table 20: Document history*

| **Change** | **Description** | **Date** |
|---|---|---|
| Initial publication | Initial release with cricket, rugby and soccer sport packs, the event-driven ingest and fan pipeline, changes-only exports, erasure, near-real-time preferences, the batched push lane, the demo console, date of birth matching and the own-data path | December 2026 |

## Contributors

- Mike Garbuz
- Lindy Anderson
- Federico Bianchi
- Alastair Cousins

## Notices

Customers are responsible for making their own independent assessment of the information in this Guidance. This Guidance: (a) is for informational purposes only, (b) represents AWS current product offerings and practices, which are subject to change without notice, and (c) does not create any commitments or assurances from AWS and its affiliates, suppliers or licensors. AWS products or services are provided "as is" without warranties, representations, or conditions of any kind, whether express or implied. AWS responsibilities and liabilities to its customers are controlled by AWS agreements, and this Guidance is not part of, nor does it modify, any agreement between AWS and its customers.
