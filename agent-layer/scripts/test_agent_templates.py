#!/usr/bin/env python3
"""Contract tests for the agent templates' instructions: what a role is told to do at its decision points."""
from __future__ import annotations

import re
import sys
from pathlib import Path

TEMPLATES = Path(__file__).resolve().parents[1] / "templates" / "agents"
FAILURES: list[str] = []


def check(cond: bool, msg: str) -> None:
	if not cond:
		FAILURES.append(msg)


def frontmatter(text: str) -> dict[str, str]:
	end = text.find("\n---\n", 4)
	meta = {}
	for line in text[4:end].splitlines():
		key, _, value = line.partition(":")
		meta[key.strip()] = value.strip().strip('"')
	return meta


def test_shipper_conflict_is_origin_analysis_not_ship_blocked() -> None:
	text = (TEMPLATES / "shipper" / "agent.md").read_text()
	check("shipBlocked: merge conflict" not in text, "shipper template still sets shipBlocked: merge conflict")
	check(not re.search(r"[Oo]n a conflict, undo it", text), "shipper template still undoes a conflict first")
	hard = next((line for line in text.splitlines() if line.startswith("- **Hard stop:**")), "")
	check(hard and "re-test failure only" in hard, f"hard stop is not the re-test failure alone: {hard!r}")
	check("merge conflict is never a hard stop" in hard, f"hard stop does not rule a conflict out: {hard!r}")
	soft = next((line for line in text.splitlines() if line.startswith("- **Soft stop")), "")
	check("conflict" not in soft, f"soft stop lists a conflict: {soft!r}")

	ship = text[text.index("3. **Ship it**"):text.index("4. **Re-test**")]
	order = ["Leave the conflicted merge in place", "Find the origin of each side", "Resolve only when the sides are compatible",
			 "Then re-test", "Otherwise hand it to the worker"]
	at = [ship.find(step) for step in order]
	check(all(i >= 0 for i in at) and at == sorted(at), f"conflict steps missing or out of order: {dict(zip(order, at))}")
	for needle in ("MERGE_HEAD", "git blame", "git merge-base", "git merge --abort", "git diff --check", "git commit --no-edit",
				   "## Hand-over to worker (YYYY-MM-DD)", "ana issue hand-over <id> --to worker",
				   "Do not set `shipBlocked` for a merge conflict"):
		check(needle in ship, f"shipper conflict path lost {needle!r}")
	check("shipBlocked: tests failed" in text, "a failed re-test no longer sets shipBlocked: tests failed")
	record = text[text.index("7. **Record it:**"):]
	check("resolved conflicts in" in record and "origins you used" in record, "ship record does not name the origins it used")


def test_templates_omit_allowed_tools() -> None:
	"""Claude-family dispatch ignores allowedTools; templates must not keep Bash path lists."""
	for name in ("worker", "reviewer", "shipper", "project-manager"):
		meta = frontmatter((TEMPLATES / name / "agent.md").read_text())
		check("allowedTools" not in meta, f"template {name} still lists allowedTools")
	readme = (TEMPLATES / "README.md").read_text()
	check("allowedTools" in readme and "ignore" in readme.lower(), "template README does not say allowedTools is ignored")


def test_worker_finishes_a_shipper_conflict_back_in_review() -> None:
	text = (TEMPLATES / "worker" / "agent.md").read_text()
	step = text[text.index("8. When done:"):]
	for needle in ("handed over for a merge conflict", "merge the default branch into the item branch",
				   "origins", "conflict hand-over, back to review"):
		check(needle in step, f"worker template step 8 lost {needle!r}")
	check("ana issue review <id>" in step, "worker conflict hand-over does not return via ana issue review")


def test_temporary_blocker_rule_shared() -> None:
	"""Shipper, worker and reviewer each carry one temporary-blocker rule: a refused claim is listed, and
	it defers 15/30/60 by attempt, then hands to Tiago at the cap."""
	for name in ("shipper", "worker", "reviewer"):
		text = (TEMPLATES / name / "agent.md").read_text()
		check("Temporary blockers" in text, f"template {name} has no Temporary blockers rule")
		check("refused claim" in text and "busy" in text, f"template {name} does not list a refused (busy) claim")
		check("ana issue defer <id> --minutes <n> --reason" in text, f"template {name} lacks the defer command")
		for minutes in ("15", "30", "60"):
			check(f"`{minutes}`" in text, f"template {name} lacks the {minutes}-minute backoff")
		check("ana issue hand-over <id> --to human --inbox" in text, f"template {name} lacks the cap hand-over to Tiago")
	# The shipper claims before it commits to the item.
	shipper = (TEMPLATES / "shipper" / "agent.md").read_text()
	check("Claim the main checkout now" in shipper and "before `ana issue working`" in shipper,
		  "the shipper does not claim before it commits")


def main() -> int:
	test_shipper_conflict_is_origin_analysis_not_ship_blocked()
	test_templates_omit_allowed_tools()
	test_worker_finishes_a_shipper_conflict_back_in_review()
	test_temporary_blocker_rule_shared()
	if FAILURES:
		for f in FAILURES:
			print(f"FAIL: {f}", file=sys.stderr)
		print(f"{len(FAILURES)} failure(s)", file=sys.stderr)
		return 1
	print("ok")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
