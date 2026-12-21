# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The live map behind each scene: the real AWS resources a scene touches, as a small DAG.

A flow lays nodes out on lanes (rows) and columns. A node lights when a call the console made
matches one of its rules (service, operation, resource prefix), or, for work only AWS does,
when the console reads back the fact it produced and records an observed event. Nothing lights
that did not happen.

Flows are built per sport from the sport pack and the deployment's stack outputs, so labels
name the real segments, campaigns and tables.
"""

from __future__ import annotations

import os
import sys
from typing import Any

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts"))
from common import DEPLOYMENT, load_pack  # noqa: E402

LANES = [("people", "People"), ("ingest", "Ingest"), ("flow", "Journeys"), ("data", "Fan 360 and data"), ("trust", "Security")]

# Official AWS Architecture Icon shipped under console/web/icons, per service.
ICON = {
    "customer-profiles": "connect", "connectcampaignsv2": "connect", "entityresolution": "er", "s3": "s3", "sesv2": "ses",
    "stepfunctions": "sfn", "lambda": "lambda", "dynamodb": "dynamodb", "pinpoint": "eum", "kms": "kms", "sts": "iam",
    "iam": "iam", "actor": "sources", "inbox": "email", "phone": "mobile", "cloudformation": "iam",
    "appflow": "appflow", "firehose": "firehose", "events": "eventbridge", "sqs": "sqs",
}
SERVICE_NAME = {
    "customer-profiles": "Customer Profiles", "connectcampaignsv2": "Outbound campaigns", "entityresolution": "AWS Entity Resolution",
    "s3": "Amazon S3", "sesv2": "Amazon SES", "stepfunctions": "AWS Step Functions", "lambda": "AWS Lambda",
    "dynamodb": "Amazon DynamoDB", "pinpoint": "AWS End User Messaging", "kms": "AWS KMS", "sts": "IAM", "iam": "IAM",
    "actor": "", "inbox": "", "phone": "", "cloudformation": "AWS CloudFormation",
    "appflow": "Amazon AppFlow", "firehose": "Amazon Data Firehose", "events": "Amazon EventBridge", "sqs": "Amazon SQS",
}


SEND_SEGMENT_NOTE = "The send segment adds is_demo_recipient, so a campaign can reach only the demo fan."
CAMPAIGN_NOTE = ("Deployed dormant, sourced from the send segment only. Starting it is denied to the console; "
                 "scripts/journey.py --send needs the exact confirmation phrase.")


def node(id: str, label: str, service: str, lane: str, col: int, *, match: list[dict] | None = None,
         observed: list[dict] | None = None, resource: str = "", detail: str = "", console: str = "") -> dict[str, Any]:
    return {"id": id, "label": label, "service": service, "icon": ICON[service], "serviceName": SERVICE_NAME[service],
            "lane": lane, "col": col, "match": match or [], "observed": observed or [], "resource": resource,
            "detail": detail, "console": console}


def edge(a: str, b: str) -> dict[str, str]:
    return {"from": a, "to": b}


def _links(region: str, outputs: dict) -> dict[str, str]:
    eng, found = outputs["Engagement"], outputs["Foundation"]
    domain = eng["CustomerProfilesDomain"]
    return {
        "domain": f"https://{region}.console.aws.amazon.com/connect/v2/app/customer-profiles/domains/{domain}?region={region}",
        "bucket": f"https://s3.console.aws.amazon.com/s3/buckets/{found['DataBucketName']}?region={region}",
        "sfn": f"https://{region}.console.aws.amazon.com/states/home?region={region}#/statemachines/view/{eng['PushStateMachineArn']}",
        "outbox": f"https://{region}.console.aws.amazon.com/dynamodbv2/home?region={region}#table?name={eng['PushOutboxTableName']}",
        "kms": f"https://{region}.console.aws.amazon.com/kms/home?region={region}#/kms/keys/{found['KeyArn'].rsplit('/', 1)[-1]}",
        "ses": f"https://{region}.console.aws.amazon.com/ses/home?region={region}#/identities/{eng['SenderEmailAddress'].split('@', 1)[1]}",
        "lambda": f"https://{region}.console.aws.amazon.com/lambda/home?region={region}#/functions/{DEPLOYMENT}-push-worker",
        "push": f"https://{region}.console.aws.amazon.com/push-notifications/home?region={region}#/apps/{eng['PushApplicationId']}",
        "campaigns": f"https://{region}.console.aws.amazon.com/connect/v2/app/campaigns?region={region}",
        "er": f"https://{region}.console.aws.amazon.com/entityresolution/home?region={region}#/matching/workflows",
        "role": f"https://{region}.console.aws.amazon.com/iam/home#/roles/details/Fan360ConsoleOperator",
    }


def flows_for(sport: str, outputs: dict, region: str) -> dict[str, dict]:
    """Every scene's flow for one sport."""
    pack = load_pack(sport)
    j = pack["journeys"]
    eng, found = outputs["Engagement"], outputs["Foundation"]
    domain = eng["CustomerProfilesDomain"]
    link = _links(region, outputs)
    seg_ops = [{"service": "customer-profiles", "operation": op}
               for op in ("GetSegmentDefinition", "CreateSegmentEstimate", "GetSegmentEstimate")]
    hero = lambda n: pack["heroes"][n - 1]["first"]  # noqa: E731
    flagged = [h for h in pack["heroes"] if h.get("identityDemo")]
    id_hero = flagged[0] if flagged else max(pack["heroes"], key=lambda h: len(h["sources"]))

    def profiles(col: int, label: str, who: str) -> dict:
        return node("profile", label, "customer-profiles", "data", col, resource=domain, console=link["domain"],
                    match=[{"service": "customer-profiles", "operation": "SearchProfiles"}],
                    detail=f"{who}'s one profile in the Fan 360 domain, found by the plus-addressed demo email. "
                           "Attributes such as can_email_marketing come from the latest FanPreference record.")

    key = node("key", "Deployment key", "kms", "trust", 1, resource=found["KeyArn"].rsplit("/", 1)[-1], console=link["kms"],
               match=[{"service": "kms"}], observed=[{"service": "kms"}],
               detail="One customer managed key encrypts the bucket, the profile domain, snapshots, the outbox and the logs.")
    role = node("role", "Console operator role", "sts", "trust", 0, resource="Fan360ConsoleOperator", console=link["role"],
                match=[{"service": "sts"}],
                detail="The console's only credentials. It can read the deployment and run dry runs; starting a campaign, "
                       "sending email or push and writing fan data are explicitly denied.")

    identity = {
        "id": f"{sport}:identity", "title": "How one fan becomes one profile",
        "nodes": [
            node("fan", id_hero["first"], "actor", "people", 0, detail=f"{id_hero['first']} appears in {len(id_hero['sources'])} source systems "
                 "with different details. The console plays the data team."),
            node("workflow", "Identity workflow", "entityresolution", "flow", 1, resource=outputs["Identity"][f"Workflow{sport.capitalize()}"],
                 console=link["er"], match=[{"service": "entityresolution"}],
                 detail="Rule-based matching across ticketing, membership, retail and app extracts. One match ID per person."),
            node("output", "Match output", "s3", "data", 2, resource=found["DataBucketName"], console=link["bucket"],
                 match=[{"service": "s3"}],
                 detail="Entity Resolution writes the crosswalk here, SSE-KMS. The loader turns match IDs into stable fan IDs."),
            profiles(3, "Fan 360 profile", id_hero["first"]),
            key,
        ],
        "edges": [edge("fan", "workflow"), edge("workflow", "output"), edge("output", "profile"), edge("key", "output")],
    }

    def email_flow(kind: str) -> dict:
        cfg = j[kind]
        name = f"{sport}-{cfg['slug']}"
        nodes = [
            node("team", "Marketing team" if kind == "scheduled" else cfg["eventType"].replace("_", " ").capitalize(), "actor", "people", 0,
                 detail="The marketing team schedules the journey." if kind == "scheduled"
                 else "A real-world moment lands as a FanEvent object. The console plays the source system."),
            node("segment", "Business audience", "customer-profiles", "data", 1, resource=name, console=link["domain"],
                 match=seg_ops,
                 detail=f"Business segment {name}: {cfg['description'].lower()}. " + SEND_SEGMENT_NOTE),
            profiles(2, "Demo fan's profile", hero(cfg["hero"])),
            node("campaign", "Outbound campaign", "connectcampaignsv2", "flow", 2, resource=name, console=link["campaigns"],
                 match=[{"service": "connectcampaignsv2"}],
                 detail=CAMPAIGN_NOTE),
            node("ses", "Sending identity", "sesv2", "flow", 3, resource=eng["SenderEmailAddress"].split("@", 1)[1], console=link["ses"],
                 match=[{"service": "sesv2"}],
                 detail="Connect's email domain for the instance, verified in Amazon SES. Sends need SES production access."),
            node("inbox", f"{hero(cfg['hero'])}'s inbox", "inbox", "people", 4,
                 observed=[{"service": "connect-campaigns"}],
                 detail="Where the one email would land. In a dry run nothing is sent; the phone shows what would be."),
        ]
        edges = [edge("team", "segment"), edge("segment", "campaign"), edge("profile", "campaign"), edge("campaign", "ses"), edge("ses", "inbox")]
        if kind == "event":
            nodes.insert(1, node("trigger", "Event trigger", "customer-profiles", "flow", 1, resource=name, console=link["domain"],
                                 match=[{"service": "customer-profiles", "operation": "GetEventTrigger"}, {"service": "customer-profiles", "operation": "ListEventTriggers"}],
                                 detail=f"Matches FanEvent objects where sport={sport} and event_type={cfg['eventType']}, "
                                        "filtered to the send segment, at most once per fan per day."))
            edges = [edge("team", "trigger"), edge("trigger", "segment"), edge("trigger", "campaign"), edge("profile", "campaign"),
                     edge("campaign", "ses"), edge("ses", "inbox")]
        return {"id": f"{sport}:{kind}", "title": f"Where the {cfg['name'].lower()} email goes", "nodes": nodes, "edges": edges}

    push_cfg = j["push"]
    push_name = f"{sport}-{push_cfg['slug']}"
    push = {
        "id": f"{sport}:push", "title": "How a push is decided",
        "nodes": [
            node("team", "Marketing team", "actor", "people", 0, detail="Starts the push journey. The console plays the team."),
            node("segment", "Business audience", "customer-profiles", "data", 1, resource=push_name, console=link["domain"],
                 match=seg_ops, detail=f"Business segment {push_name}: {push_cfg['description'].lower()}."),
            node("snapshot", "Segment snapshot", "customer-profiles", "flow", 1, resource=f"{push_name}-send", console=link["domain"],
                 match=[{"service": "customer-profiles", "operation": "CreateSegmentSnapshot"},
                        {"service": "customer-profiles", "operation": "GetSegmentSnapshot"}],
                 detail="Exports the send segment to the encrypted bucket as JSONL, through a role that can write only this prefix."),
            node("bucket", "Snapshot in S3", "s3", "data", 2, resource=found["DataBucketName"], console=link["bucket"],
                 match=[{"service": "s3"}],
                 detail="The console reads the snapshot back and refuses to continue unless it holds exactly the demo fan."),
            node("sfn", "Push workflow", "stepfunctions", "flow", 3, resource=f"{DEPLOYMENT}-push-lane", console=link["sfn"],
                 match=[{"service": "stepfunctions"}], observed=[{"service": "stepfunctions"}],
                 detail="Reads the snapshot files from S3 and decides fans in batches, within limits set at deploy time (100 fans by default). No Lambda invokes Lambda."),
            node("worker", "Push worker", "lambda", "flow", 4, resource=f"{DEPLOYMENT}-push-worker", console=link["lambda"],
                 observed=[{"service": "lambda"}],
                 detail="Rereads the fan's push preference, reads the device, asks for a recommendation and decides. "
                        "Deployed with PUSH_ENABLED=false."),
            node("recommender", "Predictive Insights", "customer-profiles", "data", 4, resource=eng["RecommenderName"], console=link["domain"],
                 match=[{"service": "customer-profiles", "operation": "GetRecommender"}],
                 observed=[{"service": "customer-profiles", "operation": "GetProfileRecommendations"}],
                 detail=f"Ranks this sport's candidates ({push_cfg['candidates']['category']}) for each fan from the interactions it trained on."),
            node("outbox", "Decision outbox", "dynamodb", "data", 5, resource=eng["PushOutboxTableName"], console=link["outbox"],
                 match=[{"service": "dynamodb"}], observed=[{"service": "dynamodb"}],
                 detail="Every decision, with its reason and the rendered message. Encrypted with the deployment key."),
            node("eum", "End User Messaging Push", "pinpoint", "flow", 5, resource=eng["PushApplicationId"], console=link["push"],
                 match=[{"service": "pinpoint"}], observed=[{"service": "pinpoint"}],
                 detail="Would deliver through APNs or FCM. No credentials are configured and sending is off, so SendMessages is never called."),
            node("phone", f"{hero(push_cfg['hero'])}'s phone", "phone", "people", 6,
                 detail="Where the notification would appear. The phone beside the map shows the decided message."),
            node("key", "Deployment key", "kms", "trust", 2, resource=found["KeyArn"].rsplit("/", 1)[-1], console=link["kms"],
                 observed=[{"service": "kms"}], detail="Decrypts the snapshot for the console and encrypts the outbox."),
        ],
        "edges": [edge("team", "segment"), edge("segment", "snapshot"), edge("snapshot", "bucket"), edge("bucket", "sfn"), edge("sfn", "worker"),
                  edge("worker", "recommender"), edge("worker", "outbox"), edge("worker", "eum"), edge("eum", "phone"), edge("key", "bucket")],
    }

    trust = {
        "id": f"{sport}:trust", "title": "The guardrails, read from the account",
        "nodes": [
            node("console", "Demo console", "actor", "people", 0, detail="Runs on 127.0.0.1 only. Its only AWS credentials are the operator role's."),
            role,
            node("domain", "Fan 360 domain", "customer-profiles", "data", 1, resource=domain, console=link["domain"],
                 match=[{"service": "customer-profiles", "operation": "GetDomain"}], detail="Profile counts and encryption, read live."),
            node("campaigns", "Campaigns", "connectcampaignsv2", "flow", 2, console=link["campaigns"], match=[{"service": "connectcampaignsv2"}],
                 detail="Every campaign must be Initialized, never Running, before a demo."),
            node("recommender", "Predictive Insights", "customer-profiles", "data", 2, resource=eng["RecommenderName"], console=link["domain"],
                 match=[{"service": "customer-profiles", "operation": "GetRecommender"}], detail="Must be ACTIVE for the push scene."),
            node("ses", "Sending identity", "sesv2", "flow", 3, console=link["ses"], match=[{"service": "sesv2"}],
                 detail="The email domain must be verified for sending."),
            profiles(3, "Demo fans", "Each sport's three demo fans"),
            node("key", "Deployment key", "kms", "trust", 2, resource=found["KeyArn"].rsplit("/", 1)[-1], console=link["kms"],
                 match=[{"service": "kms"}], detail="Must be Enabled."),
        ],
        "edges": [edge("console", "role"), edge("role", "domain"), edge("role", "campaigns"), edge("domain", "recommender"),
                  edge("campaigns", "ses"), edge("domain", "profile"), edge("role", "key")],
    }

    idn = outputs["Identity"]
    pipe_link = f"https://{region}.console.aws.amazon.com/states/home?region={region}#/statemachines/view/{idn.get('PipelineStateMachineArn', '')}"
    gate_link = f"https://{region}.console.aws.amazon.com/states/home?region={region}#/statemachines/view/{idn.get('PipelineGateArn', '')}"
    ingest = {
        "id": f"{sport}:ingest", "title": "How every system's export becomes the Fan 360",
        "nodes": [
            node("systems", "Source systems", "actor", "people", 0,
                 detail="Ticketing, membership, retail and the club app each send data on their own schedule."),
            node("upload", "CSV upload", "s3", "ingest", 1, resource=f"raw/{sport}-ticketing, raw/{sport}-retail",
                 console=link["bucket"], observed=[{"service": "s3", "operation": "CSV upload"}],
                 detail="Systems that export files upload CSV to the raw zone, then an empty _READY file."),
            node("appflow", "AppFlow flows", "appflow", "ingest", 2, resource=f"{DEPLOYMENT}-ingest-{sport}-membership-*",
                 observed=[{"service": "appflow"}],
                 detail="A system with an AppFlow connector runs one flow per object into the raw zone. The sample's flows read the S3 connector as a stand-in."),
            node("firehose", "Firehose stream", "firehose", "ingest", 3, resource=f"{DEPLOYMENT}-ingest-{sport}-app-events",
                 observed=[{"service": "firehose"}],
                 detail="The club app streams events with PutRecordBatch; Firehose writes JSON Lines to a folder per day, closed nightly."),
            node("transform", "Raw, then Transform", "stepfunctions", "flow", 1, resource=f"{DEPLOYMENT}-ingest-transform",
                 observed=[{"service": "stepfunctions", "operation": "Transform"}],
                 detail="Maps each source's columns, codes and times onto the data contract from config/sources.json and delivers the system's batch."),
            node("gate", "Pipeline gate", "stepfunctions", "flow", 2, resource=f"{DEPLOYMENT}-pipeline-gate", console=gate_link,
                 match=[{"service": "stepfunctions", "resource": f"{DEPLOYMENT}-pipeline-gate"}],
                 detail="Each delivery's manifest runs the gate through EventBridge. It starts the pipeline once every system has delivered."),
            node("pipeline", "Fan pipeline", "stepfunctions", "flow", 3, resource=f"{DEPLOYMENT}-pipeline", console=pipe_link,
                 match=[{"service": "stepfunctions", "operation": "DescribeExecution"}, {"service": "stepfunctions", "operation": "GetExecutionHistory"}],
                 observed=[{"service": "stepfunctions", "operation": "Execution"}],
                 detail="Checks the deliveries, runs matching, builds profiles and loads them. Named per batch, so it runs once."),
            node("prepare", "Check and build", "lambda", "flow", 4, resource=f"{DEPLOYMENT}-pipeline-*", observed=[{"service": "lambda"}],
                 detail="Two functions: merge and check the deliveries, then build one profile per fan. Neither invokes another function."),
            node("drop", "Deliveries", "s3", "data", 1, resource=f"{found['DataBucketName']}/pipeline/input/{sport}/",
                 console=link["bucket"], match=[{"service": "s3", "operation": "ListObjectsV2"}, {"service": "s3", "operation": "GetObject"}],
                 detail="One folder per system per batch, SSE-KMS, with a manifest written last. The console reads the manifests only."),
            node("workflow", "Identity workflow", "entityresolution", "data", 2, resource=idn.get(f"Workflow{sport.capitalize()}", ""),
                 console=link["er"], observed=[{"service": "entityresolution"}],
                 detail="Rule-based matching across the four systems: one match ID per person."),
            node("domain", "Fan 360 domain", "customer-profiles", "data", 3, resource=domain, console=link["domain"],
                 observed=[{"service": "customer-profiles"}],
                 detail="Profiles, preferences, devices and interactions, written in batches by a Distributed Map."),
            node("optout", "Opt-out path", "sqs", "data", 4, resource=f"{DEPLOYMENT}-preference-changes",
                 observed=[{"service": "sqs"}],
                 detail="A preference centre's changes reach the profile within seconds: EventBridge bus, SQS queue with a dead-letter queue, one Lambda function."),
            key,
        ],
        "edges": [edge("systems", "upload"), edge("systems", "appflow"), edge("systems", "firehose"),
                  edge("upload", "transform"), edge("appflow", "transform"), edge("firehose", "transform"),
                  edge("transform", "drop"), edge("drop", "gate"), edge("gate", "pipeline"), edge("pipeline", "workflow"),
                  edge("pipeline", "prepare"), edge("prepare", "domain"), edge("workflow", "domain"), edge("optout", "domain"),
                  edge("key", "drop")],
    }

    return {"ingest": ingest, "identity": identity, "scheduled": email_flow("scheduled"), "event": email_flow("event"), "push": push, "trust": trust}


def check(flow: dict) -> list[str]:
    """Problems with a flow: unknown edge ends, two nodes in one cell, missing icons."""
    problems = []
    ids = {n["id"] for n in flow["nodes"]}
    cells: dict[tuple, str] = {}
    lanes = {lane for lane, _ in LANES}
    for n in flow["nodes"]:
        if n["lane"] not in lanes:
            problems.append(f"{flow['id']}: {n['id']} has unknown lane {n['lane']}")
        cell = (n["lane"], n["col"])
        if cell in cells:
            problems.append(f"{flow['id']}: {n['id']} shares a cell with {cells[cell]}")
        cells[cell] = n["id"]
        if not n["match"] and not n["observed"] and n["service"] not in {"actor", "inbox", "phone"}:
            problems.append(f"{flow['id']}: {n['id']} can never light up")
    for e in flow["edges"]:
        for end in (e["from"], e["to"]):
            if end not in ids:
                problems.append(f"{flow['id']}: edge end {end} missing")
    return problems
