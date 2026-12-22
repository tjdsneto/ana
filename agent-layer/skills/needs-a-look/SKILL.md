---
name: needs-a-look
description: Use when the human asks what needs a look, to review the failed or lost autopilot runs, to summarize them, or to mark those runs as looked. Needs a look is the pile of failed or lost runs from the last day that have not been marked looked.
---

# needs-a-look

Review the autopilot runs that need a look, tell the human what happened, then mark the ones the summary covered.

An autopilot run does not review this pile or mark runs looked. This is for a session the human is reading.

## List

`ana runs --json`. The pile is `needsLook`. Leave `running` and `latest` out of the summary unless a running run is the same agent still failing.

`taken` is the issue the run actually worked. `items` is only what it was handed at the start. Name the issue from `taken`.

## Read

Group runs that are the same story before opening files: same project, same agent, and the same kind of trigger, such as retries of one failed run. Open one run from the group, plus every run that does not fit a group.

In the run folder (`runDir`), the reason is the first of these that exists:

- `report.md`
- `output.json`, the `result` string
- the last lines of `stderr.log`

A run with none of those still has a reason: it ended with nothing. Say so.

## Summary

Write this before marking anything.

One short paragraph per distinct cause. Name the project, the agent, how many runs, the issue when there is one, and the reason in plain language. Retries of one failure are one paragraph. Say what you could not explain.

## Mark looked

A mark means the human has been told. The run stays in the history as failed or lost, and it leaves needs a look. It does not fix the failure.

Mark only runs the summary covered, after the summary:

```
ana runs look <project>/<name> [<project>/<name> ...]
```

`ana runs look --all` only when every run in the pile was covered. Do not mark a run you could not explain. Do not write the mark by hand.
