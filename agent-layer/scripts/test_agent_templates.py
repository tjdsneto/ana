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
	check(hard and "baseline failure" in hard,
		  f"hard stop must cover a baseline failure: {hard!r}")
	check("not a hard stop by itself" in hard and "3 fix attempts" in hard,
		  f"hard stop must not treat a plain re-test failure as a stop: {hard!r}")
	check("merge conflict is never a hard stop" in hard, f"hard stop does not rule a conflict out: {hard!r}")
	soft = next((line for line in text.splitlines() if line.startswith("- **Soft stop")), "")
	check("conflict" not in soft, f"soft stop lists a conflict: {soft!r}")

	ship = text[text.index("4. **Ship it**"):text.index("5. **Re-test**")]
	order = ["Leave the conflicted merge in place", "Find the origin of each side", "Resolve only when the sides are compatible",
			 "Then re-test", "Otherwise hand it to the worker"]
	at = [ship.find(step) for step in order]
	check(all(i >= 0 for i in at) and at == sorted(at), f"conflict steps missing or out of order: {dict(zip(order, at))}")
	for needle in ("MERGE_HEAD", "git blame", "git merge-base", "git merge --abort", "git diff --check", "git commit --no-edit",
				   "## Hand-over to worker (YYYY-MM-DD)", "ana issue hand-over <id> --to worker",
				   "Do not set `shipBlocked` for a merge conflict"):
		check(needle in ship, f"shipper conflict path lost {needle!r}")
	check("shipBlocked: tests failed (introduced by this branch)" in text,
		  "asking Tiago after a failed re-test no longer sets shipBlocked: tests failed (introduced by this branch)")
	retest_fix = text[text.index("5. **Re-test**"):text.index("6. **Reload")]
	for needle in ("diagnose", "## Ship fix (YYYY-MM-DD)", "item's branch", "never on the default branch",
				   "3 fix attempts", "the cause needs information only Tiago has",
				   "would conflict with the approved change or the item's intent"):
		check(needle in retest_fix, f"shipper re-test lost diagnose-and-fix detail {needle!r}")
	check("If it fails, undo the merge" not in retest_fix or "set `shipBlocked: tests failed" not in retest_fix.split("Once the re-test commands pass")[0],
		  "a plain re-test failure still asks Tiago at once")
	record = text[text.index("8. **Record it:**"):]
	check("resolved conflicts in" in record and "origins you used" in record, "ship record does not name the origins it used")


def test_shipper_baselines_before_merge_and_does_not_false_revert() -> None:
	"""Red default branch must not merge-then-revert a clean branch as a false regression."""
	text = (TEMPLATES / "shipper" / "agent.md").read_text()
	baseline = text[text.index("3. **Baseline the suite**"):text.index("4. **Ship it**")]
	for needle in (
		"before merging",
		"## Ship baseline (YYYY-MM-DD)",
		"do **not** merge",
		"not introduced by this branch",
		"shipBlocked: master already failing",
		"## Ship blocked (YYYY-MM-DD)",
	):
		check(needle in baseline, f"shipper baseline step lost {needle!r}")
	check("Only after a passing baseline" in text[text.index("4. **Ship it**"):text.index("5. **Re-test**")],
		  "ship step does not require a passing baseline")
	retest = text[text.index("5. **Re-test**"):text.index("6. **Reload")]
	check("introduced by this branch" in retest, "post-merge re-test does not label the failure as introduced")
	check("Never blame the merge for a failure that was already on the default branch" in retest,
		  "post-merge re-test lost the pre-existing-failure guard")
	# Manual repro the instructions encode: red master + clean branch ⇒ no merge, no false revert.
	check("leaves the item branch untouched" in baseline,
		  "baseline hard stop no longer leaves the item branch untouched")


def test_shipper_checks_eval_before_finishing_the_ship() -> None:
	text = (TEMPLATES / "shipper" / "agent.md").read_text()
	project = text[text.index("## This project"):text.index("## Steps")]
	retest = text[text.index("5. **Re-test**"):text.index("6. **Reload")]
	record = text[text.index("8. **Record it:**"):text.index("## Temporary blockers")]
	hard_stop = next(line for line in text.splitlines() if line.startswith("- **Hard stop:**"))

	check(any("`page` checks" in line and "main checkout" in line for line in project.splitlines()),
		  "This project does not say how page checks use the main checkout")
	for phrase in (
		"Once the re-test commands pass", "`command`", "`test`", "`page`", "in check-id order",
		"merged main checkout", "**Setup:**", "**Steps**", "**Expected**", "Skip `manual` checks",
		"With no `## Eval` or no check lines, continue as today",
		"cannot run counts as failing", "shipBlocked: eval check E-<n> failed on the merged tree",
		"restore anything the page check setup changed", "## Ship blocked (YYYY-MM-DD)",
		"Handle it as a re-test failure",
	):
		check(phrase in retest, f"shipper re-test lost eval detail {phrase!r}")
	check("failing eval check" in hard_stop, "a failing eval check is not named in the hard-stop rule")
	check("not a hard stop by itself" in hard_stop, "a failing eval check is still a hard stop by itself")
	check("list each eval check you ran with its result and each `manual` check you skipped" in record,
		  "the Shipped record omits eval results or skipped manual checks")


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


def test_item_triggered_templates_confirm_human_reason() -> None:
	"""Each item-triggered template names humanReason and the clear command."""
	for name in ("worker", "reviewer", "shipper", "project-manager", "issue-writer", "designer"):
		text = (TEMPLATES / name / "agent.md").read_text()
		check("humanReason" in text, f"template {name} does not name humanReason")
		check("human-reason <id> --clear" in text, f"template {name} does not name human-reason <id> --clear")
		check("this requires you because" in text, f"template {name} does not ask him to confirm")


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
		check("--blocked-by" in text, f"template {name} does not pass --blocked-by when handing to Tiago")
		check("agt inbox get" in text, f"template {name} does not read the inbox answer before stopping")
		check("`temporary-blocker` entries" in text and "ana error list" in text,
			  f"template {name} does not read which errors are temporary blockers from the error registry")
		check("Unexpected errors" in text, f"template {name} does not point other errors at the preamble's Unexpected errors")
	# The shipper claims before it commits to the item.
	shipper = (TEMPLATES / "shipper" / "agent.md").read_text()
	check("names a claim that guards the main checkout, take it now, before `ana issue working`" in shipper,
		  "the shipper does not claim before it commits")
	check("if it names none, skip this" in shipper, "the shipper does not skip the claim when the project names none")


def test_worker_and_reviewer_work_as_the_developer() -> None:
	"""The worker builds and the reviewer reviews as Tiago's developer, themselves, on any engine; the template's own
	rules win over the developer's, and a missing file does not stop the run (ana 0244)."""
	sections = {}
	for name, step in (
		("worker", 'When the item changes code, read what "Working as the developer" names before you write any, and build it as the developer.'),
		("reviewer", 'When the diff changes code, read what "Working as the developer" names before you run anything, and do this step and the next as the developer\'s review.'),
	):
		text = (TEMPLATES / name / "agent.md").read_text()
		steps = text.partition("\n## Steps\n")[2].partition("\n## ")[0]
		check(step in steps, f"template {name} has no step that works as the developer")
		sections[name] = text.partition("\n## Working as the developer\n")[2].partition("\n## ")[0].strip()
	check(sections["worker"] == sections["reviewer"], "worker and reviewer carry different developer sections")
	body = sections["worker"]
	# Whole sentences: a phrase alone would still be there with the rule turned around.
	for rule in (
		"the worker does the developer's **build** job and the reviewer its **review** job.",
		"Do that job yourself, on any engine: do not start another agent for it.",
		"- **Read first, and in full:** `~/projects/tjdsneto-setup/ai/claude/plugins/tn/agents/developer.md`, then each guide topic it sends you to. A search for a word in them is not reading them.",
		"- **This file, the preamble and the project's boundaries win** wherever the developer's file or its guide differ from them:",
		"- **You still never merge.** Where the guide says to test with today's base merged in, do that in a throwaway worktree, never on the item's branch, and remove it afterwards.",
		"- **When that file or the guide is missing,** go on without it and say so in your report.",
	):
		check(rule in body, f"the developer section lacks {rule!r}")


def test_project_manager_error_backstop() -> None:
	"""The project manager proposes a registry entry for an error case Tiago resolved that no entry cites, and
	records his approval only from his inbox answer."""
	text = (TEMPLATES / "project-manager" / "agent.md").read_text()
	check("## Errors that reached Tiago" in text, "project-manager template has no error-registry backstop section")
	for needle in ("limit of", "stopped on", "ana error list --all --json", "ana error add --class stop",
				   "ana error add --class resolve", "ana error approve <slug> --inbox <entry id>", "`approve`"):
		check(needle in text, f"project-manager backstop lacks {needle!r}")


def test_templates_dependency_rule() -> None:
	"""Templates retire waitsForDependencies and reflect the daemon-wide dependency hold."""
	for name in ("worker", "reviewer", "shipper", "project-manager"):
		meta = frontmatter((TEMPLATES / name / "agent.md").read_text())
		check("waitsForDependencies" not in meta, f"template {name} still lists waitsForDependencies")
	worker = (TEMPLATES / "worker" / "agent.md").read_text()
	step3 = worker[worker.index("3. "):worker.index("4. Create the worktree")]
	claim = step3.index('`ana issue take <id>`')
	preflight = step3[:claim]
	check("Re-read" in preflight and "reviewVerdict: pass" in preflight and "leave the item `ready`" in preflight,
		  "worker template does not check dependency eligibility before claiming")
	step4 = worker[worker.index("4. Create the worktree"):worker.index("5. Do the work")]
	check("state: done" in step4 and "closedAs: completed" in step4 and "absent or empty" in step4
		  and "default branch" in step4 and "baseBranch" in step4 and "no `shippedAs`" not in step4,
		  "worker template does not choose the base from the dependency's completed state")
	pm = (TEMPLATES / "project-manager" / "agent.md").read_text()
	deps = pm[pm.index("6. **Dependencies:**"):pm.index("7. **Shape:**")]
	check("passed review (`reviewVerdict: pass`) or closed as completed" in deps and "holds the shipper until it ships" in deps,
		  "project-manager template dependencies point does not say the new rule")
	shipper = (TEMPLATES / "shipper" / "agent.md").read_text()
	check("waitsForDependencies" not in shipper, "shipper template still names waitsForDependencies")
	for name in ("worker", "reviewer"):
		text = (TEMPLATES / name / "agent.md").read_text()
		block = text[text.index("## Temporary blockers"):]
		check("or an unshipped `dependsOn`" not in block, f"template {name} still treats dependsOn as a temporary blocker")


def test_project_manager_status_section() -> None:
	pm = (TEMPLATES / "project-manager" / "agent.md").read_text()
	check("## Status" in pm, "project-manager template has no Status section")
	status = pm[pm.index("## Status"):]
	status = status[:status.index("\n## ", 1)] if "\n## " in status[1:] else status
	check("ana issue status --json" in status, "Status section does not run the status command")
	check("Do not recount" in status, "Status section lets the agent recount from files")
	check("Waiting on Tiago" in status and "shipped" in status.lower(), "Status section does not set the answer's order")
	check("Change nothing" in status, "Status section does not keep the request read-only")
	head = pm[:pm.index("## This project")]
	check("asks for the status" in head, "project-manager template does not list status as a reason to run")
	check("ana issue status" in head, "project-manager reason list does not name the Status section's command")


def test_changelog_flow_across_templates() -> None:
	"""Worker drafts ## Changelog, reviewer checks it, shipper publishes it to .ana/changelog.md."""
	worker = (TEMPLATES / "worker" / "agent.md").read_text()
	worker_done = worker[worker.index("8. When done:"):]
	for needle in ("diff against its base branch", "make every claim something the diff actually does",
				   "ana issue changelog-check <id>"):
		check(needle in worker_done, f"E-9: worker template step 8 lost {needle!r}")
	check(0 <= worker_done.find("ana issue changelog-check <id>") < worker_done.find("ana issue review <id>"),
		  "E-9: the changelog check must come before review")
	for needle in ("## Changelog", "plain sentences", "no commit ids, paths, or test commands"):
		check(needle in worker_done, f"worker template step 8 lost changelog detail {needle!r}")

	reviewer = (TEMPLATES / "reviewer" / "agent.md").read_text()
	reviewer_step = reviewer[reviewer.index("3. **Does it do what was asked?**"):reviewer.index("4. **Does it hold up?**")]
	for needle in ("## Changelog", "plain sentences", "no commit ids, paths, or test commands", "missing or wrong entry fails"):
		check(needle in reviewer_step, f"reviewer template step 3 lost changelog detail {needle!r}")

	shipper = (TEMPLATES / "shipper" / "agent.md").read_text()
	shipper_step = shipper[shipper.index("8. **Record it:**"):]
	for needle in ("## Changelog", ".ana/changelog.md", "leave the item's section as it is", "## YYYY-Www", "- **YYYY-MM-DD** — <entry> (<id>)"):
		check(needle in shipper_step, f"shipper template step 8 lost changelog detail {needle!r}")


def test_issue_writer_template() -> None:
	path = TEMPLATES / "issue-writer" / "agent.md"
	check(path.exists(), "issue-writer template is missing")
	if not path.exists():
		return
	text = path.read_text()
	meta = frontmatter(text)
	check(meta.get("name") == "issue-writer", f"issue-writer name is {meta.get('name')!r}")
	check(meta.get("description"), "issue-writer has no description")
	check(meta.get("enabled") == "false", f"issue-writer enabled is {meta.get('enabled')!r}, want false")
	check(meta.get("triggerAssigned") == "true", "issue-writer is not triggerAssigned: true")
	check("allowedTools" not in meta, "issue-writer lists allowedTools")
	worker = frontmatter((TEMPLATES / "worker" / "agent.md").read_text())
	for key in ("engine", "model"):
		check(meta.get(key) == worker.get(key), f"issue-writer {key} differs from the worker's")
	for needle in ("## This project", "## Steps", "In a session", "Unattended", "Decided by the writer \u2014 please confirm",
				   "ana issue backlog <id>", "ana issue eval-freeze <id> --as issue-writer", "one question",
				   "ana issue new", "never write code", ".ana/issues/", "ana issue eval-check <id>"):
		check(needle in text, f"issue-writer template lost {needle!r}")
	# The writer re-freezes after every eval edit that eval-check reports changed, started or not.
	check("has not started" not in text, "issue-writer still skips the re-freeze on an item that has not started")
	# A bug's E-1 is a reproduction the writer saw fail on the base branch (ana 0136).
	for needle in ("type: bug", "E-1 is the reproduction", "base branch", "Fails on <branch> at <short sha>: <what you saw>",
				   "a `command` or `test` check whose Steps show the bug", "git rev-parse --short HEAD", "Change no tracked file",
				   "scratch folder"):
		check(needle in text, f"issue-writer template lost bug-reproduction detail {needle!r}")
	shape = next((line for line in text.splitlines() if line.startswith("- **A bug** (`type: bug`)")), "")
	check("or a `page` check, only for a bug that only a page shows" in shape,
		  f"issue-writer template does not limit a page reproduction to a bug only a page shows: {shape!r}")
	unreproduced = next((line for line in text.splitlines() if "**A bug you could not reproduce**" in line), "")
	for needle in ("passed on the base branch or you could not run it", "**Open questions**", "what you ran and what you saw",
				   "do not mark the item ready", "Unattended, the item goes to `backlog`"):
		check(needle in unreproduced, f"issue-writer step for a bug it cannot reproduce lost {needle!r}: {unreproduced!r}")
	# Every place that limits where the writer writes allows the scratch folder and still bans tracked files, so no
	# bare "never edit a file outside .ana/issues/" makes a bug that needs scratch output look unreproducible.
	check("never edit a file outside `.ana/issues/`" not in text, "issue-writer template still bans every write outside .ana/issues/")
	opening = next((line for line in text.splitlines() if line.startswith("You are the issue writer for")), "")
	hard_rule = next((line for line in text.splitlines() if line.startswith("- You never write code")), "")
	repro_step = next((line for line in text.splitlines() if line.startswith("   - **A bug** (`type: bug`): reproduce it")), "")
	for name, place in (("opening", opening), ("hard rule", hard_rule), ("step 3", repro_step)):
		check(".ana/issues/" in place and "`.ana/tmp/issue-writer/`" in place and "tracked file" in place,
			  f"issue-writer {name} does not allow the scratch folder while banning tracked-file changes: {place!r}")
	# The skill states it as a readiness rule for every new-shape bug item, with the human's go-ahead as the way past it.
	skill = (TEMPLATES.parents[1] / "skills" / "ana-project" / "SKILL.md").read_text()
	new_shape = next((para for para in skill.split("\n\n") if para.startswith("**New-shape items.**")), "")
	check("A `type: bug` item is not `ready` until its E-1 is a `command` or `test` check, or a `page` check for a bug only a page shows, recorded as failing on the base branch" in new_shape
		  and "or the human has said it may go ahead without one" in new_shape,
		  "ana-project skill's New-shape items paragraph lost the bug reproduction rule")
	# Checks the reviewer can run; only real judgment is left for Tiago, marked with its reason (ana 0151).
	for needle in ("manual, for Tiago", "Why Tiago", "unattended", "taste", "product call", "split"):
		check(needle in text, f"issue-writer template lost reviewer-runnable check detail {needle!r}")
	split = next((line for line in text.splitlines() if line.startswith("- **Split a check")), "")
	for needle in ("a count", "a tag", "a file that exists", "`path:line`", "a second run that files nothing new", "nothing is split"):
		check(needle in split, f"issue-writer split rule lost {needle!r}: {split!r}")
	agent_rule = next((line for line in text.splitlines() if line.startswith("- **A check that exercises a new agent")), "")
	for needle in ("`ana agent add`", "`ana agent rename`", "`ana agent set`", "on the project's own folder", "never installs",
				   "stand-in run", "~/projects/ana/agent-layer/templates/agents/README.md", "Exercising an agent without installing it"):
		check(needle in agent_rule, f"issue-writer rule for checks on an agent lost {needle!r}: {agent_rule!r}")
	check("A check that needs a person's taste is `manual`" not in text,
		  "issue-writer template still makes every taste check a plain `manual` check")


def test_designer_template() -> None:
	"""The designer works as Tiago's designer, on items assigned to it only: a build follows the worker's steps and
	checks a component in Storybook first; a review or a proposal changes nothing and asks Tiago (ana 0249)."""
	path = TEMPLATES / "designer" / "agent.md"
	check(path.exists(), "designer template is missing")
	if not path.exists():
		return
	text = path.read_text()
	meta = frontmatter(text)
	check(meta.get("name") == "designer", f"designer name is {meta.get('name')!r}")
	check(meta.get("description"), "designer has no description")
	check(meta.get("enabled") == "false", f"designer enabled is {meta.get('enabled')!r}, want false")
	check(meta.get("triggerAssigned") == "true", "designer is not triggerAssigned: true")
	check("takesUnassigned" not in meta, "designer takes unassigned items")
	check("allowedTools" not in meta, "designer lists allowedTools")
	parts = {title: text.partition(f"\n## {title}\n")[2].partition("\n## ")[0]
			 for title in ("This project", "Working as the designer", "Steps", "Build", "Review and propose")}
	opening = text[:text.index("\n## ")]
	# Whole sentences: a phrase alone would still be there with the rule turned around.
	for where, body, rules in (
		("opening", opening, (
			"You never merge, never push the default branch, and never take an item that is not assigned to you.",
		)),
		("Working as the designer", parts["Working as the designer"], (
			"Do the designer's job yourself: do not start another agent for it.",
			"- **Read first, and in full:** `~/projects/tjdsneto-setup/ai/claude/plugins/tn/agents/designer.md`, then what it lists under \"Read first\": this project's documents, the guide in `~/projects/tn-ui/docs/guide`, and each guide topic the job touches. A search for a word in them is not reading them.",
			"- **When that file or the guide is missing,** do not design from memory. Take the item, then hand it back:",
			"- **This file, the preamble and the project's boundaries win** wherever the designer's file differs from them:",
		)),
		("Steps", parts["Steps"], (
			"The item names it (`**Job:**`): **review**, **propose** or **build**.",
			"run `ana issue eval-freeze <id>` before any other work. Do it only then: once the hash is there, never run it again and never edit the `## Eval`.",
		)),
		("Build", parts["Build"], (
			"Follow the worker's file from its step 4 to its step 8:",
			"**Check a component on its own before you check it in the app.**",
			"2. Open each story in the project's Storybook and look at it, in light and in dark (when the project has both) and at a phone width. Use it with the keyboard alone, and read what the accessibility panel reports.",
			"In the report, under Evidence, name each story and show it, apart from the app's screens.",
			"When the project has no Storybook, check every state in the app and say under Limitations that the component was not seen on its own.",
		)),
		("Review and propose", parts["Review and propose"], (
			"Change no file of the project: no branch, no worktree, no install.",
			"`agt inbox ask --script autopilot --agent designer --item <id> …`",
			"`ana issue hand-over <id> --to human --inbox <entry> --blocked-by \"waits on Tiago's answer\"`",
		)),
	):
		for rule in rules:
			check(rule in body, f"designer {where} lacks {rule!r}")
	# The designer points at the worker's file for a build, so what it points at has to be there.
	worker = (TEMPLATES / "worker" / "agent.md").read_text()
	for title in ("Visual review", "Completed-work report", "Temporary blockers"):
		check(f'"{title}"' in parts["Build"] and f"\n## {title}\n" in worker, f"the designer's build does not reach the worker's {title!r}")
	steps = worker.partition("\n## Steps\n")[2].partition("\n## ")[0]
	for number, start in (("3", "Re-read the item's dependencies"), ("4", "Create the worktree"), ("8", "When done:")):
		check(f"\n{number}. {start}" in steps, f"the worker's step {number} is not {start!r} any more: the designer names it by number")
	check("`designer` (" in (TEMPLATES / "README.md").read_text(), "the templates README does not list designer")


def test_reviewer_runs_manual_checks() -> None:
	"""The reviewer runs every manual check not marked for Tiago; only those and unrunnable ones hold back --approve (ana 0151)."""
	reviewer = (TEMPLATES / "reviewer" / "agent.md").read_text()
	step = reviewer[reviewer.index("9. Record the verdict"):reviewer.index("## Temporary blockers")]
	for needle in ("manual, for Tiago", "You run every `manual` check yourself unless it is marked", "do not use `--approve`",
				   "a check you could not run is not passed", "Why Tiago", "## Review", "stand-in run"):
		check(needle in step, f"reviewer step 9 lost manual-check detail {needle!r}")
	check("A check of type `manual` that you could not run is not passed. While one remains" not in step,
		  "reviewer step 9 still holds back --approve on every manual check it did not run, marked or not")
	readme = (TEMPLATES / "README.md").read_text()
	check("## Exercising an agent without installing it" in readme, "templates README has no section on exercising an agent")
	section = readme.split("## Exercising an agent without installing it", 1)[-1].split("\n## ", 1)[0]
	for needle in ("`.ana/agents/`", "`.ana/issues/`", "the inbox", "`autopilot/state/`", "scratch git repo", "post nothing to the inbox",
				   "`ana agent try`", "reviewer re-runs a trial itself", "reviewer grades"):
		check(needle in section, f"templates README stand-in run section lost {needle!r}")
	check("A later `ana agent try` command" not in section, "templates README still says `ana agent try` does not exist yet")
	check("Where your tools allow `ana agent try`, re-run a new agent's trial with it" in step,
		  "reviewer step 9 does not say to re-run a trial with `ana agent try` where its tools allow (ana 0152)")


def test_coordinator_template() -> None:
	"""The coordinator is a role a session takes: off like every template, never dispatched by the daemon."""
	path = TEMPLATES / "coordinator" / "agent.md"
	check(path.exists(), "coordinator template is missing")
	if not path.exists():
		return
	text = path.read_text()
	meta = frontmatter(text)
	check(meta.get("name") == "coordinator", f"coordinator name is {meta.get('name')!r}")
	check(meta.get("description"), "coordinator has no description")
	check(meta.get("enabled") == "false", f"coordinator enabled is {meta.get('enabled')!r}, want false")
	for key in ("triggerSchedule", "triggerAssigned", "engine", "allowedTools"):
		check(key not in meta, f"coordinator lists {key}")
	for needle in ("never edits project code", "handful of tool calls", "ana run <project> worker --issue <id>",
				   "ana issue coordinate <id>", "ana issue mine", "--via chat", "At the start of each reply",
				   "only reads", "issue-writer"):
		check(needle in text, f"coordinator template lost {needle!r}")
	# The generated preamble is written for a dispatched agent; the role overrides it.
	for needle in ("If another session started you as a subagent, you are not the coordinator: start no runs, stamp nothing, say that the role is taken with `/coordinator`, and stop.",
				   "When Tiago's session took the role (`/coordinator`), you are the coordinator.",
				   "that does not apply: you are that session, so ask Tiago in chat."):
		check(needle in text, f"coordinator template lost role sentence {needle!r}")
	check("ana agent add issue-writer" in text, "coordinator template does not say what to do with no issue writer")
	# 0174: the watch is on the coordinator's own items, with their progress, not on every run in every project.
	watch = next((para for para in text.split("\n\n") if "ana issue mine --poll --json" in para), "")
	check(watch, "coordinator template has no background watch on ana issue mine --poll")
	check("ana runs --poll" not in text, "coordinator template still watches ana runs --poll")
	for needle in ("`beat`", "stuck", "every 15 minutes"):
		check(needle in watch, f"the background watch does not mention {needle!r}: {watch!r}")
	board = next((para for para in text.split("\n\n") if para.startswith("At the start of each reply")), "")
	for needle in ("progress board", "even when nothing changed", "waits on you", "stuck item first"):
		check(needle in board, f"the reply board does not say {needle!r}: {board!r}")
	check("wait in the background" in watch, f"the background watch is not marked as for harnesses that can wait: {watch!r}")
	# A run that asks with --wait leaves the run list unchanged, so only an inbox watch sees its question.
	check("agt inbox poll --kind ask --state open --project <path> --follow" in watch,
		  f"the background watch does not watch the inbox for questions: {watch!r}")
	# A review too long for chat goes to the coordinator's scratch folder; item files still only through ana issue.
	check("The only files you write are item files" not in text, "coordinator template still says item files are its only writes")
	rules = text.split("## Hard rules", 1)[-1]
	first_rule = next((line for line in rules.splitlines() if line.startswith("- ")), "")
	for needle in (".ana/tmp/coordinator/", "too long for chat", "only through `ana issue` commands"):
		check(needle in first_rule, f"coordinator's first hard rule lacks {needle!r}: {first_rule!r}")
	talking = text.split("## Talking and deciding", 1)[-1].split("\n## ", 1)[0]
	for needle in (".ana/tmp/coordinator/", "link", "gist"):
		check(needle in talking, f"coordinator's Talking and deciding section lacks {needle!r}")
	turning = text.split("## Turning decisions into items", 1)[-1].split("\n## ", 1)[0]
	check("you write item files only through `ana issue` commands" in turning and ".ana/tmp/" not in turning,
		  "coordinator's Turning decisions into items section changed its write rule")


def test_new_shape_in_role_templates() -> None:
	"""Worker runs the eval, reviewer grades against it, the manager hands thin items to the writer."""
	worker = (TEMPLATES / "worker" / "agent.md").read_text()
	for needle in ("## Eval", "by check id", "never edit the ## Eval section", "E-3-", "**Done criteria**"):
		check(needle in worker, f"worker template lost new-shape detail {needle!r}")
	# The empty skeleton next to a done-criteria list (a split part) is an old item to the worker.
	check("An `## Eval` with no check line (`- E-n …`) counts as absent: work from the done criteria." in worker,
		  "worker template does not treat an eval with no checks as absent")
	reviewer = (TEMPLATES / "reviewer" / "agent.md").read_text()
	for needle in ("ana issue eval-check <id>", "Out of scope", "manual", "base branch", "unfrozen", "eval re-frozen", "--approve"):
		check(needle in reviewer, f"reviewer template lost new-shape detail {needle!r}")
	# A re-freeze updates the fingerprint, so a `changed` eval is never excused by a log line.
	check("fails the review, with no exception" in reviewer and "unless the item's `## Log` has" not in reviewer,
		  "reviewer template still excuses a changed eval")
	writer = (TEMPLATES / "issue-writer" / "agent.md").read_text()
	skill = (TEMPLATES.parents[1] / "skills" / "ana-project" / "SKILL.md").read_text()
	for name, text in (("reviewer", reviewer), ("issue-writer", writer), ("ana-project skill", skill)):
		check("anyone but the worker" in text.lower(), f"{name} does not say anyone but the worker may re-freeze")
	# Spec 6.3: on the base branch a `test` check should fail or not exist; run it away from the main checkout.
	check("should fail or not exist" in reviewer and "throwaway worktree" in reviewer and "must fail there" not in reviewer,
		  "reviewer template's base-branch run does not match spec 6.3")
	check("no `- none` bullet" in writer, "issue-writer template lets an empty writer-decision list hold a bullet")
	# Every project reads the skill, so an ana-repo doc is named by its ana path.
	check("~/projects/ana/docs/superpowers/specs/2026-12-13-session-coordinator-and-issue-writer-design.md" in skill,
		  "ana-project skill names the design doc relative to the ana repo")
	check("## Hand-over to issue-writer" in writer, "issue-writer template does not read its hand-over")
	check("requirements and checks" in worker, "worker step 2 does not cover an eval item")
	manager = (TEMPLATES / "project-manager" / "agent.md").read_text()
	for needle in ("--assignee issue-writer", "Decided by the writer", ".ana/agents/issue-writer/agent.md", "ana-project", "ana issue hand-over <id> --to issue-writer", "write no hand-back"):
		check(needle in manager, f"project-manager template lost new-shape detail {needle!r}")
	split = manager[manager.index("**Too big for one run:**"):manager.index("**Needs a decision only Tiago can make**")]
	check("fill its requirements and eval instead of done criteria" in split and "hand the part to the writer" in split,
		  "project-manager split step still writes done criteria into a part with the eval skeleton")


def test_planner_template() -> None:
	"""The planner is a role a session takes, like the coordinator: it writes the compass and the roadmap with
	Tiago and never touches issues (ana 0123)."""
	path = TEMPLATES / "planner" / "agent.md"
	check(path.exists(), "planner template is missing")
	if not path.exists():
		return
	text = path.read_text()
	meta = frontmatter(text)
	check(meta.get("name") == "planner", f"planner name is {meta.get('name')!r}")
	check(meta.get("description"), "planner has no description")
	check(meta.get("enabled") == "false", f"planner enabled is {meta.get('enabled')!r}, want false")
	for key in ("triggerSchedule", "triggerAssigned", "engine", "allowedTools"):
		check(key not in meta, f"planner lists {key}")
	for needle in ("The daemon never starts you: you exist only while a session plays you.",
				   "If another session started you as a subagent, you are not the planner: write nothing, say that the role is taken with `/planner`, and stop.",
				   "When Tiago's session took the role (`/planner`), you are the planner.",
				   "that does not apply: you are that session, so ask Tiago in chat."):
		check(needle in text, f"planner template lost role sentence {needle!r}")
	# R-2: it edits only the compass and the roadmap, and .ana/issues/ appears only where it is forbidden.
	check("You edit only `.ana/compass.md` and the milestone files under `.ana/roadmap/`." in text,
		  "planner template does not limit its edits to the compass and the roadmap")
	issue_lines = [line for line in text.splitlines() if ".ana/issues" in line]
	check(issue_lines and all("never" in line for line in issue_lines),
		  f"planner template names .ana/issues outside the prohibition: {issue_lines}")
	check("ana issue new" not in text and "ana issue ready" not in text, "planner template tells it to run an issue command")
	# R-3: the compass, both kinds of milestone, locking, changes after a lock, its inputs, and the check.
	for needle in ("`## Mission`", "`## Vision`", "`## Values`", "`## Beliefs`", "`## Now`", "about forty lines at most",
				   "active top-level milestones", "kind: date", "goal milestone", "reviewBy", "Lock only what he agrees to",
				   "`lockedAt` to today's date and `lockedBy` to this session", "Changes since the lock",
				   "`.ana/roadmap/deviations.md`", "The `Milestones` part of the project-manager's latest weekly plan",
				   ".ana/agents/project-manager/plans/", "Run `ana roadmap check`"):
		check(needle in text, f"planner template lost {needle!r}")
	readme = (TEMPLATES / "README.md").read_text()
	check("`planner`" in readme, "templates README does not list the planner")
	skill = (TEMPLATES.parents[1] / "skills" / "ana-project" / "SKILL.md").read_text()
	check("`planner`" in skill, "ana-project skill does not list the planner")


def test_planner_added_and_reachable() -> None:
	"""`ana agent templates` lists the planner, `ana agent add planner` copies it off, and the sync gives it a
	`/planner` slash entry like any other agent."""
	import subprocess
	import tempfile
	sys.path.insert(0, str(TEMPLATES.parents[2] / "autopilot"))
	import subagents
	ana = [sys.executable, str(TEMPLATES.parents[1] / "bin" / "ana")]
	out = subprocess.run([*ana, "agent", "templates"], capture_output=True, text=True)
	check(any(line.startswith("planner:") for line in out.stdout.splitlines()), f"ana agent templates does not list the planner: {out.stdout}")
	with tempfile.TemporaryDirectory() as tmp:
		root = Path(tmp)
		(root / ".ana").mkdir()
		out = subprocess.run([*ana, "agent", "add", "planner", "--dir", str(root)], capture_output=True, text=True)
		copy = root / ".ana" / "agents" / "planner" / "agent.md"
		check(out.returncode == 0 and copy.is_file(), f"ana agent add planner failed: {out.stdout}{out.stderr}")
		if not copy.is_file():
			return
		meta = frontmatter(copy.read_text())
		check(meta.get("enabled") == "false" and "triggerSchedule" not in meta, f"the copy is not off and unscheduled: {meta}")
		check("$project" not in copy.read_text() and root.name in copy.read_text(), "the copy does not carry the project's name")
		subagents.sync(root.name, root)
		slash = root / ".claude" / "skills" / "planner" / "SKILL.md"
		check(slash.is_file() and "/planner" in slash.read_text(), f"no /planner slash entry after sync: {sorted(p.as_posix() for p in root.rglob('*.md'))}")


def test_project_manager_roadmap() -> None:
	"""The weekly visit links the roadmap to the backlog: it reads the compass and the milestones, links and
	files items, audits the maintenance lane, batches an ended milestone's items, and carries out the answers
	(ana 0124)."""
	pm = (TEMPLATES / "project-manager" / "agent.md").read_text()
	for needle in ("`.ana/compass.md`", "`ana roadmap`", "first, which active milestone it serves",
				   "and `milestone` as \"Roadmap\" says", "## Roadmap", "the visit says nothing about milestones",
				   "--milestone <id>", "Audit the maintenance lane", "goes back to unplanned",
				   "in one inbox question: `agt inbox ask --script autopilot --agent project-manager`",
				   "`as-proposed`", "its comment is the decision", "do for each item exactly what his answer says",
				   "`ana issue close <id> --as discarded`", "`ana issue backlog <id>`", "per <entry id>",
				   "Ask for a planner session", "passed its `reviewBy`", "`## Milestones`", "`## Off-plan`", "`## Ended`",
				   "You never edit `.ana/compass.md` or anything in `.ana/roadmap/`."):
		check(needle in pm, f"project-manager template lost roadmap detail {needle!r}")
	state_rule = next((para for para in pm.split("\n\n") if para.startswith("Approving the plan is Tiago's call.")), "")
	check("as Tiago's answer to an ended-milestone batch" in state_rule,
		  f"project-manager's state rule does not allow carrying out the batch answer: {state_rule!r}")
	# Work under way is never in the batch: the design keeps it going when its milestone ends.
	check("work under way" in pm and "keeps going and is not in the batch" in pm, "project-manager batches work under way")


def test_project_manager_no_plan_hold() -> None:
	"""The roadmap is a reminder, not a gate (ana 0142): the project-manager asks nothing for held items, because
	nothing is held. It still names the off-plan ready items in its plan, with a question for Tiago."""
	pm = (TEMPLATES / "project-manager" / "agent.md").read_text()
	for gone in ("- **Held items", "roadmapGate", "plan-held", "--deviate", "the \"opa\""):
		check(gone not in pm, f"project-manager template still has the plan gate: {gone!r}")
	off_plan = next((line for line in pm.splitlines() if line.startswith("- `## Off-plan`")), "")
	check(off_plan and "question for Tiago" in off_plan and "held" not in off_plan, f"the plan's Off-plan part: {off_plan!r}")


def test_finder_template() -> None:
	path = TEMPLATES / "finder" / "agent.md"
	check(path.is_file(), "finder template is missing")
	if not path.is_file():
		return
	text = path.read_text()
	meta = frontmatter(text)
	visual = frontmatter((TEMPLATES / "visual-bug-finder" / "agent.md").read_text())
	for key, expected in {
		"name": "finder", "enabled": "false", "triggerSchedule": "weekly",
		"engine": visual["engine"], "model": visual["model"],
	}.items():
		check(meta.get(key) == expected, f"finder {key} must be {expected!r}")
	check(bool(meta.get("description")), "finder must have a description")
	check("allowedTools" not in meta, "finder must omit allowedTools")
	for phrase in (
		"## This project", "## Lens", "never edits product code", "never takes items", "never merges or pushes",
		"10", "ana issues --tag", "--state backlog", "--type bug", "finders.promotion",
		"inbox-all", "inbox-critical", "auto-ready", "shippedAs", "## Affected areas",
		"git show --stat", "cursor.json", "git ls-files -s", "7 days", "E-1",
		"agt inbox post --script autopilot --agent <its name>",
	):
		check(phrase in text, f"finder instructions lack {phrase!r}")
	project = re.search(r"^## This project\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
	check(project is not None and "Re-check age" in project[1] and "30" in project[1],
		  "finder This project does not name the re-check age and its default of 30 days")
	walk = re.search(r"^## What to walk\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
	check(walk is not None, "finder must have a What to walk section")
	if walk:
		for phrase in (
			"cursor.json", "git ls-files -s", "heading section", "(top)", "line range",
			"every part", "unchecked", "old shape", "git diff <old blob> <new blob>",
			"30 days", "git diff --unified=10 <shippedAs>^1 <shippedAs>", "context lines",
			"git grep --cached", "-F -w", "docs/superpowers/", "top 3", "ships",
			"fenced code block", "breaking ties by doc path", "first line number",
			"the basename only when it has a `.`", "one token rule",
			"records only the sections step 2 chose", "check only the sections step 2 chose",
		):
			check(phrase in walk[1], f"finder What to walk lacks {phrase!r}")
	lens = re.search(r"^### conformance\n(.*?)(?=^#{1,3} |\Z)", text, re.MULTILINE | re.DOTALL)
	check(lens is not None, "finder must have a conformance lens")
	if lens:
		for phrase in (
			"Tag: `conformance`", "doc's `path:line`", "code's `path:line`",
			"`command`", "`test`", "`manual`", "Which is right, the doc or the code?",
		):
			check(phrase in lens[1], f"conformance lens lacks {phrase!r}")


def test_finder_bug_hunter_lens() -> None:
	text = (TEMPLATES / "finder" / "agent.md").read_text()
	lens = re.search(r"^### bug-hunter\n(.*?)(?=^#{1,3} |\Z)", text, re.MULTILINE | re.DOTALL)
	check(lens is not None, "finder must have a bug-hunter lens")
	if lens:
		for phrase in (
			"Tag: `bug-hunter`", "callers", "importers", "the tests", "cursor",
			"twice", "default branch", "Fails on <branch> at <short sha>",
			"scratch folder", "A failure seen once is not filed", "unconfirmed",
		):
			check(phrase in lens[1], f"bug-hunter lens lacks {phrase!r}")


def test_finder_security_lens() -> None:
	text = (TEMPLATES / "finder" / "agent.md").read_text()
	section = re.search(r"^## Lens\n(.*?)(?=^#{1,2} |\Z)", text, re.MULTILINE | re.DOTALL)
	lens = section and re.search(r"^### security\n(.*?)(?=^### |\Z)", section[1], re.MULTILINE | re.DOTALL)
	check(lens is not None, "finder must have a security subsection under Lens")
	if not lens:
		return
	security = lens[1]
	for phrase in (
		"`security` tag", "recently shipped", "This project", "cursor", "input", "sink",
		"`path:line` for each hop", "value it carries", "validation or escaping",
		"E-1 as a `manual` check", "remediation note", "Expected", "only in the item and the inbox digest",
		"defensive property as R-1", "E-2 as a `test` check", "benign fixture", "`command` check",
		"`severity: low`", "Open questions",
	):
		check(phrase in security, f"security lens lacks {phrase!r}")
	check(
		"For this lens, never write or run a reproduction, feed input to a sink, "
		"or run a check against a remote host." in security,
		"security lens must prohibit reproductions, feeding input to a sink, and remote checks",
	)
	check("scratch copy" not in security, "security lens calls for a scratch copy")


def test_finder_performance_lens() -> None:
	text = (TEMPLATES / "finder" / "agent.md").read_text()
	lens_section = text.partition("\n## Lens\n")[2].split("\n## ", 1)[0]
	lens = re.search(r"^### performance\n(.*?)(?=^### |\Z)", lens_section, re.MULTILINE | re.DOTALL)
	check(lens is not None, "finder must have a performance lens under Lens")
	if lens is None:
		return
	for phrase in (
		"Tag: `performance`", "median of 3", "commit before the ship",
		"documented limit", "at least 20%", "Write E-1 as a `command` check",
	):
		check(phrase in lens[1], f"performance lens lacks {phrase!r}")


def test_finder_filing_gives_parsed_check_format() -> None:
	sys.path.insert(0, str(Path(__file__).resolve().parent))
	import ana_items

	text = (TEMPLATES / "finder" / "agent.md").read_text()
	filing = re.search(r"^## Filing and promotion\n(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
	check(filing is not None, "finder must have a Filing and promotion section")
	if filing is None:
		return
	filing = filing[1]
	for phrase in (
		"- R-", "(covers R-", "· Steps:", "· Expected:", "Fails on <branch> at <short sha>",
		"`- **E-1:** …`", "`- **R-1:** …`", "not read as requirements or checks",
	):
		check(phrase in filing, f"finder filing step lacks {phrase!r}")
	for kind in ("command", "test", "page", "manual"):
		check(re.search(rf"\b{kind}\b", filing) is not None, f"finder filing step lacks the check type {kind!r}")
	blocks = re.findall(r"^[ \t]*```[^\n]*\n(.*?)^[ \t]*```", filing, re.MULTILINE | re.DOTALL)
	lines = [line.strip() for block in blocks for line in block.splitlines()]
	reqs = [line for line in lines if line.startswith("- R-")]
	checks = [line for line in lines if line.startswith("- E-")]
	check(bool(reqs) and bool(checks), "finder filing step must give an example requirement and check line")
	body = ana_items.NEW_SHAPE_BODY.replace(
		"## Requirements\n", "## Requirements\n\n" + "\n".join(reqs) + "\n", 1,
	).replace("**Checks**\n", "**Checks**\n\n" + "\n".join(checks) + "\n", 1)
	check(ana_items.has_eval_checks(body), "the finder's example check line does not parse as a check")
	problems = ana_items.eval_problems(body)
	check(problems == [], f"the finder's example lines have eval problems: {problems}")


def main() -> int:
	test_shipper_conflict_is_origin_analysis_not_ship_blocked()
	test_shipper_baselines_before_merge_and_does_not_false_revert()
	test_shipper_checks_eval_before_finishing_the_ship()
	test_templates_omit_allowed_tools()
	test_finder_template()
	test_finder_bug_hunter_lens()
	test_finder_security_lens()
	test_finder_performance_lens()
	test_finder_filing_gives_parsed_check_format()
	test_worker_finishes_a_shipper_conflict_back_in_review()
	test_item_triggered_templates_confirm_human_reason()
	test_temporary_blocker_rule_shared()
	test_worker_and_reviewer_work_as_the_developer()
	test_project_manager_error_backstop()
	test_templates_dependency_rule()
	test_project_manager_status_section()
	test_changelog_flow_across_templates()
	test_issue_writer_template()
	test_designer_template()
	test_reviewer_runs_manual_checks()
	test_coordinator_template()
	test_planner_template()
	test_planner_added_and_reachable()
	test_project_manager_roadmap()
	test_project_manager_no_plan_hold()
	test_new_shape_in_role_templates()
	if FAILURES:
		for f in FAILURES:
			print(f"FAIL: {f}", file=sys.stderr)
		print(f"{len(FAILURES)} failure(s)", file=sys.stderr)
		return 1
	print("ok")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
