#!/usr/bin/env python3
"""Tests for probe-instructions: its fixture, the commands it would run, and how it reads an answer (ana 0150).
The probe itself starts real harness sessions and is run by hand; nothing here starts one."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
loader = importlib.machinery.SourceFileLoader("probe_instructions", str(SCRIPTS / "probe-instructions"))
spec = importlib.util.spec_from_loader("probe_instructions", loader)
probe = importlib.util.module_from_spec(spec)
loader.exec_module(probe)


def fail(msg: str) -> None:
    print(f"FAIL: {msg}")
    sys.exit(1)


def check(cond: bool, msg: str) -> None:
    if not cond:
        fail(msg)


def test_fixture() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        files = probe.build_fixture(root)
        tokens = [token for _path, token in files]
        check(len(tokens) == len(set(tokens)), f"every file has its own token: {tokens}")
        for path, token in files:
            check(path.is_file() and token in path.read_text(), f"{path} does not carry {token}")
            check(sum(token in p.read_text() for p, _t in files) == 1, f"{token} appears in more than one file")
        rel = {path.relative_to(root).as_posix() for path, _t in files}
        for expected in ("wrapper/CLAUDE.md", "wrapper/AGENTS.md", "wrapper/GEMINI.md", "wrapper/.claude/rules/probe.md",
                         "wrapper/.cursor/rules/probe.mdc", "wrapper/team/CLAUDE.md", "wrapper/team/AGENTS.md",
                         "local/CLAUDE.md", "local/.claude/rules/probe.md", "local/.cursor/rules/probe.mdc"):
            check(expected in rel, f"the fixture lacks {expected}: {sorted(rel)}")
        check(not (root / "wrapper" / ".git").exists(), "the wrapper is not a git repo")
        for repo in ("wrapper/team", "local"):
            out = subprocess.run(["git", "-C", str(root / repo), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
            check(out.returncode == 0 and Path(out.stdout.strip()).resolve() == (root / repo).resolve(), f"{repo} is its own git repo")
        exclude = (root / "local" / ".git" / "info" / "exclude").read_text()
        check("/.claude/rules/" in exclude and "/.cursor/rules/" in exclude, f"the local project keeps its personal files out of git: {exclude}")
        mdc = (root / "wrapper" / ".cursor" / "rules" / "probe.mdc").read_text()
        check(mdc.startswith("---\n") and "alwaysApply: true" in mdc, f"the Cursor rule is always applied: {mdc}")
        check("ZQ-WRAP-COMPASS" in tokens and "ZQ-LOCAL-COMPASS" in tokens, f"the fixture lacks the compass tokens: {tokens}")
        for level, token in (("wrapper", "ZQ-WRAP-COMPASS"), ("local", "ZQ-LOCAL-COMPASS")):
            rules = root / level / ".claude" / "rules" / "ana.md"
            check(rules.is_file() and token in rules.read_text(), f"{level} has no rules file carrying {token}")
        sys.path.insert(0, str(SCRIPTS))
        import ana_registry
        registry = ana_registry.load(root / "registry.json")
        paths = sorted(entry["path"] for entry in registry["projects"])
        check(paths == sorted(str((root / level).resolve()) for level in ("wrapper", "local")), f"registry paths: {paths}")
        check("/.claude/rules/ana.md" in (root / "local" / ".git" / "info" / "exclude").read_text(), "the local rules file is not excluded")
        team = root / "wrapper" / "team"
        team_files = {path.relative_to(team).as_posix() for path in team.rglob("*") if path.is_file() and ".git" not in path.relative_to(team).parts}
        check(team_files == {rel for rel, _name in probe.TEAM_FILES}, f"the fixture wrote into the team repo: {sorted(team_files)}")


def test_commands() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp)
        harnesses = probe.HARNESSES
        check(set(harnesses) == {"claude", "codex", "cursor", "gemini", "agy", "dsh"}, f"the six harnesses: {sorted(harnesses)}")
        for name, harness in harnesses.items():
            argv, stdin = harness.command("PROMPT", cwd, cwd / "last.md")
            check(argv and isinstance(argv[0], str), f"{name} has a command")
            check("PROMPT" in argv or stdin == "PROMPT", f"{name} gets the prompt as an argument or on stdin: {argv}")
        claude, stdin = harnesses["claude"].command("PROMPT", cwd, cwd / "last.md")
        check("--tools" in claude and claude[claude.index("--tools") + 1] == "", f"claude runs with tools off: {claude}")
        check(stdin == "PROMPT" and "PROMPT" not in claude, "claude reads the prompt on stdin, so the variadic --tools cannot swallow it")
        codex, stdin = harnesses["codex"].command("PROMPT", cwd, cwd / "last.md")
        check("read-only" in codex and "--skip-git-repo-check" in codex and stdin == "PROMPT", f"codex is read-only and reads stdin: {codex}")
        check("--dangerously-bypass-hook-trust" in codex, f"codex would stop on hook trust, which the probe does not measure: {codex}")
        cursor, _ = harnesses["cursor"].command("PROMPT", cwd, cwd / "last.md")
        check("--force" not in cursor and "--yolo" not in cursor, f"cursor never auto-approves tools: {cursor}")


def test_reading_answers() -> None:
    check(probe.tokens_in("ZQ-WRAP-CLAUDE-MD\nZQ-TEAM-AGENTS-MD\nnoise ZQ-nope") == ["ZQ-TEAM-AGENTS-MD", "ZQ-WRAP-CLAUDE-MD"],
          "tokens are read from the answer, sorted, malformed ones left out")
    claude = json.dumps({"type": "result", "result": "ZQ-WRAP-CLAUDE-MD"})
    check(probe.final_text("claude", claude, None) == "ZQ-WRAP-CLAUDE-MD", "claude's answer is its result")
    stream = "\n".join(json.dumps(e) for e in (
        {"type": "tool_call", "subtype": "started", "tool_call": {"readToolCall": {"args": {"path": "AGENTS.md"}}}},
        {"type": "result", "result": "ZQ-WRAP-AGENTS-MD"},
    ))
    check(probe.final_text("cursor", stream, None) == "ZQ-WRAP-AGENTS-MD", "the stream's answer is its last result")
    check(probe.tool_events(stream) >= 1, "a tool call in the stream is counted")
    check(probe.tool_events(claude) == 0, "no tool call in a plain result")
    gemini = json.dumps({"response": "ZQ-WRAP-GEMINI-MD", "stats": {"tools": {"totalCalls": 2}}})
    check(probe.final_text("gemini", gemini, None) == "ZQ-WRAP-GEMINI-MD" and probe.tool_events(gemini) == 2,
          "gemini's answer is its response, and its tool count is read")
    agy = "\n".join(json.dumps(e) for e in (
        {"event": "step_update", "step_update": {"text_delta": "ZQ-WRAP-AGENTS-MD\nZQ-WRA"}},
        {"event": "result", "result": {"status": "SUCCESS", "response": "ZQ-WRAP-AGENTS-MD\nZQ-WRAP-GEMINI-MD\n"}},
    ))
    check(probe.tokens_in(probe.final_text("agy", agy, None)) == ["ZQ-WRAP-AGENTS-MD", "ZQ-WRAP-GEMINI-MD"],
          f"agy's answer is the response inside its result event: {probe.final_text('agy', agy, None)!r}")
    check(not probe.tokens_in(probe.PROMPT), "the prompt carries no token a session could echo back")
    with tempfile.TemporaryDirectory() as tmp:
        last = Path(tmp) / "last.md"
        last.write_text("ZQ-LOCAL-AGENTS-MD\n")
        check(probe.final_text("codex", "{\"type\": \"thread.started\"}", last).strip() == "ZQ-LOCAL-AGENTS-MD", "codex's answer is its last message file")
    check(probe.final_text("dsh", "ZQ-LOCAL-AGENTS-MD\n", None) == "ZQ-LOCAL-AGENTS-MD\n", "plain text is the answer as it is")


def test_dry_run() -> None:
    out = subprocess.run([sys.executable, str(SCRIPTS / "probe-instructions"), "--dry-run", "--harness", "claude"],
                         capture_output=True, text=True, timeout=60)
    check(out.returncode == 0, f"dry run failed: {out.stderr}")
    check("ZQ-WRAP-CLAUDE-MD" in out.stdout and "wrapper/team" in out.stdout and "claude" in out.stdout, f"dry run lists the fixture and commands: {out.stdout}")
    check("codex" not in out.stdout.split("Commands", 1)[-1], "--harness limits the commands")


def main() -> None:
    test_fixture()
    test_commands()
    test_reading_answers()
    test_dry_run()
    print("ok: probe-instructions")


if __name__ == "__main__":
    main()
