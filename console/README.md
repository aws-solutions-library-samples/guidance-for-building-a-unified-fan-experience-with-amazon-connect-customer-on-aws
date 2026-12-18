# Unified Fan Experience demo console

A local web page that shows the Guidance's architecture and lights each service as the console's
own AWS calls reach it. Pick a sport, run its journeys and watch the flow, with a phone beside the
map showing the email or push the demo fan would receive.

```bash
npm run console -- --recipient you@example.com
# open http://127.0.0.1:8360
```

Use the same `--recipient` you loaded the profiles with. Python 3.9 or later and `boto3`.

## What each sport shows

Pick a sport in the top bar. Each sport has six scenes, generated from `sports/<sport>.json`, so a new
sport pack appears without console changes. Each scene has a headline and story, a **Run** button, a
stopwatch, the steps the dry run checked, the phone showing what the demo fan would receive, and a live
map of the AWS resources behind it.

| Scene | What runs (dry run) |
|---|---|
| Every system, one pipeline | Reads the latest fan pipeline run for the sport: each system's delivery manifest (record counts and landing times, never the exports), the gate runs that waited and the one that started the pipeline, and the pipeline's step timings and counts. Animated at the real landing offsets: each export lands, the gate counts deliveries, then the steps light with their measured durations and the Fan 360 fills |
| One fan, one profile | Reads the source extract and the Entity Resolution output from S3, shows the demo fan's records as each system holds them (email case, phone format), the rule that joined them and the one profile, with the preference ledger where the latest record wins. Animated: the records arrive, each sends a packet down a wire into the matching rule, the rule stamps the match, then the profile builds itself and older preference records fall away |
| Scheduled email | `scripts/journey.py` checks: campaign dormant, business and send segment estimates, demo fan verified |
| Event-triggered email | The same, plus the event trigger |
| App push | `scripts/push.py`: segment snapshot to encrypted S3, snapshot check, Step Functions run, outbox decision with the Predictive Insights pick |
| Guardrails | The READY preflight: domain, key, recommender, sending identity, every campaign dormant, every demo fan loaded |

Under the run panel, one card per architecture step shows what that service did in this run, with the
number that proves it. Journey scenes show the business audience count next to the one-person send audience. **Preflight** in
the top bar runs the Guardrails scene and turns **READY**; the trust strip lights as each guarantee is
proven. **Reset** clears the trace and every result. Arrow keys move between scenes and **R** runs one.

On the map, a node lights the moment one of the console's own calls reaches it, with its latency.
Nodes drawn dashed are **observed**: work a service did on its own (the push worker the workflow
ran, the recommendation it fetched), lit only once the console reads the result back from AWS.
Select a node to see what it is, how we know it ran, and a link to it in the AWS console.
**Replay last run** replays the last run's events at reading speed.

## Safety

- Listens on `127.0.0.1` only and refuses any other address. Checks the `Host` header on every request,
  and accepts state changes only from its own page (`Origin` plus a per-start token).
- Calls AWS only as the `<Prefix>ConsoleOperator` role (one-hour sessions). Your own credentials are
  used once, to assume it. The role can read and run dry runs; starting a campaign, sending email or
  push, and writing fan data are explicitly denied.
- Every AWS call becomes a trace event with service, operation, resource name, role, latency and
  outcome. Request and response bodies are never recorded, so no fan data reaches the page.
- The console cannot send. To send one journey's email to the demo fan, use the command it prints,
  which needs the journey's exact confirmation phrase.

Nodes drawn with a dashed outline were **observed**: work a service did on its own (for example the
push worker the Step Functions workflow ran), read back from AWS rather than called by the console.

## Authors

- Mike Garbuz
- Lindy Anderson
