# Data contract: bring your own fan data

This Guidance runs on synthetic fans by default. This page describes what your own exports need to
look like, how they are matched into one fan per person, and how to run the Guidance on them without
any message reaching a real fan.

> This is sample code, for non-production usage. Work with your security, privacy and legal teams
> before you load real personal data, and start with a small extract.

## The path

```bash
# 1. Describe your exports: copy the worked example and edit the file names and columns.
cp -r examples/own-data my-data
# 2. Validate. Reports counts only, never a value, and writes nothing.
python3 scripts/import.py --mapping my-data/mapping.json --check
# 3. Write the layout the Guidance reads (my-data/ and imported-data/ are git-ignored).
python3 scripts/import.py --mapping my-data/mapping.json --out imported-data
# 4. Match records into fans, and review the match report before loading anything.
python3 scripts/identity.py --sport cricket --data imported-data
python3 scripts/match_report.py --sport cricket --data imported-data --review 20
# 5. Load through the fan pipeline (profiles, preferences, devices, interactions), then retrain.
python3 scripts/drop.py --sport cricket --data imported-data --wait
python3 scripts/predictive.py load --catalog-only --sport cricket --data imported-data
python3 scripts/predictive.py train --retrain
# 6. Watch it in the demo console.
npm run console -- --recipient you@example.com
```

Each import targets one sport pack. Pick the pack whose journeys fit, or add your own pack under
`sports/` first (see the implementation guide).

## Landing your sources raw

You do not need to reshape your exports. Land each system's data raw (see the README's Ingest section) and
describe it in `config/sources.json`: for each feed, the contract field each of your columns holds, your
value codes, and your timestamp format if it is not ISO 8601 or epoch milliseconds. Transform does the rest
in AWS and produces the deliveries below. Redeploy after editing the file.

```json
"consents": {
  "kind": "preferences",
  "columns": { "record_id": "AccountId", "channel": "Channel", "purpose": "Purpose", "state": "OptIn", "updated_at": "UpdatedAt" },
  "values": { "state": { "TRUE": "opted_in", "FALSE": "opted_out" } },
  "formats": { "updated_at": "%d/%m/%Y %H:%M:%S" }
}
```

A stream feed carries several kinds in one feed, told apart by a type field (`"typeField": "type"` with a
mapping per type). Rows for record IDs a system did not send are dropped and counted in the manifest.

## How exports are delivered

Each source system delivers its own folder per batch, `pipeline/input/<sport>/<batch>/<system>/`, where
`<system>` is one of the `sourceSystems` in `config/identity.json`. It holds `identity.csv` (required) and
any of the files below, then `manifest.json`, written last:

```json
{"sport": "cricket", "batch": "20261111", "system": "ticketing", "records": 243, "landedAt": "2026-11-11T01:44:30+00:00"}
```

Add `"mode": "delta"` to a manifest when the system sends only changes. Its rows upsert into the system's
last good state (identity, attributes and clubs by `record_id`, devices by `device_id`, preferences by record,
channel and purpose with the latest `updated_at` winning, interactions by all four columns), and an optional
`deletions.csv` with one `record_id` column removes records. A delta's other files may name records sent in
earlier batches. The first delivery of a system must be a snapshot.

The pipeline refuses a delivery whose `records` differs from the rows in `identity.csv`, whose records carry
another system's `source_system`, or whose other files mention record IDs the system did not send. The batch
runs once every expected system has delivered. `scripts/import.py --out` writes the combined layout, and
`scripts/drop.py` splits it into one delivery per system.

## Identity records

Every source system exports one row per record it holds about a person. The columns are defined once,
in [`config/identity.json`](../config/identity.json), which the CDK stack, the data generator and the
scripts all read.

| Column | Required | Standardized before matching | Notes |
|---|---|---|---|
| `record_id` | Yes | | Unique per system. The importer prefixes it per system (`TIC-`, `MEM-`, `APP-`, `RET-`) |
| `source_system` | Yes | | One of `ticketing`, `membership`, `retail`, `app`. Set by the importer |
| `first_name` | Yes | Trimmed | |
| `last_name` | Yes | Trimmed | |
| `email` | No | Lowercased, trimmed | |
| `phone` | No | E.164 (`+19505550142`) | Any local format; numbers without a country code get `defaultCountryCode` |
| `date_of_birth` | No | `YYYY-MM-DD` | Read in any format listed in `standardise.dateFormats`. Hashed in the Entity Resolution output and never loaded into Customer Profiles |
| `postcode` | No | | A profile attribute, not a match key |

A source export can also map profile attributes, which the loader merges per fan: `membership_status`,
`membership_tier`, `member_since`, `juniors`, `games_this_season`, `last_attended`, `lifetime_spend`,
`app_user` and `club`.

## Matching rules

AWS Entity Resolution runs the rules in order, with the rule-based Simple rule type. A record that one
rule matches is not offered to the next rule.

| Rule | Keys | Why |
|---|---|---|
| `SameEmail` | `email` | Most duplicates share an email once case and whitespace are normalized |
| `SamePhoneAndSurname` | `phone`, `last_name` | A changed email still matches on phone plus surname |
| `SameNameAndBirthDate` | `first_name`, `last_name`, `date_of_birth` | No shared email or phone: the same full name and date of birth |

Name alone, or date of birth alone, is never a rule: either would merge strangers. To change the rules,
edit `rules` in `config/identity.json` and redeploy (`npm run deploy`); the stack rebuilds the schema
mapping and updates every workflow. Then rerun `scripts/identity.py` and read the match report.

Exact matching is deliberate. Entity Resolution's Advanced rule type adds fuzzy functions (Levenshtein,
Cosine, Soundex) that tolerate typos and nicknames, combined with at least one exact key; see
[Advanced rule type](https://docs.aws.amazon.com/entityresolution/latest/userguide/rule-based-mw-advanced.html).
Fuzzy rules find more duplicates and also more false merges, so measure them with the match report
before you adopt one.

## The match report

Real data has no answer key, so `scripts/match_report.py` reports what matching did:

- source records, fans, and duplicates resolved
- match-group sizes, and the rule that joined each group
- how many fans each system knows that no other system does
- groups worth checking: six or more records, or records with clearly different surnames or dates of
  birth, which usually means a rule is too loose
- a review sample of matched groups, with names, emails, phones and dates masked unless you pass
  `--reveal`

`scripts/identity.py` writes the report to `entity-resolution/match-report.json` on every run. Review it
before you load profiles.

## Preferences, interactions, devices and items

| File | Columns | Allowed values |
|---|---|---|
| Preferences | `record_id`, `channel`, `purpose`, `state`, `source`, `updated_at` | `channel`: `email`, `sms`, `push`. `purpose`: `marketing`, `partner_offers`. `state`: `opted_in`, `opted_out`. `updated_at`: `YYYY-MM-DDTHH:MM:SSZ` |
| Interactions | `record_id`, `item_id`, `event_type`, `timestamp` | `event_type`: `view`, `purchase`, `attend` |
| Devices | `device_id`, `record_id`, `platform`, `token` | `platform`: `APNS`, `APNS_SANDBOX`, `GCM`, `BAIDU`, `ADM` |
| Items | `item_id`, `category`, `name`, `club`, `venue` | |

Each can come from one export or a list of exports. Map your own codes with `values`, for example
`"values": {"state": {"Y": "opted_in", "N": "opted_out"}}`. Rows that name a record ID missing from every
identity export are counted and dropped.

For every fan, channel and purpose, the latest preference record wins; on a tie, opting out wins. Every
segment the Guidance deploys includes a preference rule, so a fan who opted out is never in an audience.

Predictive Insights needs at least 1,000 interactions from 25 fans with two or more each to train.

## Test people

List up to three consenting colleagues under `testPeople`, with every email address each one uses in
your exports. They become the sport's three demo fans. The loader gives them plus-addressed variants of
your `--recipient` and opts them in to email and push marketing, so they are the only people a send
segment can reach. Everyone else loads with `is_demo_recipient=false`, which no send segment admits, so
no campaign this Guidance deploys can message them. Push stays dry-run whatever you load.

## What leaves your machine

| Data | Where it goes |
|---|---|
| Identity records | S3 data bucket, KMS-encrypted, read by Entity Resolution |
| Match output | S3, KMS-encrypted. Date of birth is hashed |
| Profiles, preferences, devices, interactions | Customer Profiles domain, KMS-encrypted. No date of birth |
| Import check and match report | Your terminal. Counts only; the review sample is masked by default |

`npm run destroy` deletes the bucket, the domain and everything in them.
