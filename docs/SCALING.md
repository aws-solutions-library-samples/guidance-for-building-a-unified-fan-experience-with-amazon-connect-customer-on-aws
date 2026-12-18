# Scaling the Unified Fan Experience push lane

Contributors: Mike Garbuz, Lindy Anderson

The sample caps each push run at 100 fans by default, so a demo deployment can never reach a
large audience. This page explains what limits throughput in production, what we measured, and how to
measure it in your own account.

## What limits throughput

For each fan, the push worker makes three Customer Profiles calls and one DynamoDB write:

| Call | Why | Default quota |
|---|---|---|
| `SearchProfiles` | Rereads the fan's push preference, which may have changed since the snapshot | 100 requests per second |
| `GetProfileRecommendations` | Gets the Predictive Insights pick | Not published; we measured about 80 per second |
| `ListProfileObjects` | Finds the fan's push device | 100 requests per second |
| DynamoDB `PutItem` | Records the decision | On-demand table, not a constraint |

Step Functions Distributed Map runs up to 10,000 child workflows in parallel, and AWS End User
Messaging Push sends 25,000 notifications per second by default. Neither limits this lane. The Customer
Profiles API rates do, whatever service runs the loop. Quotas are from the
[Amazon Connect service quotas](https://docs.aws.amazon.com/connect/latest/adminguide/amazon-connect-service-limits.html)
and [End User Messaging Push quotas](https://docs.aws.amazon.com/push-notifications/latest/userguide/load-balancer-limits.html).

Loading profiles has the same kind of ceiling: `PutProfileObject` allows 100 requests per second, so
writing seven objects for each of a million fans takes about 19 hours at the default quota.

## Two designs we compared

**Baseline (the sample's first design).** The caller reads the segment snapshot and passes the profile IDs in
the execution input. A Distributed Map runs one Standard child workflow and one Lambda invocation per
fan, five at a time.

**Batched (the sample's push lane now).** The workflow reads the snapshot's own files from Amazon S3:

- A task reads `snapshot-summary.json`, which Customer Profiles writes next to the JSON Lines files.
- For each file, a Distributed Map reads the profile IDs with an `ItemReader` (`InputType: JSONL`),
  so no profile ID passes through the execution input.
- An `ItemBatcher` groups fans, 25 to 50 per Lambda invocation. Each invocation decides five fans at a time.
- Child workflows are Express. In the load test, concurrency and batch size are set per run so you can
  find your ceiling; in the sample's lane they are fixed at deploy time, so a caller cannot widen a run.
- The worker's SDK client uses adaptive retries, so a run slows down to the quota instead of failing.
- A `ResultWriter` writes per-batch counts to S3, so the run's output stays small at any size.

## What we measured

Dry run, US East (N. Virginia), 11 November 2026, against a domain of 1,413 profiles. Each run repeated
the 193 fans that accept push until it reached its size, and made every Customer Profiles call a real
run makes. Nothing was sent.

| Design | Fans | Child workflows at once | Fans per batch | Result | Time | Fans per second |
|---|---|---|---|---|---|---|
| Baseline | 1,000 | 5 | 1 | Succeeded | 221 s | 4.5 |
| Baseline | 10,000 | 5 | 1 | **Refused**: input was 352 KiB, over the 256 KiB limit | | |
| Batched | 5,000 | 5 | 25 | Succeeded, no throttling | 89 s | 56.5 |
| Batched | 5,000 | 10 | 25 | Succeeded | 67 s | 74.6 |
| Batched | 5,000 | 20 | 25 | Succeeded | 63 s | 79.3 |
| Batched | 5,000 | 40 | 25 | Succeeded, more throttling | 77 s | 64.6 |
| Batched | 50,000 | 20 | 50 | Succeeded, 0 failed batches | 582 s | **85.9** |

What this shows:

- **Batching is 12 times faster at the same concurrency** (56.5 against 4.5 fans per second), because
  each Lambda invocation handles many fans instead of one.
- **The baseline cannot carry a large audience.** About 7,000 profile IDs fill the 256 KiB execution
  input. Reading the snapshot from S3 removes that limit.
- **The ceiling is about 80 to 86 fans per second**, set by `GetProfileRecommendations`. Every throttled
  call in these runs was a recommendation call; `SearchProfiles` and `ListProfileObjects` were not
  throttled. Above 20 child workflows, extra concurrency only adds retries.
- **Before adaptive retries, the run at 20 child workflows failed** after 19 batches exhausted the
  default three attempts. With adaptive retries, every run completed.

At 86 fans per second, 100,000 fans take about 20 minutes and 1,000,000 fans about 3 hours 15 minutes.

## Cost of the orchestration

Prices from the AWS Price List for US East (N. Virginia), 11 November 2026. For 50,000 fans:

| | Baseline (one Standard child workflow per fan) | Batched (Express, 50 fans per child) |
|---|---|---|
| Step Functions | About 250,000 state transitions at $0.000025: **about $6.25** | 1,000 Express requests plus duration: **under $0.05** |
| Lambda | 50,000 invocations | About 1,100 invocations |

Customer Profiles charges per profile used in a day, so reading 50,000 profiles costs more than the
orchestration in either design. Check [Customer Profiles pricing](https://aws.amazon.com/connect/customer/pricing/)
for your volume.

## Raise the sample's limits for production

The push lane's limits are CDK context values, checked before any fan is read:

| Setting | Default | What it controls |
|---|---|---|
| `pushMaxFans` | 100 | Fans in one run's snapshot. A larger snapshot fails the run with `FanCapExceeded`. |
| `pushConcurrency` | 5 | Worker batches at once, and the worker's reserved concurrency. About 20 is the useful maximum at default quotas. |
| `pushBatchSize` | 25 | Fans per worker invocation. |

```bash
npx cdk deploy Fan360Engagement -c pushMaxFans=100000 -c pushConcurrency=20 -c pushBatchSize=50
```

Raise them only after the journey's send segment reaches the audience you intend, and keep
`PUSH_ENABLED=false` until a test device works.

## Going further than 86 fans per second

- **Ask for higher Customer Profiles quotas** through AWS Support, and ask what the recommender's
  request rate is for your domain. `MinProvisionedTPS` in the recommender's `InferenceConfig` sets a
  minimum; a higher value costs more.
- **Skip the recommendation where you can.** Fans who do not accept push need no recommendation (the
  worker already skips them), and you could cache one pick per segment for the run.
- **Drop the device lookup** by keeping the push token on the profile as an attribute, which saves one
  call per fan.
- **Keep the preference recheck.** It is what makes the send honor an opt-out made after the snapshot.

## Measure it in your account

The load test stack is opt-in and can never send: its worker runs with `PUSH_ENABLED=false`, its role has
no End User Messaging permission, and decisions go to the stack's own table.

```bash
npx cdk deploy Fan360LoadTest -c loadTest=true   # with DEPLOYMENT_NAME set, <Name>LoadTest
python3 scripts/load_test.py --design baseline --fans 1000
python3 scripts/load_test.py --design batched --fans 10000 --concurrency 20 --batch-size 50 --files 4
npx cdk destroy Fan360LoadTest -c loadTest=true
```

Each run prints fans per second, throttled retries per Customer Profiles operation, Lambda errors, and the
decision counts, and appends the result to `generated-data/load-test/results.jsonl`. Start at five child
workflows and raise concurrency until retries climb and throughput stops rising; that is your ceiling.
