# Architecture diagrams

- `fan360.drawio` page 1 is the detailed architecture, with each fan source system. It is rendered as
  `assets/images/architecture-overview.png`, the figure in the main README. Page 2 shows how a journey runs.
- `fan360-slide.drawio` is the same architecture laid out as a single 960 x 540 pt slide, with the
  title, description and the 11 numbered steps from the README. Its text is in `slide-text.json`.
  Open either file in [draw.io](https://www.drawio.com/) to view or edit it.

The working draw.io file is generated. Change `generate.py`, then run:

```bash
python3 docs/architecture/generate.py --verify-only   # icon names, nesting, overlaps
python3 docs/architecture/generate.py --out docs/architecture/fan360
```

Every AWS icon name is checked against a list verified from the draw.io AWS4 library, because
draw.io draws an unknown name as a blank tile. Connect Customer features without their own icons
(Customer Profiles, preference flags, segments, event triggers, Predictive Insights, outbound
campaigns) are drawn as labelled tiles inside an Amazon Connect Customer group.

The demo console (`console/`) draws the same services and lights each one as its AWS calls happen. Its
icons are official AWS Architecture Icons.
