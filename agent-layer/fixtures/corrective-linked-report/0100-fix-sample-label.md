---
id: "0100"
title: Fix sample button label to match intent
state: backlog
severity: low
---

# 0100 — Fix sample button label to match intent

**Summary:** Change the sample button label from “Save” to “Publish”, matching the original ask.

**Corrects:** issue 0099 (inbox ib-fixture-corr, tested commit deadbeefcafebabe000000000000000000000001)

**What missed the intent:** The completed-work report delivered a “Save” label. The ask was a “Publish” label on that same control. The original report and inbox post stay as the historical account of what shipped; this issue owns the fix.

**Done criteria:**
- Button label is “Publish”. Checked by: UI assertion or screenshot in the corrective item's own Work.
- Original 0099 `## Work` / inbox entry `ib-fixture-corr` / `reportCommit` are left unchanged. Checked by: diff against the fixture original (or reviewer reading both files).

**Found via:** completed-work report ib-fixture-corr on 0099.

## Log

- 2026-11-29 — fixture — example corrective issue citing the report; no work done.
