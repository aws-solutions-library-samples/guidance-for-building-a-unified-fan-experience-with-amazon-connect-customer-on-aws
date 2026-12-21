#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""
Generate the Unified Fan Experience architecture diagrams as editable draw.io files.

Two pages:
  1. Overview: sources to identity to Fan 360 to activation, with the deployer's scripts.
  2. How a journey runs: the preference-aware email and push lanes, step by step.

Every mxgraph.aws4 name below is in VERIFIED, checked against the draw.io AWS4 sidebar
and stencil (Sidebar-AWS4.js, aws4.xml). draw.io draws an unknown name as a blank tile,
so the script refuses to write if a style uses a name outside VERIFIED.

Connect Customer Profiles, segments, profile attributes, event triggers, Predictive
Insights and outbound campaigns are features of Amazon Connect Customer with no icons of
their own. They are drawn as labelled feature tiles inside an Amazon Connect Customer group.

Usage:
  python3 docs/architecture/generate.py --verify-only
  python3 docs/architecture/generate.py --out docs/architecture/fan360
"""

import argparse
import html
import re
import os
import sys
# nosemgrep: python.lang.security.use-defused-xml.use-defused-xml -- parses only XML this script just generated
import xml.etree.ElementTree as ET  # nosec B405 # parses only XML this script just generated

# ------------------------------------------------------------------ verified names
VERIFIED_PRODUCT = {
    "connect": "#3334B9", "entity_resolution": "#8C4FFF", "end_user_messaging": "#DD344C",
    "step_functions": "#E7157B", "lambda": "#ED7100", "secrets_manager": "#DD344C",
    "key_management_service": "#DD344C", "dynamodb": "#C925D1", "s3": "#7AA116",
    "kinesis_data_streams": "#8C4FFF", "cloudtrail": "#E7157B", "appflow": "#E7157B", "simple_email_service": "#DD344C",
    "identity_and_access_management": "#DD344C", "glue": "#8C4FFF", "eventbridge": "#E7157B",
    "kinesis_data_firehose": "#8C4FFF", "sqs": "#E7157B",
}
VERIFIED_RESOURCE = {"document", "users", "mobile_client", "client", "email_notification", "role"}
VERIFIED_GROUPS = {"group_aws_cloud_alt", "group_region"}

INK = "#161D26"  # AWS brand Gray 850 for titles and labels
MUTED = "#545B64"
EXT = "#5A6570"
CONNECT = "#3334B9"
GEN = "#232F3D"
PREF = "#00802F"

PTS = ("points=[[0,0,0],[0.25,0,0],[0.5,0,0],[0.75,0,0],[1,0,0],[0,1,0],[0.25,1,0],"
       "[0.5,1,0],[0.75,1,0],[1,1,0],[0,0.25,0],[0,0.5,0],[0,0.75,0],[1,0.25,0],"
       "[1,0.5,0],[1,0.75,0]];")


def group_style(icon, chrome):
    return (PTS + "outlineConnect=0;gradientColor=none;html=1;whiteSpace=wrap;fontSize=14;"
            "fontStyle=1;container=1;pointerEvents=0;collapsible=0;recursiveResize=0;"
            "verticalAlign=top;align=left;spacingLeft=34;spacingTop=4;"
            f"shape=mxgraph.aws4.group;grIcon=mxgraph.aws4.{icon};{chrome}")


def plain_group(stroke, font, dashed=True, fill="none"):
    return ("rounded=1;arcSize=3;whiteSpace=wrap;html=1;container=1;pointerEvents=0;"
            f"collapsible=0;recursiveResize=0;fillColor={fill};strokeColor={stroke};"
            f"fontColor={font};{'dashed=1;dashPattern=8 5;' if dashed else ''}"
            "verticalAlign=top;align=left;spacingLeft=12;spacingTop=6;fontSize=14;fontStyle=1;")


def product(svc, label_w=150):
    return ("sketch=0;" + PTS + f"outlineConnect=0;fontColor={INK};fillColor={VERIFIED_PRODUCT[svc]};"
            "strokeColor=#ffffff;dashed=0;verticalLabelPosition=bottom;verticalAlign=top;"
            "labelPosition=center;align=center;html=1;whiteSpace=wrap;fontSize=12;"
            f"aspect=fixed;labelWidth={label_w};shape=mxgraph.aws4.resourceIcon;"
            f"resIcon=mxgraph.aws4.{svc};")


def resource(res, fill=GEN, label_w=150):
    return (f"sketch=0;outlineConnect=0;fontColor={INK};gradientColor=none;fillColor={fill};"
            "strokeColor=none;dashed=0;verticalLabelPosition=bottom;verticalAlign=top;"
            "labelPosition=center;align=center;html=1;whiteSpace=wrap;fontSize=12;"
            f"aspect=fixed;labelWidth={label_w};pointerEvents=1;shape=mxgraph.aws4.{res};")


def feature(stroke=CONNECT, fill="#F3F3FD"):
    return (f"rounded=1;arcSize=10;whiteSpace=wrap;html=1;fillColor={fill};strokeColor={stroke};"
            f"strokeWidth=1.5;fontColor={INK};fontSize=12;align=center;verticalAlign=middle;")


def ext_box():
    return (f"rounded=1;whiteSpace=wrap;html=1;dashed=1;dashPattern=8 4;fillColor=#F4F5F6;"
            f"strokeColor={EXT};fontColor={INK};fontSize=12;align=center;verticalAlign=middle;")


def text(size=12, bold=0, colour=MUTED, align="left"):
    return (f"text;html=1;whiteSpace=wrap;fontSize={size};fontStyle={bold};fontColor={colour};"
            f"align={align};verticalAlign=top;")


def badge():
    return (f"ellipse;whiteSpace=wrap;html=1;fillColor={INK};strokeColor=none;fontColor=#FFFFFF;"
            "fontSize=12;fontStyle=1;align=center;verticalAlign=middle;")


SM = "<font style='font-size:10px'>"


class Page:
    def __init__(self, name, pid, w, h):
        self.name, self.pid, self.w, self.h = name, pid, w, h
        self.G, self.N, self.E = {}, {}, []

    def g(self, gid, parent, x, y, w, h, label, style):
        self.G[gid] = (parent, x, y, w, h, label, style)

    def n(self, nid, parent, x, y, w, h, label, style):
        self.N[nid] = (parent, x, y, w, h, label, style)

    def e(self, src, dst, label="", dashed=False, extra="", pts=None, colour=MUTED):
        self.E.append((src, dst, label, dashed, extra, pts or [], colour))


R2L = "exitX=1;exitY=0.5;exitDx=0;exitDy=0;entryX=0;entryY=0.5;entryDx=0;entryDy=0;"
T2B = "exitX=0.5;exitY=1;exitDx=0;exitDy=0;entryX=0.5;entryY=0;entryDx=0;entryDy=0;"
B2T = "exitX=0.5;exitY=0;exitDx=0;exitDy=0;entryX=0.5;entryY=1;entryDx=0;entryDy=0;"

PAGES = []

# ==================================================================== page 1: overview
W1, H1 = 1960, 1150
p = Page("1. Overview", "fan360-overview", W1, H1)
PAGES.append(p)

p.n("title", "1", 40, 20, 1400, 34, "Unified Fan Experience with Amazon Connect Customer", text(24, 1, INK))
p.n("sub", "1", 40, 58, 1500, 24,
    "One identity, one profile, the same three journeys for cricket, rugby and soccer. Synthetic data; messages reach only the deployer.",
    text(13))

# sources (outside AWS in a real deployment; generated synthetic CSVs here)
p.g("src", "1", 40, 110, 200, 560, "Fan touchpoints", plain_group(EXT, EXT))
for i, (sid, lab) in enumerate([("t", "Ticketing"), ("m", "Membership"), ("r", "Retail and merch"),
                                ("a", "App events and devices"), ("pf", "Preference center")]):
    p.n(f"src_{sid}", "src", 60, 160 + i * 98, 160, 64, f"<b>{lab}</b>", ext_box())

p.g("cloud", "1", 280, 110, 1440, 915, "AWS Cloud", group_style("group_aws_cloud_alt",
    f"strokeColor={INK};fillColor=none;fontColor={INK};dashed=0;"))
p.g("region", "cloud", 300, 150, 1400, 855, "Region (default us-east-1)", group_style("group_region",
    "strokeColor=#00A4A6;fillColor=none;fontColor=#147EBA;dashed=1;"))

# ingest: each source lands raw in S3 its own way; Transform maps it onto the data contract
p.g("ing", "region", 320, 190, 180, 500, "Ingest, then transform", plain_group(MUTED, MUTED).replace("fontSize=14;", "fontSize=12;"))
p.n("upl", "ing", 381, 230, 60, 60, f"<b>File upload</b><br/>{SM}ticketing, retail</font>", resource("document", GEN, 140))
p.n("af_in", "ing", 381, 360, 60, 60, f"<b>Amazon AppFlow</b><br/>{SM}membership CRM</font>", product("appflow", 140))
p.n("fh", "ing", 381, 490, 60, 60, f"<b>Amazon Data Firehose</b><br/>{SM}club app events</font>", product("kinesis_data_firehose", 150))
p.n("optq", "region", 560, 615, 50, 50, f"<b>EventBridge + SQS</b><br/>{SM}preference changes</font>", product("sqs", 130))

p.n("s3", "region", 541, 330, 78, 78,
    f"<b>Amazon S3</b><br/>{SM}raw zone, then transform; SSE-KMS</font>", product("s3", 130))
p.g("pipe", "region", 520, 705, 310, 125, "Fan pipeline", plain_group(MUTED, MUTED))
p.n("evb", "pipe", 560, 737, 60, 60, f"<b>Amazon EventBridge</b><br/>{SM}export landed</font>", product("eventbridge", 120))
p.n("pipesfn", "pipe", 730, 737, 60, 60, f"<b>AWS Step Functions</b><br/>{SM}match, build, load</font>", product("step_functions", 130))
p.n("glue", "region", 541, 190, 78, 78,
    f"<b>AWS Glue</b><br/>{SM}table Entity Resolution reads</font>", product("glue", 140))
p.n("er", "region", 711, 330, 78, 78,
    f"<b>AWS Entity Resolution</b><br/>{SM}rule-based matching,<br/>one fan_id per person</font>",
    product("entity_resolution", 150))

p.g("acc", "region", 850, 190, 400, 470, "Amazon Connect Customer", plain_group(CONNECT, CONNECT, False))
p.n("acc_icon", "acc", 1180, 200, 48, 48, "", product("connect", 60))
p.n("cp", "acc", 870, 260, 360, 64,
    f"<b>Customer Profiles</b><br/>{SM}fan profile, preferences, tickets, devices, interactions</font>", feature())
p.n("ca", "acc", 870, 340, 175, 60, f"<b>Preference flags</b><br/>{SM}can_email_marketing, can_push_marketing</font>", feature())
p.n("seg", "acc", 1055, 340, 175, 60, f"<b>Segments</b><br/>{SM}always include a preference rule</font>",
    feature(PREF, "#EEF7F0"))
p.n("pi", "acc", 870, 416, 175, 60,
    f"<b>Predictive Insights</b><br/>{SM}next best item per fan</font>", feature())
p.n("et", "acc", 1055, 416, 175, 60, f"<b>Event triggers</b><br/>{SM}rain-out, home win, basket</font>", feature())
p.n("oc", "acc", 870, 500, 360, 64,
    f"<b>Outbound campaigns</b><br/>{SM}scheduled and event-triggered email journeys</font>", feature())

p.g("push", "region", 1310, 190, 385, 360, "Push lane", plain_group(MUTED, MUTED))
p.n("sfn", "push", 1335, 250, 78, 78, f"<b>AWS Step Functions</b><br/>{SM}reads the snapshot, decides in batches</font>",
    product("step_functions", 120))
p.n("fn", "push", 1465, 250, 78, 78, f"<b>AWS Lambda</b><br/>{SM}re-check preference</font>",
    product("lambda", 110))
p.n("eum", "push", 1595, 250, 78, 78, f"<b>AWS End User Messaging</b><br/>{SM}Push (APNs, FCM)</font>",
    product("end_user_messaging", 120))
p.n("ddb", "push", 1465, 385, 78, 78, f"<b>Amazon DynamoDB</b><br/>{SM}decision outbox</font>",
    product("dynamodb", 120))
p.n("push_note", "push", 1330, 500, 330, 40,
    f"{SM}Dry run by default: decisions are recorded and nothing is sent.</font>", text(11))

p.g("sec", "region", 320, 850, 1360, 140, "Security, used by every component", plain_group(MUTED, MUTED))
p.n("kms", "sec", 380, 895, 50, 50, f"<b>AWS KMS</b><br/>{SM}one customer managed key</font>",
    product("key_management_service", 130))
p.n("iam", "sec", 580, 895, 50, 50, f"<b>IAM</b><br/>{SM}least-privilege roles</font>",
    product("identity_and_access_management", 120))
p.n("appflow", "region", 711, 490, 78, 78, f"<b>Amazon AppFlow</b><br/>{SM}item catalog import</font>",
    product("appflow", 120))
p.n("ses", "region", 1335, 600, 78, 78, f"<b>Amazon SES</b><br/>{SM}email delivery</font>",
    product("simple_email_service", 120))

# marketing team, outside AWS: starts campaigns in Amazon Connect Customer
p.n("mkt", "1", 1020, 1050, 60, 60, "<b>Marketing team</b>", resource("users", GEN, 120))

# fan side
p.n("fan", "1", 1810, 300, 60, 60, f"<b>Fan</b><br/>{SM}deployer's inbox<br/>and test device</font>",
    resource("mobile_client", GEN, 120))


# edges
for sid, dst in (("t", "upl"), ("r", "upl"), ("m", "af_in"), ("a", "fh")):
    p.e(f"src_{sid}", dst, "", False, R2L, colour="#9AA5B1")
for dst in ("upl", "af_in", "fh"):
    p.e(dst, "s3", "", False, R2L, colour="#9AA5B1")
p.e("src_pf", "optq", "opt-out in seconds", True, R2L)
p.e("optq", "ca", "", True, "exitX=1;exitY=0.5;exitDx=0;exitDy=0;entryX=0;entryY=0.5;entryDx=0;entryDy=0;", [(842, 640), (842, 370)])
p.e("s3", "er", "", False, R2L)
p.e("s3", "evb", "", False, "exitX=0;exitY=0.75;exitDx=0;exitDy=0;entryX=0;entryY=0.5;entryDx=0;entryDy=0;", [(512, 388), (512, 767)])
p.e("evb", "pipesfn", "", False, R2L)
p.e("pipesfn", "er", "", True, "exitX=1;exitY=0.5;exitDx=0;exitDy=0;entryX=1;entryY=0.8;entryDx=0;entryDy=0;", [(822, 767), (822, 392)])
p.e("glue", "er", "", False, "exitX=1;exitY=0.5;exitDx=0;exitDy=0;entryX=0.5;entryY=0;entryDx=0;entryDy=0;", [(750, 229)])
p.e("er", "cp", "fan_id", False, R2L)
p.e("cp", "ca", "", False, T2B + "exitX=0.25;")
p.e("ca", "seg", "", False, R2L)
p.e("seg", "oc", "", False,
    "exitX=1;exitY=0.75;exitDx=0;exitDy=0;entryX=1;entryY=0.25;entryDx=0;entryDy=0;", [(1242, 385), (1242, 516)])
p.e("et", "oc", "", False, T2B + "entryX=0.6;")
p.e("pi", "oc", "", True, T2B + "entryX=0.25;")
p.e("seg", "sfn", "snapshot", False, R2L, [(1280, 370), (1280, 289)])
p.e("sfn", "fn", "", False, R2L)
p.e("fn", "eum", "", False, R2L)
p.e("fn", "ddb", "", False, "exitX=1;exitY=0.85;exitDx=0;exitDy=0;entryX=1;entryY=0.5;entryDx=0;entryDy=0;", [(1558, 316), (1558, 424)])
p.e("eum", "fan", "push", False, "exitX=1;exitY=0.5;exitDx=0;exitDy=0;entryX=0;entryY=0.25;entryDx=0;entryDy=0;",
    [(1760, 289), (1760, 315)])
p.e("mkt", "oc", "starts campaigns", False, B2T)
p.e("oc", "ses", "", False,
    "exitX=1;exitY=0.5;exitDx=0;exitDy=0;entryX=0;entryY=0.5;entryDx=0;entryDy=0;", [(1260, 532), (1260, 639)])
p.e("ses", "fan", "email", False,
    "exitX=1;exitY=0.5;exitDx=0;exitDy=0;entryX=0;entryY=0.75;entryDx=0;entryDy=0;", [(1780, 639), (1780, 345)])
p.e("s3", "appflow", "", False,
    "exitX=1;exitY=0.75;exitDx=0;exitDy=0;entryX=0;entryY=0.5;entryDx=0;entryDy=0;", [(660, 388), (660, 529)])
p.e("appflow", "pi", "", False,
    "exitX=1;exitY=0.5;exitDx=0;exitDy=0;entryX=0;entryY=0.5;entryDx=0;entryDy=0;", [(830, 529), (830, 446)])

# Step numbers, matching the 11 architecture steps in the README and the implementation guide.
for num, (x, y) in enumerate([
        (330, 300),    # 1  sources land raw: upload, AppFlow, Firehose
        (352, 909),    # 2  KMS and IAM
        (800, 712),    # 3  EventBridge starts the pipeline; Entity Resolution matches
        (859, 249),    # 4  load Customer Profiles; AppFlow imports the catalog
        (1219, 329),   # 5  segments with the preference rule; opt-outs
        (859, 405),    # 6  Predictive Insights
        (1088, 1060),  # 7  outbound campaigns
        (1309, 590),   # 8  Amazon SES
        (1309, 228),   # 9  push lane workflow
        (1439, 228),   # 10 Lambda decision and DynamoDB
        (1569, 228),   # 11 End User Messaging
], start=1):
    p.n(f"step{num}", "1" if num == 7 else "region", x, y, 22, 22, str(num), badge())

# ==================================================================== page 2: a journey
W2, H2 = 1760, 820
q = Page("2. How a journey runs", "fan360-journey", W2, H2)
PAGES.append(q)

q.n("title", "1", 40, 20, 1500, 34, "How a preference-aware journey runs", text(24, 1, INK))
q.n("sub", "1", 40, 58, 1600, 24,
    "The preference check runs twice: when the audience is built, and again just before each send.",
    text(13))

q.g("cloud", "1", 40, 100, 1480, 690, "AWS Cloud", group_style("group_aws_cloud_alt",
    f"strokeColor={INK};fillColor=none;fontColor={INK};dashed=0;"))

q.g("acc", "cloud", 70, 140, 520, 610, "Amazon Connect Customer", plain_group(CONNECT, CONNECT, False))
q.n("cp", "acc", 100, 200, 460, 70,
    f"<b>Customer Profiles</b><br/>{SM}FanPreference objects: channel, purpose, state, source, time</font>", feature())
q.n("ca", "acc", 100, 300, 460, 70,
    f"<b>Profile attributes</b><br/>{SM}can_email_marketing, can_push_marketing: latest state per channel and purpose</font>",
    feature())
q.n("seg", "acc", 100, 400, 460, 80,
    f"<b>Segment: sport audience AND can_email_marketing</b><br/>{SM}business segment has the real count; "
    "send segment adds is_demo_recipient</font>", feature(PREF, "#EEF7F0"))
q.n("oc", "acc", 100, 520, 220, 80,
    f"<b>Outbound campaigns</b><br/>{SM}email, dormant until confirmed</font>", feature())
q.n("pi", "acc", 340, 520, 220, 80,
    f"<b>Predictive Insights</b><br/>{SM}GetProfileRecommendations</font>", feature())
q.n("b1", "acc", 72, 410, 24, 24, "1", badge())
q.n("b2", "acc", 72, 530, 24, 24, "2", badge())

q.g("push", "cloud", 640, 140, 840, 610, "Push lane", plain_group(MUTED, MUTED))
q.n("s3", "push", 681, 320, 78, 78,
    f"<b>Amazon S3</b><br/>{SM}segment snapshot, KMS-encrypted</font>", product("s3", 140))
q.n("sfn", "push", 871, 320, 78, 78,
    f"<b>AWS Step Functions</b><br/>{SM}reads the snapshot from S3, batches of 25, cap 100 fans</font>",
    product("step_functions", 160))
q.n("fn", "push", 1061, 320, 78, 78,
    f"<b>AWS Lambda</b><br/>{SM}re-read can_push, read device, add recommendation</font>",
    product("lambda", 170))
q.n("eum", "push", 1291, 220, 78, 78,
    f"<b>AWS End User Messaging Push</b><br/>{SM}only when enabled, to one allowlisted token</font>",
    product("end_user_messaging", 150))
q.n("ddb", "push", 1291, 420, 78, 78,
    f"<b>Amazon DynamoDB</b><br/>{SM}outbox: dry run, sent, held, no device</font>", product("dynamodb", 150))
q.n("kms", "push", 871, 560, 78, 78, f"<b>AWS KMS</b><br/>{SM}encrypts every store</font>",
    product("key_management_service", 140))
q.n("b3", "push", 840, 300, 28, 28, "3", badge())
q.n("b4", "push", 1030, 300, 28, 28, "4", badge())

q.n("inbox", "1", 1600, 440, 60, 60, f"<b>Deployer's inbox</b>", resource("email_notification", GEN, 120))
q.n("device", "1", 1600, 230, 60, 60, f"<b>Deployer's test device</b>", resource("mobile_client", GEN, 120))

q.e("cp", "ca", "", False, T2B)
q.e("ca", "seg", "", False, T2B)
q.e("seg", "oc", "", False, T2B + "entryX=0.5;exitX=0.25;")
q.e("pi", "oc", "", True, "exitX=0;exitY=0.5;exitDx=0;exitDy=0;entryX=1;entryY=0.5;entryDx=0;entryDy=0;")
q.e("seg", "s3", "", False,
    "exitX=1;exitY=0.25;exitDx=0;exitDy=0;entryX=0;entryY=0.5;entryDx=0;entryDy=0;", [(620, 420), (620, 359)])
q.e("s3", "sfn", "", False, R2L)
q.e("sfn", "fn", "", False, R2L)
q.e("fn", "eum", "send", False, "exitX=1;exitY=0.25;exitDx=0;exitDy=0;entryX=0;entryY=0.5;entryDx=0;entryDy=0;",
    [(1200, 340), (1200, 259)])
q.e("fn", "ddb", "", False, "exitX=1;exitY=0.75;exitDx=0;exitDy=0;entryX=0;entryY=0.5;entryDx=0;entryDy=0;",
    [(1200, 379), (1200, 459)])
q.e("fn", "pi", "recommend", True,
    "exitX=0;exitY=0.75;exitDx=0;exitDy=0;entryX=0.5;entryY=1;entryDx=0;entryDy=0;", [(1000, 379), (1000, 700), (450, 700)])
q.e("eum", "device", "push", False, R2L + "labelPos=0.55;")
q.e("oc", "inbox", "email", False,
    "exitX=0.5;exitY=1;exitDx=0;exitDy=0;entryX=0;entryY=0.5;entryDx=0;entryDy=0;labelPos=-0.3;", [(210, 770), (1560, 770), (1560, 470)])

q.n("legend", "1", 1575, 560, 180, 160,
    f"<b>Steps</b><br/>{SM}1. Segment built with a preference rule<br/>2. Email journey from the send segment"
    "<br/>3. Push audience from an encrypted snapshot<br/>4. Preference re-checked per fan, then send, hold or record a dry run</font>",
    text(11, 0, INK))


# ------------------------------------------------------------------ verification
def verify():
    problems = []
    for page in PAGES:
        for coll in (page.G, page.N):
            for k, v in coll.items():
                st = v[6]
                if "resIcon=mxgraph.aws4." in st:
                    name = st.split("resIcon=mxgraph.aws4.", 1)[1].split(";", 1)[0]
                    if name not in VERIFIED_PRODUCT:
                        problems.append(f"[{page.pid}] {k}: unverified resIcon {name}")
                elif "grIcon=mxgraph.aws4." in st:
                    name = st.split("grIcon=mxgraph.aws4.", 1)[1].split(";", 1)[0]
                    if name not in VERIFIED_GROUPS:
                        problems.append(f"[{page.pid}] {k}: unverified grIcon {name}")
                elif "shape=mxgraph.aws4." in st:
                    name = st.split("shape=mxgraph.aws4.", 1)[1].split(";", 1)[0]
                    if name not in VERIFIED_RESOURCE:
                        problems.append(f"[{page.pid}] {k}: unverified shape {name}")
        ids = set(page.G) | set(page.N) | {"1"}
        box = {k: v[1:5] for k, v in list(page.G.items()) + list(page.N.items())}
        for coll in (page.G, page.N):
            for k, v in coll.items():
                par = v[0]
                if par not in ids:
                    problems.append(f"[{page.pid}] {k}: missing parent {par}")
                x, y, w, h = v[1:5]
                if x + w > page.w or y + h > page.h:
                    problems.append(f"[{page.pid}] {k} falls off the page")
                if par != "1":
                    px, py, pw, ph = box[par]
                    if x < px or y < py or x + w > px + pw or y + h > py + ph:
                        problems.append(f"[{page.pid}] {k} escapes parent {par}")
        sibs = {}
        for coll in (page.G, page.N):
            for k, v in coll.items():
                # Step badges sit on group borders by design, so they are only checked against icons.
                if not v[6].startswith("text;") and not (k.startswith("step") and v[6].startswith("ellipse;")):
                    sibs.setdefault(v[0], []).append((k, v[1:5]))
        icons = [(k, v[1:5]) for k, v in page.N.items() if "resourceIcon" in v[6] or "aws4." in v[6]]
        # Text areas: icon labels below the icon, feature-box and text-node labels, and group titles.
        def words(label):
            plain = html.unescape(re.sub(r"<br/?>", "\n", label))
            return [re.sub(r"<[^>]+>", "", line) for line in plain.split("\n") if re.sub(r"<[^>]+>", "", line).strip()]
        texts = []
        for k, v in page.N.items():
            if k.startswith("step") or not v[5]:
                continue
            x, y, w, h, label, style = v[1:7]
            lines = words(label)
            if "verticalLabelPosition=bottom" in style:
                lw = max((len(t) for t in lines), default=0) * 6.6
                texts.append((k, (x + w / 2 - lw / 2, y + h, lw, 16 * len(lines) + 4)))
            elif style.startswith("text;"):
                lw = max((len(t) for t in lines), default=0) * 7.5
                texts.append((k, (x, y, min(w, lw), h)))
            else:  # centred text inside a box
                lw = max((len(t) for t in lines), default=0) * 6.6
                th = 16 * len(lines)
                texts.append((k, (x + w / 2 - lw / 2, y + h / 2 - th / 2, lw, th)))
        for k, v in page.G.items():
            x, y, w, h, label = v[1:6]
            lines = words(label)
            if lines:
                size = int(re.search(r"fontSize=(\d+)", v[6]).group(1)) if "fontSize=" in v[6] else 14
                tw = len(lines[0]) * 8.5 * size / 14
                texts.append((k, (x + 12, y + 4, tw, 22)))
                if 12 + tw > w - 6:
                    problems.append(f"[{page.pid}] title of {k} runs into its border")
        for k, v in page.N.items():
            if k.startswith("step") and v[6].startswith("ellipse;"):
                x, y, w, h = v[1:5]
                for tk, (tx, ty, tw, th) in texts:
                    if x < tx + tw and tx < x + w and y < ty + th and ty < y + h:
                        problems.append(f"[{page.pid}] badge {k} covers text of {tk}")
        for k, v in page.N.items():
            if k.startswith("step") and v[6].startswith("ellipse;"):
                x, y, w, h = v[1:5]
                for ik, (ix, iy, iw, ih) in icons:
                    if x < ix + iw and ix < x + w and y < iy + ih and iy < y + h:
                        problems.append(f"[{page.pid}] badge {k} covers {ik}")
        for par, kids in sibs.items():
            for i in range(len(kids)):
                for j in range(i + 1, len(kids)):
                    (ka, (ax, ay, aw, ah)), (kb, (bx, by, bw, bh)) = kids[i], kids[j]
                    if ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah:
                        problems.append(f"[{page.pid}] overlap {ka} / {kb}")
        for src, dst, *_ in page.E:
            for end in (src, dst):
                if end not in ids:
                    problems.append(f"[{page.pid}] edge end {end} missing")
    return problems


def emit():
    out = [f'<mxfile host="sample-fan-360" type="device" pages="{len(PAGES)}">']
    for page in PAGES:
        out.append(f'  <diagram name="{html.escape(page.name)}" id="{page.pid}">')
        out.append(f'    <mxGraphModel dx="{page.w}" dy="{page.h}" grid="0" gridSize="10" guides="1" '
                   f'tooltips="1" connect="1" arrows="1" fold="1" page="1" pageScale="1" '
                   f'pageWidth="{page.w}" pageHeight="{page.h}" math="0" shadow="0">')
        out.append('      <root>\n        <mxCell id="0" />\n        <mxCell id="1" parent="0" />')
        box = {k: v[1:3] for k, v in list(page.G.items()) + list(page.N.items())}

        def depth(gid):
            d, par = 0, page.G[gid][0]
            while par != "1":
                d, par = d + 1, page.G[par][0]
            return d

        def cell(cid, par, x, y, w, h, label, style):
            if par != "1":
                x, y = x - box[par][0], y - box[par][1]
            out.append(f'        <mxCell id="{page.pid}-{cid}" value="{html.escape(label, quote=True)}" '
                       f'style="{style}" vertex="1" parent="{par if par == "1" else page.pid + "-" + par}">')
            out.append(f'          <mxGeometry x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" as="geometry" />')
            out.append('        </mxCell>')

        for gid in sorted(page.G, key=depth):
            cell(gid, *page.G[gid])
        for nid, v in page.N.items():
            cell(nid, *v)
        for i, (src, dst, label, dashed, extra, pts, colour) in enumerate(page.E):
            style = (f"edgeStyle=orthogonalEdgeStyle;rounded=1;orthogonalLoop=1;jettySize=auto;html=1;"
                     f"strokeColor={colour};strokeWidth=1.6;fontSize=11;fontColor={MUTED};"
                     f"labelBackgroundColor=#FFFFFF;endArrow=blockThin;endFill=1;"
                     f"{'dashed=1;dashPattern=6 4;' if dashed else ''}{extra}")
            # labelPos=<-1..1> in the style moves the label along the edge (drawio geometry x).
            pos = re.search(r"labelPos=(-?[\d.]+);", style)
            style = re.sub(r"labelPos=-?[\d.]+;", "", style)
            out.append(f'        <mxCell id="{page.pid}-e{i}" value="{html.escape(label, quote=True)}" '
                       f'style="{style}" edge="1" parent="1" source="{page.pid}-{src}" target="{page.pid}-{dst}">')
            xattr = f' x="{pos.group(1)}"' if pos else ""
            out.append(f'          <mxGeometry{xattr} relative="1" as="geometry">')
            if pts:
                out.append('            <Array as="points">')
                out += [f'              <mxPoint x="{x:g}" y="{y:g}" />' for x, y in pts]
                out.append('            </Array>')
            out.append('          </mxGeometry>\n        </mxCell>')
        out.append('      </root>\n    </mxGraphModel>\n  </diagram>')
    out.append('</mxfile>')
    return "\n".join(out)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out")
    ap.add_argument("--verify-only", action="store_true")
    a = ap.parse_args()
    problems = verify()
    xml = emit()
    ET.fromstring(xml)  # nosec B314  # nosemgrep: python.lang.security.use-defused-xml.use-defused-xml (well-formedness check of our own output)
    for prob in problems:
        print("PROBLEM", prob, file=sys.stderr)
    print(f"pages={len(PAGES)} problems={len(problems)}")
    if a.verify_only or problems:
        sys.exit(1 if problems else 0)
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out + ".drawio", "w", encoding="utf-8") as f:
        f.write(xml)
    print(a.out + ".drawio")
