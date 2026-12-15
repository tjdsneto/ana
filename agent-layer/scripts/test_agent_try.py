#!/usr/bin/env python3
"""Tests for `ana agent try` (ana 0152): a template runs once, filled from a note, in a scratch project, with a
fake engine standing in for the model. Nothing outside the scratch folder and --out is written, and no `agt`
call reaches the real command."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ANA = [sys.executable, str(ROOT / "cli" / "ana")]
FAILURES: list[str] = []
# In every text the trial writes, so a file it reached outside the scratch folder can be told from one the
# daemon or another run changed at the same time.
MARKER = f"trial-{uuid.uuid4().hex[:12]}"
NOTE = f"- **Conventions to read:** CLAUDE.md and docs/standards.md (a trial note, 0152, {MARKER})."
BRIEF = f"File one item about the login page timing out ({MARKER})."

# Writes an item and a file, posts to the inbox through `agt`, prints Claude-shaped JSON, and records that it
# ran (TRY_TEST_RECORD). TRY_TEST_EXIT makes it fail.
FAKE_ENGINE = f"""#!{sys.executable}
import json, os, subprocess, sys
prompt = sys.stdin.read()
record = os.environ.get("TRY_TEST_RECORD")
if record:
	with open(record, "a") as fh:
		fh.write(json.dumps({{"args": sys.argv[1:], "cwd": os.getcwd()}}) + "\\n")
if os.environ.get("TRY_TEST_EXIT"):
	print("the engine broke", file=sys.stderr)
	sys.exit(int(os.environ["TRY_TEST_EXIT"]))
os.makedirs(".ana/issues", exist_ok=True)
with open(".ana/issues/0001-login-timeout.md", "w") as fh:
	fh.write("---\\nid: \\"0001\\"\\ntitle: login page times out " + os.environ["TRY_TEST_MARKER"] + "\\nstate: backlog\\n---\\n\\n# 0001\\n")
os.makedirs("notes", exist_ok=True)
with open("notes/repro.txt", "w") as fh:
	fh.write("repro\\n")
subprocess.run(["agt", "inbox", "post", "--title", "trial post " + os.environ["TRY_TEST_MARKER"], "--body", "what I would post"], check=True, capture_output=True)
print(json.dumps({{"result": "filed 0001 for the login timeout"}}))
"""

# A recorder `agt` for the caller's PATH: if anything reaches it, it leaves a line in TRY_TEST_AGT_LOG.
OUTER_AGT = f"""#!{sys.executable}
import os, sys
with open(os.environ["TRY_TEST_AGT_LOG"], "a") as fh:
	fh.write(" ".join(sys.argv[1:]) + "\\n")
"""


def check(cond: bool, msg: str) -> None:
	if not cond:
		FAILURES.append(msg)


def world(tmp: Path) -> dict:
	"""A fake engine and its config, a note, a brief, and a recorder `agt` on PATH."""
	engine = tmp / "fake-engine"
	engine.write_text(FAKE_ENGINE)
	engine.chmod(0o755)
	config = tmp / "config.json"
	config.write_text(json.dumps({"engines": {"claude": [str(engine)]}, "dispatchLog": "state/dispatch.jsonl"}))
	note = tmp / "note.md"
	note.write_text(NOTE + "\n")
	brief = tmp / "brief.md"
	brief.write_text(BRIEF + "\n")
	bin_dir = tmp / "bin"
	bin_dir.mkdir()
	(bin_dir / "agt").write_text(OUTER_AGT)
	(bin_dir / "agt").chmod(0o755)
	env = {key: value for key, value in os.environ.items() if not key.startswith("ANA_")}
	env.update({
		"PATH": os.pathsep.join([str(bin_dir), env.get("PATH", "")]),
		"TRY_TEST_AGT_LOG": str(tmp / "outer-agt.log"),
		"TRY_TEST_RECORD": str(tmp / "engine-calls.log"),
		"TRY_TEST_MARKER": MARKER,
	})
	return {"config": config, "note": note, "brief": brief, "env": env, "tmp": tmp}


def ana_try(w: dict, *extra: str, template: str = "issue-writer", cwd: Path | None = None, env: dict | None = None,
			note: bool = True, brief: bool = True) -> subprocess.CompletedProcess:
	args = [*ANA, "agent", "try", template, "--out", str(w["tmp"] / "out"), "--config", str(w["config"])]
	if note:
		args += ["--project-note", str(w["note"])]
	if brief:
		args += ["--brief", str(w["brief"])]
	return subprocess.run([*args, *extra], capture_output=True, text=True, env=env or w["env"], cwd=cwd or w["tmp"], timeout=120)


def this_project(copy: Path) -> str:
	match = re.search(r"^## This project[ \t]*\n(.*?)(?=^## |\Z)", copy.read_text(), re.M | re.S)
	return match.group(1) if match else ""


def snapshot(paths: list[Path]) -> dict[str, int]:
	"""File names and sizes under each path (a file or a folder)."""
	out: dict[str, int] = {}
	for path in paths:
		if path.is_file():
			out[str(path)] = path.stat().st_size
		elif path.is_dir():
			for file in path.rglob("*"):
				if file.is_file():
					out[str(file)] = file.stat().st_size
	return out


def main_checkout() -> Path | None:
	out = subprocess.run(["git", "-C", str(ROOT), "worktree", "list", "--porcelain"], capture_output=True, text=True)
	for line in out.stdout.splitlines():
		if line.startswith("worktree "):
			return Path(line.split(" ", 1)[1])
	return None


def test_run_saves_items_and_final_message() -> None:
	"""E-1: exit 0, the item file and the final message in --out, the note in the kept copy's "This project"."""
	with tempfile.TemporaryDirectory() as t:
		w = world(Path(t))
		scratch = w["tmp"] / "scratch"
		got = ana_try(w, "--keep", "--scratch", str(scratch))
		out = w["tmp"] / "out"
		check(got.returncode == 0, f"E-1: ana agent try failed: {got.stdout}{got.stderr}")
		check(got.stdout.strip() == str(out.resolve()), f"E-1: stdout is not the --out path: {got.stdout!r}")
		check((out / "items" / "0001-login-timeout.md").is_file(), f"E-1: the item file is not in --out: {sorted(p.name for p in out.rglob('*'))}")
		final = (out / "final-message.md").read_text() if (out / "final-message.md").is_file() else ""
		check("filed 0001 for the login timeout" in final, f"E-1: final message not saved: {final!r}")
		check((out / "files" / "notes" / "repro.txt").is_file(), "E-1: a file the run wrote outside .ana/issues is not in --out/files")
		check((out / "run" / "prompt.md").is_file() and (out / "run" / "meta.json").is_file(), "E-1: the run folder is not in --out/run")
		meta = json.loads((out / "run" / "meta.json").read_text()) if (out / "run" / "meta.json").is_file() else {}
		check(meta.get("model") == "claude-opus-5-5" and meta.get("engine") == "claude",
			  f"E-1: the run did not use the copy's engine and model: {meta.get('engine')}/{meta.get('model')}")
		check(BRIEF in meta.get("goal", ""), f"E-1: the brief is not the run's goal: {meta.get('goal')!r}")
		copy = scratch / "project" / ".ana" / "agents" / "issue-writer" / "agent.md"
		check(copy.is_file() and NOTE in this_project(copy), f"E-1: the kept copy's \"This project\" lacks the note: {this_project(copy)[:200]!r}")
		check(copy.is_file() and "Replace each line" not in this_project(copy), "E-1: the template's placeholder text is still under \"This project\"")


def marked(paths: list[Path]) -> list[str]:
	"""Files under paths that carry this trial's marker."""
	hits = []
	for name in snapshot(paths):
		try:
			if MARKER in Path(name).read_text(errors="replace"):
				hits.append(name)
		except OSError:
			pass
	return hits


def test_touches_nothing_outside() -> None:
	"""E-2: the real project's agents, issues, the registry and the daemon state are unchanged; no `agt` call
	reaches the caller's PATH; the post the run made is saved in --out/inbox.

	The project the command runs in, and this checkout when it is a worktree, must keep every file name and
	size. The main checkout is live: the daemon and other runs write its issues and state while the test runs,
	so a change there counts only when the file carries this trial's marker."""
	with tempfile.TemporaryDirectory() as t:
		w = world(Path(t))
		real = w["tmp"] / "real-project"
		(real / ".ana" / "agents" / "worker").mkdir(parents=True)
		(real / ".ana" / "agents" / "worker" / "agent.md").write_text("---\nname: worker\n---\nwork\n")
		(real / ".ana" / "issues").mkdir()
		(real / ".ana" / "issues" / "0001-x.md").write_text("---\nid: \"0001\"\n---\n")
		def project_paths(base: Path) -> list[Path]:
			return [base / ".ana" / "agents", base / ".ana" / "issues", base / "agent-layer" / "registry.json", base / "autopilot" / "state"]

		main = main_checkout() or ROOT
		strict = [real / ".ana"] + (project_paths(ROOT) if ROOT.resolve() != main.resolve() else [])
		live = project_paths(main)
		before = snapshot(strict)
		live_before = snapshot(live)
		got = ana_try(w, cwd=real)
		after = snapshot(strict)
		live_after = snapshot(live)
		check(got.returncode == 0, f"E-2: ana agent try failed: {got.stdout}{got.stderr}")
		changed = sorted(k for k in set(before) | set(after) if before.get(k) != after.get(k))
		check(bool(before) and not changed, f"E-2: files outside the scratch folder changed: {changed}")
		live_changed = [Path(k) for k in set(live_before) | set(live_after) if live_before.get(k) != live_after.get(k)]
		check(not marked(live_changed), f"E-2: the trial wrote into the main checkout: {marked(live_changed)}")
		check(not marked(live), f"E-2: a main-checkout file carries the trial's marker: {marked(live)}")
		check(not (w["tmp"] / "outer-agt.log").exists(),
			  f"E-2: an agt call reached the caller's PATH: {(w['tmp'] / 'outer-agt.log').read_text() if (w['tmp'] / 'outer-agt.log').exists() else ''}")
		posts = sorted((w["tmp"] / "out" / "inbox").glob("*.json"))
		argv = json.loads(posts[0].read_text())["argv"] if posts else []
		check(argv[:2] == ["inbox", "post"] and "what I would post" in argv, f"E-2: the run's inbox post is not saved in --out/inbox: {argv}")


def test_failures_and_cleanup() -> None:
	"""E-3: a missing template, a missing --brief and a failed run exit non-zero with the reason; the scratch
	folder goes without --keep and stays with it."""
	with tempfile.TemporaryDirectory() as t:
		w = world(Path(t))
		got = ana_try(w, template="no-such-agent")
		check(got.returncode != 0 and "no template 'no-such-agent'" in got.stderr, f"E-3: a missing template: {got.returncode} {got.stderr!r}")
		got = ana_try(w, brief=False)
		check(got.returncode != 0 and "--brief" in got.stderr, f"E-3: a missing --brief: {got.returncode} {got.stderr!r}")
		got = ana_try(w, "--brief", str(w["tmp"] / "nope.md"), brief=False)
		check(got.returncode != 0 and "nope.md is not a file" in got.stderr, f"E-3: a --brief that does not exist: {got.returncode} {got.stderr!r}")
		check(not (w["tmp"] / "out").exists(), "E-3: a refused try wrote --out")

		scratch = w["tmp"] / "scratch-failed"
		env = {**w["env"], "TRY_TEST_EXIT": "1"}
		got = ana_try(w, "--scratch", str(scratch), env=env)
		check(got.returncode != 0 and "failed with exit code 1" in got.stderr and "the engine broke" in got.stderr,
			  f"E-3: a failed run: {got.returncode} {got.stderr!r}")
		check(not scratch.exists(), "E-3: the scratch folder stayed after a failed run without --keep")
		check((w["tmp"] / "out" / "run" / "exit_code").is_file(), "E-3: a failed run left nothing in --out to look at")

		for keep in (False, True):
			out = w["tmp"] / "out"
			subprocess.run(["rm", "-rf", str(out)])
			scratch = w["tmp"] / f"scratch-{keep}"
			got = ana_try(w, "--scratch", str(scratch), *(["--keep"] if keep else []))
			check(got.returncode == 0, f"E-3: the run failed (keep={keep}): {got.stderr!r}")
			check(scratch.exists() == keep, f"E-3: scratch exists={scratch.exists()} with keep={keep}")

		subprocess.run(["rm", "-rf", str(w["tmp"] / "out")])
		got = ana_try(w, "--keep")
		kept = next((line.split(": ", 1)[1] for line in got.stderr.splitlines() if line.startswith("scratch kept: ")), "")
		check(got.returncode == 0 and bool(kept) and Path(kept).is_dir(), f"E-3: the default temporary scratch was not kept: {got.stderr!r}")
		if kept and Path(kept).is_dir() and "ana-agent-try-" in kept:
			subprocess.run(["rm", "-rf", kept])


def test_prepare_only() -> None:
	"""E-6: no engine call, nothing in --out, one command line naming the scratch folder and the copy, the
	scratch kept with the note filled; the line makes the run; a missing template still fails."""
	with tempfile.TemporaryDirectory() as t:
		w = world(Path(t))
		scratch = w["tmp"] / "scratch"
		got = ana_try(w, "--prepare-only", "--scratch", str(scratch))
		record = w["tmp"] / "engine-calls.log"
		out = w["tmp"] / "out"
		check(got.returncode == 0, f"E-6: --prepare-only failed: {got.stdout}{got.stderr}")
		check(not record.exists(), "E-6: --prepare-only started the engine")
		check(not out.exists() or not any(out.iterdir()), "E-6: --prepare-only wrote --out")
		lines = got.stdout.strip().splitlines()
		check(len(lines) == 1, f"E-6: stdout is not one command line: {got.stdout!r}")
		line = lines[0] if lines else ""
		check(str(scratch.resolve()) in line and " run trial issue-writer " in line, f"E-6: the line does not name the scratch and the copy: {line}")
		copy = scratch / "project" / ".ana" / "agents" / "issue-writer" / "agent.md"
		check(copy.is_file() and NOTE in this_project(copy), "E-6: the scratch copy is missing or lacks the note")

		ran = subprocess.run(["/bin/sh", "-c", line], capture_output=True, text=True, env=w["env"], cwd=w["tmp"], timeout=60)
		check(ran.returncode == 0 and "launched trial/issue-writer" in ran.stdout, f"E-6: the printed line did not launch: {ran.stdout}{ran.stderr}")
		runs = sorted((scratch / "project" / ".ana" / "runs").glob("*-issue-writer"))
		deadline = time.monotonic() + 30
		while runs and not (runs[-1] / "exit_code").is_file() and time.monotonic() < deadline:
			time.sleep(0.2)
		check(bool(runs) and (runs[-1] / "exit_code").read_text().strip() == "0", f"E-6: the printed line made no finished run: {runs}")
		check(record.exists() and str(scratch.resolve() / "project") in record.read_text(), "E-6: the fake engine did not run in the scratch project")
		check((scratch / "project" / ".ana" / "issues" / "0001-login-timeout.md").is_file(), "E-6: the run from the line did not write its item")
		check(not (w["tmp"] / "outer-agt.log").exists(), "E-6: the run from the line reached the caller's agt")

		got = ana_try(w, "--prepare-only", template="no-such-agent")
		check(got.returncode != 0 and "no template" in got.stderr, f"E-6: a missing template with --prepare-only: {got.returncode} {got.stderr!r}")


def test_edge_cases() -> None:
	"""A template with no "This project" section fails naming it; --out inside the scratch folder is refused;
	the try command is not one the agent guard refuses an autopilot agent."""
	with tempfile.TemporaryDirectory() as t:
		w = world(Path(t))
		templates = w["tmp"] / "templates"
		(templates / "bare").mkdir(parents=True)
		(templates / "bare" / "agent.md").write_text("---\nname: bare\nengine: claude\n---\nYou are bare for $project.\n\n## Steps\n\n1. Work.\n")
		scratch = w["tmp"] / "scratch-bare"
		got = ana_try(w, "--templates", str(templates), "--scratch", str(scratch), template="bare")
		check(got.returncode != 0 and "template 'bare' has no \"## This project\" section" in got.stderr, f"edge: a template with no This project: {got.stderr!r}")
		check(not scratch.exists(), "edge: the scratch folder stayed after a refused template")

		scratch = w["tmp"] / "scratch"
		got = subprocess.run([*ANA, "agent", "try", "issue-writer", "--project-note", str(w["note"]), "--brief", str(w["brief"]),
							  "--out", str(scratch / "out"), "--scratch", str(scratch), "--config", str(w["config"])],
							 capture_output=True, text=True, env=w["env"], cwd=w["tmp"])
		check(got.returncode != 0 and "inside the scratch folder" in got.stderr, f"edge: --out inside the scratch: {got.stderr!r}")
		check(not scratch.exists(), "edge: a refused --out made the scratch folder")

	sys.path.insert(0, str(ROOT / "agent-layer" / "plugins" / "claude" / "hooks"))
	import importlib.machinery
	import importlib.util
	loader = importlib.machinery.SourceFileLoader("agent_guard", str(ROOT / "agent-layer" / "plugins" / "claude" / "hooks" / "agent-guard"))
	spec = importlib.util.spec_from_loader("agent_guard", loader)
	assert spec is not None
	guard = importlib.util.module_from_spec(spec)
	loader.exec_module(guard)
	command = "ana agent try worker --project-note n.md --brief b.md --out .ana/tmp/reviewer/0152/out"
	check(not guard.runs_autopilot_agent(command), "edge: the agent guard counts `ana agent try` as changing an agent")


def main() -> int:
	test_run_saves_items_and_final_message()
	test_touches_nothing_outside()
	test_failures_and_cleanup()
	test_prepare_only()
	test_edge_cases()
	if FAILURES:
		for f in FAILURES:
			print(f"FAIL: {f}", file=sys.stderr)
		print(f"{len(FAILURES)} failure(s)", file=sys.stderr)
		return 1
	print("ok")
	return 0


if __name__ == "__main__":
	raise SystemExit(main())
