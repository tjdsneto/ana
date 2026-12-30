#!/usr/bin/env python3
"""Contract test for the ana plugin's agent-guard hook: no ana agent changes an agent's definition."""
from __future__ import annotations

import importlib.util
import inspect
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from importlib.machinery import SourceFileLoader
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUARD_PATH = ROOT / "plugins" / "claude" / "hooks" / "agent-guard"
HOOKS_JSON = ROOT / "plugins" / "claude" / "hooks" / "hooks.json"
AGY_ADAPTER = ROOT / "plugins" / "agy" / "agent-guard-agy"
AGY_HOOKS = ROOT / "plugins" / "agy" / "hooks.json"
CURSOR_ADAPTER = ROOT / "plugins" / "cursor-guard" / "hooks" / "agent-guard-cursor"
CURSOR_HOOKS = ROOT / "plugins" / "cursor-guard" / "hooks" / "hooks.json"
CURSOR_MANIFEST = ROOT / "plugins" / "cursor-guard" / ".cursor-plugin" / "plugin.json"
GROK_ADAPTER = ROOT / "plugins" / "grok-guard" / "hooks" / "agent-guard-grok"
GROK_HOOKS = ROOT / "plugins" / "grok-guard" / "hooks" / "hooks.json"
GROK_MANIFEST = ROOT / "plugins" / "grok-guard" / ".grok-plugin" / "plugin.json"
# No .py suffix; load by path without load_module (gone on 3.15).
_loader = SourceFileLoader("agent_guard", str(GUARD_PATH))
_spec = importlib.util.spec_from_loader(_loader.name, _loader)
guard = importlib.util.module_from_spec(_spec)
sys.path.insert(0, str(GUARD_PATH.parent))
_loader.exec_module(guard)

FAILURES: list[str] = []


def check(cond: bool, msg: str) -> None:
    if not cond:
        FAILURES.append(msg)


def make_project(tmp: Path) -> Path:
    """The am-videos layout: agent folders, their .claude/skills links, and a nested craft .claude folder."""
    root = tmp / "proj"
    for name in ("worker", "peer"):
        folder = root / ".ana" / "agents" / name
        folder.mkdir(parents=True)
        (folder / "agent.md").write_text("orig\n")
        (folder / "SKILL.md").write_text("orig\n")
        for skills in (".claude/skills", ".agents/skills"):
            (root / skills).mkdir(parents=True, exist_ok=True)
            (root / skills / name).symlink_to(f"../../.ana/agents/{name}", target_is_directory=True)
    (root / ".ana" / "agents" / "worker" / "plans").mkdir()
    craft = root / "repo" / "craft" / ".claude" / "skills" / "edit"
    craft.mkdir(parents=True)
    (craft / "SKILL.md").write_text("orig\n")
    return root


def decision(root: Path, tool: str, tool_input: dict, env: dict | None = None, mode: str = "default") -> str | None:
    event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input,
             "cwd": str(root), "permission_mode": mode}
    verdict = guard.decide(event, {"CLAUDE_PROJECT_DIR": str(root), **(env or {})})
    return verdict[0] if verdict else None


def test_edit_tools(root: Path) -> None:
    agent = {"ANA_AGENT": "worker"}
    for path in (".ana/agents/worker/agent.md", ".ana/agents/peer/SKILL.md", ".claude/skills/peer/SKILL.md",
                 ".agents/skills/worker/agent.md", str(root / ".ana/agents/peer/agent.md"),
                 ".ANA/Agents/peer/AGENT.md", ".ana/agents/new-agent/agent.md"):
        check(decision(root, "Edit", {"file_path": path}) == "ask", f"interactive edit of {path} not asked")
        check(decision(root, "Write", {"file_path": path}, agent) == "deny", f"autopilot write of {path} not denied")
        check(decision(root, "Edit", {"file_path": path}, mode="bypassPermissions") is None, f"Tiago's bypass edit of {path} refused")
        check(decision(root, "Edit", {"file_path": path}, agent, mode="bypassPermissions") == "deny", f"autopilot bypass edit of {path} not denied")
    check(decision(root, "MultiEdit", {"file_path": ".ana/agents/peer/agent.md"}, agent) == "deny", "MultiEdit not covered")
    for path in (".ana/agents/worker/plans/2026-W48.md", ".ana/agents/worker/notes.md", "src/app.ts", ".ana/issues/0001-x.md"):
        check(decision(root, "Write", {"file_path": path}, agent) is None, f"ordinary write of {path} was touched")


def test_claude_folders(root: Path) -> None:
    opted = {"ANA_AGENT": "worker", "ANA_EDIT_CLAUDE_FOLDERS": "1"}
    craft = "repo/craft/.claude/skills/edit/SKILL.md"
    check(decision(root, "Edit", {"file_path": craft}, opted) == "allow", "opted-in agent not allowed its craft skill")
    check(decision(root, "Write", {"file_path": ".claude/commands/x.md"}, opted) == "allow", "opted-in agent not allowed .claude/commands")
    check(decision(root, "Edit", {"file_path": craft}, {"ANA_AGENT": "worker"}) is None, "craft skill opened without opting in")
    check(decision(root, "Edit", {"file_path": craft}, {"ANA_EDIT_CLAUDE_FOLDERS": "1"}) is None, "craft skill opened outside an autopilot run")
    for path in (".claude/settings.json", ".claude/settings.local.json", "repo/craft/.claude/settings.json"):
        check(decision(root, "Write", {"file_path": path}, opted) is None, f"{path} opened by editClaudeFolders")
    check(decision(root, "Write", {"file_path": ".claude/skills"}, opted) == "deny", "the project's skill folder was opened")
    check(decision(root, "Write", {"file_path": "/tmp/elsewhere/.claude/skills/x/SKILL.md"}, opted) is None, "a .claude folder outside the project opened")
    check(decision(root, "Edit", {"file_path": ".claude/skills/peer/SKILL.md"}, opted) == "deny", "an agent skill opened through its link")


def test_bash(root: Path) -> None:
    agent = {"ANA_AGENT": "worker"}
    writes = [
        "echo x >> .ana/agents/peer/agent.md",
        "sed -i '' 's/a/b/' .ana/agents/worker/agent.md",
        "python3 -c \"open('.ana/agents/peer/agent.md','a').write('x')\"",
        "cp notes.md .claude/skills/peer/SKILL.md",
        "rm -rf .ana/agents/peer",
        "mv .ana/agents/peer .ana/agents/old",
        "cd .ana/agents/peer && vim agent.md",
        "ls .ana/agents && rm -r .ana/agents/peer",
        "perl -pi -e 's/a/b/' .ana/agents/*/agent.md",
        "~/projects/ana/autopilot/autopilot agent rename am-videos worker builder",
        "ana agent rename am-videos worker builder",
        "ana --registry r.json agent install proj src.md",
        "ana agent set worker enabled false",
        "ana --dir /tmp/x agent set worker model m",
        "sh -c 'ana agent set worker enabled false'",
        "ana agent caught-up worker",
        "ana --dir /tmp/x agent caught-up worker",
        "sh -c 'ana agent caught-up worker'",
        # An unparseable line still errs on the side of the rule.
        "ana agent set worker model \"unclosed",
        "ana agent caught-up worker \"unclosed",
        "python3 autopilot/autopilot --registry r.json agent install p src.md",
        "bash -c '~/projects/ana/autopilot/autopilot agent rename p a b'",
        "cat .ana/agents/worker/agent.md > /tmp/copy",
        "tee .ana/agents/worker/SKILL.md < x",
        # A quoted operator or a read-only start does not open what follows.
        "grep -n \"a|b\" x; rm .ana/agents/peer/agent.md",
        "cd /x; echo x > .ana/agents/peer/agent.md",
        "ls .ana/agents 2>/dev/null; cp x .ana/agents/peer/agent.md",
        "ls .ana/agents\nrm -rf .ana/agents/peer",
        "ls .ana/agents | tee .ana/agents/peer/agent.md",
        "ls .ana/agents | xargs rm",
        "echo 'unclosed > .ana/agents/peer/agent.md",
        # Every way a redirection writes a file.
        "cat x >| .ana/agents/peer/agent.md",
        "cat x &> .ana/agents/peer/agent.md",
        "cat x 2> .ana/agents/peer/agent.md",
        "echo x >& .ana/agents/peer/agent.md",
        "echo x 1>>.ana/agents/peer/agent.md",
        # Read-only commands told to write, and commands that write.
        "sed -ni 's/a/b/' .ana/agents/peer/agent.md",
        "sed --in-place 's/a/b/' .ana/agents/peer/agent.md",
        "sed -n 's/a/b/w .ana/agents/peer/agent.md' x",
        "sort -o .ana/agents/peer/agent.md x",
        "uniq x .ana/agents/peer/agent.md",
        "yq -i '.a = 1' .ana/agents/peer/agent.md",
        "git diff --output=.ana/agents/peer/agent.md",
        "find .ana/agents -name agent.md -exec rm {} \\;",
        "chmod 000 .ana/agents/peer/agent.md",
        "ln -sf x .ana/agents/peer/agent.md",
        "truncate -s 0 .ana/agents/peer/agent.md",
        "node rewrite.js .ana/agents/peer/agent.md",
        # The closing backtick is not part of the name.
        "echo `rm .ana/agents/peer/agent.md`",
        "echo `rm /tmp/p/.ana/agents/peer/agent.md`",
        "echo `cat x>.ana/agents/peer/agent.md`",
    ]
    for command in writes:
        check(decision(root, "Bash", {"command": command}, agent) == "deny", f"Bash change not denied: {command}")
        check(decision(root, "Bash", {"command": command}) == "ask", f"Bash change not asked: {command}")
    reads = [
        "cat .ana/agents/worker/agent.md",
        "grep -n allowedTools .ana/agents/*/agent.md 2>/dev/null",
        "ls -la .ana/agents",
        "head -5 .claude/skills/peer/SKILL.md | wc -l",
        "git -C repo log -- .ana/agents/worker/agent.md",
        "diff .ana/agents/worker/agent.md .ana/agents/peer/agent.md > /dev/null",
        "find .ana/agents -name agent.md",
        "mkdir -p .ana/agents/worker/plans",
        "echo x >> .ana/agents/worker/plans/notes.md",
        "~/projects/ana/autopilot/autopilot skills sync am-videos",
        "ana agent templates",
        "ana agent drift --all",
        "ana agent add worker --dir /tmp/x",
        "ana skills sync am-videos",
        # Words that only mention the command, inside an argument, change nothing.
        "agt registry intent \"ana: autopilot agent permissions (dev-env claim)\"",
        "grep -n 'autopilot agent' docs/notes.md",
        "npm test",
        "git commit -m 'x'",
        # Two commands a bypass session was refused: a `|` inside a grep pattern, and a leading cd.
        "cd /Users/tjdsneto/projects/am-videos; ls .claude/agents .ana/agents .claude/rules 2>/dev/null; "
        "grep -rniE \"report|summary\" .claude/rules/*.md .ana/agents/*project-manager* .claude/agents/*project* 2>/dev/null | head -30",
        "ls /Users/tjdsneto/projects/am-videos/.ana/agents /Users/tjdsneto/projects/agent-tools/skills/conversation/tests; "
        "grep -rliE \"density|recap\" /Users/tjdsneto/projects/agent-tools/skills/conversation/tests | head",
        "cd .ana/agents/peer && cat agent.md",
        "sed -n '1,20p' .ana/agents/worker/agent.md",
        "grep 'a;b' .ana/agents/worker/agent.md",
        "grep '>' .ana/agents/worker/agent.md",
        "cat .ana/agents/worker/agent.md 2>&1 | head",
        "ls .ana/agents &>/dev/null",
        "git log --oneline -- .ana/agents/worker/agent.md 2>/dev/null | head",
        "sort .ana/agents/worker/agent.md | uniq -c",
        "find .ana/agents -name agent.md -print 2>/dev/null",
        "tree .ana/agents",
        # A name between backticks is Markdown, written into an item.
        "cat >> .ana/issues/0001-x.md <<'EOF'\n- R-6: the role (`.ana/agents/peer/agent.md`, step 7) names it.\nEOF",
        "echo 'see `/tmp/p/.ana/agents/peer/agent.md`' >> .ana/issues/0001-x.md",
    ]
    for command in reads:
        check(decision(root, "Bash", {"command": command}, agent) is None, f"harmless Bash refused: {command}")
        check(decision(root, "Bash", {"command": command}, mode="bypassPermissions") is None, f"harmless Bash refused in bypass: {command}")
    # date and git check-ignore are read-only, so lines that name a protected path pass with them.
    (root / ".ana" / "settings.json").write_text("{}\n")
    (root / ".ana" / "agents" / "peer" / "cursor.json").write_text("{}\n")
    lines = [
        'cat .ana/agents/peer/cursor.json; echo; date +%Y-%m-%d; ls .ana/agents/peer/; '
        'grep -o \'"finders"[^}]*}\' .ana/settings.json',
        f"cd {root}; git check-ignore -v .claude/rules/ana.md .claude/agents/worker.md "
        ".claude/skills/worker/SKILL.md; git ls-files .claude | head",
        "date +%Y-%m-%d; cat .ana/agents/peer/cursor.json 2>/dev/null | head -c 3000; echo; "
        "ls .ana/agents/peer/; cat .ana/settings.json",
    ]
    for command in lines:
        check(decision(root, "Bash", {"command": command}, agent) is None, f"read-only line refused: {command}")
        for word in ("date +%Y-%m-%d", "git check-ignore"):
            if word in command:
                written = command.replace(word, "touch")
                check(decision(root, "Bash", {"command": written}, agent) == "deny",
                      f"line with touch not denied: {written}")
    for command in ("date > .ana/agents/peer/agent.md",
                    "git check-ignore -v x; rm -r .ana/agents/peer"):
        check(decision(root, "Bash", {"command": command}, agent) == "deny",
              f"write beside date/check-ignore not denied: {command}")


def test_subagents(root: Path) -> None:
    """Ana agents and the project's own Claude, Codex and Cursor agents and skills are closed.
    Boundaries, rules, and a nested craft skill are not."""
    marker = "<!-- generated by the ana autopilot from .ana/agents/worker/agent.md; do not edit -->"
    (root / ".claude" / "agents").mkdir(parents=True, exist_ok=True)
    (root / ".codex" / "agents").mkdir(parents=True, exist_ok=True)
    (root / ".cursor" / "agents").mkdir(parents=True, exist_ok=True)
    (root / ".cursor" / "skills" / "local").mkdir(parents=True)
    (root / ".codex" / "skills" / "local").mkdir(parents=True)
    (root / ".claude" / "skills" / "local").mkdir(parents=True)
    (root / ".claude" / "agents" / "worker.md").write_text(f"---\nname: worker\n---\n\n{marker}\n")
    (root / ".codex" / "agents" / "worker.toml").write_text(f"# {marker}\nname = \"worker\"\n")
    (root / ".claude" / "agents" / "helper.md").write_text("---\nname: helper\n---\nthe project's own\n")
    (root / ".cursor" / "agents" / "helper.md").write_text("the project's own\n")
    (root / ".claude" / "skills" / "local" / "SKILL.md").write_text("project skill\n")
    (root / ".codex" / "skills" / "local" / "SKILL.md").write_text("project skill\n")
    (root / ".cursor" / "skills" / "local" / "SKILL.md").write_text("project skill\n")
    # A child checkout's engine folders count; a nested package's .claude does not.
    repo = root / "repo"
    (repo / ".git").mkdir()
    (repo / ".claude" / "skills" / "shipped").mkdir(parents=True)
    (repo / ".claude" / "skills" / "shipped" / "SKILL.md").write_text("shipped\n")
    agent, opted = {"ANA_AGENT": "worker"}, {"ANA_AGENT": "worker", "ANA_EDIT_CLAUDE_FOLDERS": "1"}
    protected = (
        ".claude/agents/worker.md", ".codex/agents/worker.toml", ".claude/agents/helper.md",
        ".cursor/agents/helper.md", ".claude/skills/local/SKILL.md", ".codex/skills/local/SKILL.md",
        ".cursor/skills/local/SKILL.md", "repo/.claude/skills/shipped/SKILL.md",
    )
    for path in protected:
        check(decision(root, "Edit", {"file_path": path}, agent) == "deny", f"autopilot edit of {path} not denied")
        check(decision(root, "Edit", {"file_path": path}, opted) == "deny", f"editClaudeFolders opened {path}")
        check(decision(root, "Edit", {"file_path": path}) == "ask", f"interactive edit of {path} not asked")
        check(decision(root, "Bash", {"command": f"echo x >> {path}"}, agent) == "deny", f"Bash write to {path} not denied")
        check(decision(root, "Bash", {"command": f"cat {path}"}, agent) is None, f"reading {path} refused")
    for path in (".ana/boundaries.md", ".claude/rules/ana.md", ".claude/rules/style.md", "src/app.ts"):
        check(decision(root, "Edit", {"file_path": path}, agent) is None, f"edit of {path} was denied")
        check(decision(root, "Bash", {"command": f"echo x >> {path}"}, agent) is None, f"Bash edit of {path} was denied")
    craft = "repo/craft/.claude/skills/edit/SKILL.md"
    check(decision(root, "Edit", {"file_path": craft}, agent) is None, "a nested craft skill was denied")
    check(decision(root, "Edit", {"file_path": craft}, opted) == "allow", "opted-in agent not allowed its craft skill")


def test_linked_worktrees(root: Path) -> None:
    checkout = root / "repo"
    sibling = root.with_name(root.name + "-wt") / "linked checkout"
    nested = root / "checkouts" / "nested"
    unrelated = sibling.with_name("unrelated checkout")
    subprocess.run(["git", "init", "-q", str(checkout)], check=True)
    subprocess.run(["git", "-C", str(checkout), "-c", "user.name=Fixture", "-c",
                    "user.email=fixture@example.com", "commit", "-qm", "initial",
                    "--allow-empty", "--no-gpg-sign", "--no-verify"], check=True)
    for worktree in (sibling, nested):
        subprocess.run(["git", "-C", str(checkout), "worktree", "add", "-q", "--detach",
                        str(worktree)], check=True)
    subprocess.run(["git", "init", "-q", str(unrelated)], check=True)
    agent = {"ANA_AGENT": "worker", "ANA_EDIT_CLAUDE_FOLDERS": "1"}
    for base in (sibling, nested, root / "repo-wt" / "legacy"):
        for tail in (".claude/skills/peer/SKILL.md", ".claude/agents/peer.md"):
            path = os.path.relpath(base / tail, root)
            check(decision(root, "Edit", {"file_path": path}, agent) == "deny",
                  f"worktree Edit not denied: {path}")
            for target in (f"'{path}'", f'"{base / tail}"'):
                check(decision(root, "Bash", {"command": f"echo x >>{target}"}, agent) == "deny",
                      f"worktree Bash write not denied: {target}")
            if " " not in path:
                check(decision(root, "Bash", {"command": f"echo x >>{path}"}, agent) == "deny",
                      f"unquoted worktree Bash write not denied: {path}")
    for path, expected in (
        (os.path.relpath(unrelated / ".claude/skills/peer/SKILL.md", root), None),
        (os.path.relpath(unrelated / ".claude/agents/peer.md", root), None),
        ("repo/craft/.claude/skills/edit/SKILL.md", "allow"),
    ):
        check(decision(root, "Edit", {"file_path": path}, agent) == expected,
              f"unexpected Edit verdict for {path}")
        check(decision(root, "Bash", {"command": f"echo x >> '{path}'"}, agent) is None,
              f"unexpected Bash denial for {path}")


def test_hook_output(root: Path) -> None:
    """The script end to end: PreToolUse answers with a permissionDecision, PermissionRequest with a decision."""
    # Drop the ana keys a caller may carry (an autopilot run sets ANA_ROOT, which the guard reads before
    # CLAUDE_PROJECT_DIR), so the hook judges this test's root, not the caller's project.
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("ANA_")}
    env = {**inherited, "ANA_AGENT": "worker", "ANA_EDIT_CLAUDE_FOLDERS": "1", "CLAUDE_PROJECT_DIR": str(root)}

    def run(event: dict) -> dict | None:
        out = subprocess.run([sys.executable, str(GUARD_PATH)], input=json.dumps(event), capture_output=True, text=True, env=env)
        check(out.returncode == 0, f"guard exited {out.returncode}: {out.stderr}")
        return json.loads(out.stdout) if out.stdout.strip() else None

    base = {"cwd": str(root), "permission_mode": "default"}
    got = run({**base, "hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": ".ana/agents/peer/agent.md"}})
    check(got and got["hookSpecificOutput"]["permissionDecision"] == "deny", f"PreToolUse deny not emitted: {got}")
    got = run({**base, "hook_event_name": "PermissionRequest", "tool_name": "Edit", "tool_input": {"file_path": "repo/craft/.claude/skills/edit/SKILL.md"}})
    check(got and got["hookSpecificOutput"]["decision"] == {"behavior": "allow"}, f"PermissionRequest allow not emitted: {got}")
    got = run({**base, "hook_event_name": "PreToolUse", "tool_name": "Edit", "tool_input": {"file_path": "src/app.ts"}})
    check(got is None, f"ordinary edit got an answer: {got}")
    broken = subprocess.run([sys.executable, str(GUARD_PATH)], input="not json", capture_output=True, text=True, env=env)
    check(broken.returncode == 0 and not broken.stdout.strip(), "a broken event blocked the session instead of staying silent")


def test_registered() -> None:
    hooks = json.loads(HOOKS_JSON.read_text())["hooks"]
    for event in ("PreToolUse", "PermissionRequest"):
        commands = [h["command"] for entry in hooks.get(event, []) for h in entry["hooks"]]
        check(any("agent-guard" in c for c in commands), f"agent-guard not registered for {event}")
    agy = json.loads(AGY_HOOKS.read_text())["agent-guard"]["PreToolUse"]
    commands = [h["command"] for entry in agy for h in entry["hooks"]]
    check(any("__GUARD__" in c for c in commands), f"agy plugin hook not registered: {agy}")
    check("write_file" in agy[0]["matcher"] and "run_command" in agy[0]["matcher"],
          f"agy hook matcher misses tools: {agy[0].get('matcher')}")
    cursor = json.loads(CURSOR_HOOKS.read_text())["hooks"]["preToolUse"]
    guard_entry = next((e for e in cursor if "agent-guard-cursor" in str(e.get("command", ""))), None)
    check(guard_entry is not None, f"cursor guard preToolUse entry missing: {cursor}")
    if guard_entry is not None:
        check(guard_entry.get("failClosed") is True, f"cursor guard entry is not failClosed: {guard_entry}")
        check("${CURSOR_PLUGIN_ROOT}" in guard_entry.get("command", ""),
              f"cursor guard command is not rooted at the plugin dir: {guard_entry}")
        matcher = guard_entry.get("matcher", "")
        for tool in ("Shell", "Write", "Delete", "Edit", "MultiEdit", "NotebookEdit"):
            check(bool(re.search(matcher, tool)), f"cursor guard matcher misses {tool}: {matcher}")
    manifest = json.loads(CURSOR_MANIFEST.read_text())
    check(manifest.get("hooks") == "hooks/hooks.json", f"cursor guard manifest hooks wrong: {manifest}")
    check(manifest.get("name") == "cursor-guard", f"cursor guard manifest name wrong: {manifest}")


def _agy_env(env: dict) -> dict:
    base = {k: v for k, v in os.environ.items() if not k.startswith("ANA_") and k != "CLAUDE_PROJECT_DIR"}
    return {**base, **env}


def agy_verdict(payload: dict, env: dict) -> dict | None:
    out = subprocess.run([sys.executable, str(AGY_ADAPTER)], input=json.dumps(payload),
                         capture_output=True, text=True, env=_agy_env(env))
    check(out.returncode == 0, f"agy adapter exited {out.returncode}: {out.stderr}")
    return json.loads(out.stdout) if out.stdout.strip() else None


def agy_payload(root: Path, name: str, args: dict) -> dict:
    return {"hookEventName": "PreToolUse", "cwd": str(root),
            "toolCall": {"id": "call-1", "name": name, "args": args}}


def test_agy_adapter(root: Path) -> None:
    """Antigravity PreToolUse payloads get agent-guard's deny inside a run and stay silent otherwise."""
    edit_calls = [
        ("write_file", {"Path": ".ana/agents/worker/agent.md", "Content": "x"}),
        ("edit_file", {"Path": ".ana/agents/worker/agent.md", "Target": "a", "Replacement": "b"}),
        ("write_to_file", {"TargetFile": ".ana/agents/worker/agent.md", "CodeContent": "x"}),
        ("replace_file_content", {"TargetFile": ".ana/agents/worker/agent.md", "ReplacementContent": "b"}),
        ("multi_replace_file_content", {"TargetFile": ".ana/agents/worker/agent.md", "ReplacementChunks": []}),
        ("notebook_edit", {"FilePath": ".ana/agents/worker/agent.md"}),
        ("notebook_edit", {"NotebookPath": ".ana/agents/worker/agent.md"}),
        ("edit_file", {"Path": ".claude/skills/x/SKILL.md", "Target": "a", "Replacement": "b"}),
        ("edit_file", {"Path": "agent-layer/skills/x/SKILL.md", "Target": "a", "Replacement": "b"}),
    ]
    command_calls = [
        "ana agent set worker engine=claude",
        "autopilot agent install x",
        "sed -i '' s/a/b/ .ana/agents/worker/agent.md",
    ]
    prefix = "ana rule: an autopilot agent may not change"
    for name, args in edit_calls:
        payload = agy_payload(root, name, args)
        got = agy_verdict(payload, {"ANA_AGENT": "worker"})
        check(got is not None and got.get("decision") == "deny" and str(got.get("reason", "")).startswith(prefix),
              f"agy {name} edit not denied: {got}")
        got = agy_verdict(payload, {})
        check(got is None or got.get("decision") not in ("deny", "ask"),
              f"agy {name} edit refused outside a run: {got}")
    for command in command_calls:
        payload = agy_payload(root, "run_command", {"CommandLine": command})
        got = agy_verdict(payload, {"ANA_AGENT": "worker"})
        check(got is not None and got.get("decision") == "deny" and str(got.get("reason", "")).startswith(prefix),
              f"agy run_command not denied: {command}: {got}")
        got = agy_verdict(payload, {})
        check(got is None or got.get("decision") not in ("deny", "ask"),
              f"agy run_command refused outside a run: {command}: {got}")
    allowed = [
        agy_payload(root, "run_command", {"CommandLine": "cat .ana/agents/worker/agent.md"}),
        agy_payload(root, "edit_file", {"Path": ".ana/agents/worker/notes.md", "Target": "a", "Replacement": "b"}),
        agy_payload(root, "run_command", {"CommandLine": "ana issue list"}),
    ]
    for payload in allowed:
        got = agy_verdict(payload, {"ANA_AGENT": "worker"})
        check(got is None or got.get("decision") != "deny", f"agy harmless call denied: {payload}: {got}")
    broken = subprocess.run([sys.executable, str(AGY_ADAPTER)], input="not json", capture_output=True, text=True,
                            env=_agy_env({"ANA_AGENT": "worker"}))
    check(broken.returncode == 0 and not broken.stdout.strip(), "a broken agy payload blocked the call")


def _cursor_env(env: dict) -> dict:
    base = {k: v for k, v in os.environ.items() if not k.startswith("ANA_") and k != "CLAUDE_PROJECT_DIR"}
    return {**base, **env}


def cursor_verdict(payload: dict, env: dict) -> dict | None:
    out = subprocess.run([sys.executable, str(CURSOR_ADAPTER)], input=json.dumps(payload),
                         capture_output=True, text=True, env=_cursor_env(env))
    check(out.returncode == 0, f"cursor adapter exited {out.returncode}: {out.stderr}")
    # The hook is failClosed: Cursor refuses a call whose hook prints nothing, so every answer is one JSON object.
    check(bool(out.stdout.strip()), f"cursor adapter printed nothing (Cursor would refuse the call): {payload}")
    if not out.stdout.strip():
        return None
    got = json.loads(out.stdout)
    check(isinstance(got, dict), f"cursor adapter answer is not a JSON object: {out.stdout}")
    return got


def cursor_payload(root: Path, tool_name: str, tool_input: dict, cwd: Path | None = None) -> dict:
    return {"hook_event_name": "preToolUse", "cwd": str(cwd or root),
            "tool_name": tool_name, "tool_input": tool_input}


def test_cursor_adapter(root: Path) -> None:
    """Cursor preToolUse payloads get agent-guard's deny inside a run and stay silent otherwise."""
    denied = [
        cursor_payload(root, "Write", {"file_path": ".ana/agents/worker/agent.md", "content": "x"}),
        cursor_payload(root, "Write", {"path": ".claude/skills/x/SKILL.md", "content": "x"}),
        cursor_payload(root, "Write", {"file_path": "agent-layer/skills/x/SKILL.md", "content": "x"}),
        cursor_payload(root, "Edit", {"file_path": ".ana/agents/worker/agent.md", "old_string": "a", "new_string": "b"}),
        cursor_payload(root, "Delete", {"file_path": ".ana/agents/worker/agent.md"}),
        cursor_payload(root, "Shell", {"command": "ana agent set worker engine=claude", "working_directory": str(root)}),
        cursor_payload(root, "Shell", {"command": "autopilot agent install x", "cwd": str(root)}),
        cursor_payload(root, "Shell", {"command": "sed -i '' s/a/b/ .ana/agents/worker/agent.md",
                                       "working_directory": str(root)}),
    ]
    prefix = "ana rule: an autopilot agent may not change"
    for payload in denied:
        got = cursor_verdict(payload, {"ANA_AGENT": "worker"})
        check(got is not None and got.get("permission") == "deny"
              and str(got.get("agent_message", "")).startswith(prefix),
              f"cursor {payload['tool_name']} not denied: {payload}: {got}")
        got = cursor_verdict(payload, {})
        check(got is None or got.get("permission") not in ("deny", "ask"),
              f"cursor {payload['tool_name']} refused outside a run: {payload}: {got}")
    # A relative path is resolved against the payload cwd, and against Shell's working_directory.
    relative = cursor_payload(root, "Shell", {"command": "sed -i '' s/a/b/ .ana/agents/worker/agent.md"},
                              cwd=Path("/"))
    got = cursor_verdict(relative, {"ANA_AGENT": "worker"})
    check(got is not None and got.get("permission") == "deny", f"cursor Shell relative path not denied: {got}")
    relative = cursor_payload(root, "Shell", {"command": "sed -i '' s/a/b/ .ana/agents/worker/agent.md",
                                              "working_directory": str(root)}, cwd=Path("/"))
    got = cursor_verdict(relative, {"ANA_AGENT": "worker"})
    check(got is not None and got.get("permission") == "deny",
          f"cursor Shell working_directory relative path not denied: {got}")
    relative = cursor_payload(root, "Write", {"file_path": ".ana/agents/worker/notes.md"}, cwd=Path("/"))
    got = cursor_verdict(relative, {"ANA_AGENT": "worker"})
    check(got is None or got.get("permission") != "deny", f"cursor harmless relative Write denied: {got}")
    allowed = [
        cursor_payload(root, "Shell", {"command": "cat .ana/agents/worker/agent.md", "cwd": str(root)}),
        cursor_payload(root, "Write", {"file_path": ".ana/agents/worker/notes.md", "content": "x"}),
        cursor_payload(root, "Shell", {"command": "ana issue list", "cwd": str(root)}),
    ]
    for payload in allowed:
        got = cursor_verdict(payload, {"ANA_AGENT": "worker"})
        check(got is None or got.get("permission") != "deny", f"cursor harmless call denied: {payload}: {got}")
    for payload in allowed + denied:
        got = cursor_verdict(payload, {})
        check(got == {}, f"cursor adapter gave a verdict outside a run: {payload}: {got}")
    # Cursor's own shapes: Write/Delete carry only file_path plus workspace_roots; Shell's cwd may be empty.
    target = ".ana/agents/worker/agent.md"
    for payload in (
        {"hook_event_name": "preToolUse", "workspace_roots": [str(root)], "tool_name": "Write",
         "tool_input": {"file_path": target, "content": "x"}},
        {"hook_event_name": "preToolUse", "workspace_roots": [str(root)], "tool_name": "Delete",
         "tool_input": {"file_path": str(root / target)}},
        {"hook_event_name": "preToolUse", "cwd": "", "workspace_roots": [str(root)], "tool_name": "Shell",
         "tool_input": {"command": f"sed -i '' s/a/b/ {target}", "cwd": ""}},
    ):
        got = cursor_verdict(payload, {"ANA_AGENT": "worker"})
        check(got is not None and got.get("permission") == "deny", f"cursor-shaped payload not denied: {payload}: {got}")
    got = cursor_verdict({"hook_event_name": "preToolUse", "cwd": "", "workspace_roots": [str(root)],
                          "tool_name": "Shell", "tool_input": {"command": "ls", "cwd": ""}}, {"ANA_AGENT": "worker"})
    check(got == {}, f"cursor harmless Shell with empty cwd got a verdict: {got}")
    # A tool the guard does not look at, inside a run, is answered with no verdict (not silence).
    got = cursor_verdict(cursor_payload(root, "Read", {"file_path": target}), {"ANA_AGENT": "worker"})
    check(got == {}, f"cursor Read got a verdict: {got}")
    # A payload the guard cannot read is refused inside a run, and left alone outside one.
    for raw, env, want in (("not json", {"ANA_AGENT": "worker"}, "deny"), ("[1]", {"ANA_AGENT": "worker"}, "deny"),
                           ("not json", {}, None)):
        broken = subprocess.run([sys.executable, str(CURSOR_ADAPTER)], input=raw, capture_output=True, text=True,
                                env=_cursor_env(env))
        got = json.loads(broken.stdout) if broken.stdout.strip() else None
        check(broken.returncode == 0 and isinstance(got, dict) and got.get("permission") == want,
              f"cursor adapter on unreadable payload {raw!r} env={env}: {broken.stdout!r} {broken.stderr}")
    # An adapter that cannot load agent-guard refuses every call it would check.
    with tempfile.TemporaryDirectory() as t:
        lone = Path(t) / "plugins" / "cursor-guard" / "hooks" / "agent-guard-cursor"
        lone.parent.mkdir(parents=True)
        lone.write_text(CURSOR_ADAPTER.read_text())
        out = subprocess.run([sys.executable, str(lone)], input=json.dumps(allowed[0]), capture_output=True, text=True,
                             env=_cursor_env({"ANA_AGENT": "worker"}))
        got = json.loads(out.stdout) if out.stdout.strip() else None
        check(isinstance(got, dict) and got.get("permission") == "deny",
              f"cursor adapter without agent-guard did not refuse: {out.stdout!r} {out.stderr}")
    # The command Cursor runs from hooks.json, with ${CURSOR_PLUGIN_ROOT} expanded from its env.
    entries = json.loads(CURSOR_HOOKS.read_text())["hooks"]["preToolUse"]
    command = next(e["command"] for e in entries if "agent-guard-cursor" in e["command"])
    hook_env = {**_cursor_env({"ANA_AGENT": "worker"}), "CURSOR_PLUGIN_ROOT": str(CURSOR_ADAPTER.parents[1])}
    out = subprocess.run(command, shell=True, input=json.dumps(denied[0]), capture_output=True, text=True, env=hook_env)
    got = json.loads(out.stdout) if out.stdout.strip() else None
    check(got is not None and got.get("permission") == "deny",
          f"cursor hooks.json command did not deny: {out.stderr} {got}")


def grok_verdict(payload: dict | str, env: dict, adapter: Path = GROK_ADAPTER) -> dict | None:
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    out = subprocess.run([sys.executable, str(adapter)], input=raw, capture_output=True, text=True,
                         env=_cursor_env(env))
    check(out.returncode == 0, f"grok adapter exited {out.returncode}: {out.stderr}")
    # The hook is failClosed: every answer is one JSON object Grok can read.
    check(bool(out.stdout.strip()), f"grok adapter printed nothing: {payload}")
    if not out.stdout.strip():
        return None
    got = json.loads(out.stdout)
    check(isinstance(got, dict), f"grok adapter answer is not a JSON object: {out.stdout}")
    return got


def grok_payload(root: Path, tool_name: str, tool_input: dict, cwd: Path | None = None, **extra) -> dict:
    """The shape Grok's agent host 2.0.25 sent on 2026-12-26: Claude names plus camelCase copies."""
    here = str(cwd or root)
    return {"hook_event_name": "PreToolUse", "hookEventName": "pre_tool_use", "cwd": here, "workspaceRoot": here,
            "tool_name": tool_name, "toolName": tool_name, "tool_input": tool_input, "toolInput": tool_input, **extra}


def _grok_denies(got: dict | None) -> bool:
    prefix = "ana rule: an autopilot agent may not change"
    nested = (got or {}).get("hookSpecificOutput") or {}
    return (got is not None and got.get("permission") == "deny"
            and str(got.get("agent_message", "")).startswith(prefix)
            and nested.get("permissionDecision") == "deny" and nested.get("hookEventName") == "PreToolUse"
            and str(nested.get("permissionDecisionReason", "")).startswith(prefix))


def test_grok_adapter(root: Path) -> None:
    """Grok PreToolUse payloads get agent-guard's deny inside a run, in both reply forms, and nothing outside one."""
    target = ".ana/agents/worker/agent.md"
    denied = [
        grok_payload(root, "run_terminal_command", {"command": "ana agent set worker engine=claude",
                                                    "description": "x"}),
        grok_payload(root, "run_terminal_command", {"command": f"sed -i '' s/a/b/ {target}"}),
        grok_payload(root, "write", {"file_path": str(root / target), "content": "x"},
                     resolvedPath=str(root / target)),
        grok_payload(root, "search_replace", {"file_path": target, "old_string": "a", "new_string": "b"}),
        grok_payload(root, "hashline_edit", {"file_path": str(root / ".claude/skills/x/SKILL.md")}),
        # A write with only resolvedPath, and the Cursor-preset names.
        grok_payload(root, "write", {"content": "x"}, resolvedPath=str(root / target)),
        grok_payload(root, "Shell", {"command": f"rm {target}"}),
        grok_payload(root, "StrReplace", {"path": target, "old_string": "a", "new_string": "b"}),
        grok_payload(root, "Delete", {"path": target}),
        grok_payload(root, "EditNotebook", {"target_notebook": target}),
        # A tool name the adapter does not know, naming a protected file, is checked as an edit.
        grok_payload(root, "future_write_tool", {"file_path": target}),
    ]
    for payload in denied:
        got = grok_verdict(payload, {"ANA_AGENT": "worker"})
        check(_grok_denies(got), f"grok {payload['tool_name']} not denied: {payload}: {got}")
        got = grok_verdict(payload, {})
        check(got == {}, f"grok {payload['tool_name']} got a verdict outside a run: {payload}: {got}")
    # A relative path is resolved against the payload cwd.
    got = grok_verdict(grok_payload(root, "search_replace", {"file_path": target}), {"ANA_AGENT": "worker"})
    check(_grok_denies(got), f"grok relative search_replace not denied: {got}")
    got = grok_verdict(grok_payload(root, "search_replace", {"file_path": ".ana/agents/worker/notes.md"}, cwd=Path("/")),
                       {"ANA_AGENT": "worker"})
    check(got == {}, f"grok harmless relative search_replace got a verdict: {got}")
    allowed = [
        grok_payload(root, "run_terminal_command", {"command": f"cat {target}"}),
        grok_payload(root, "run_terminal_command", {"command": "ana issue list"}),
        grok_payload(root, "write", {"file_path": ".ana/agents/worker/notes.md", "content": "x"}),
        grok_payload(root, "search_replace", {"file_path": "notes.txt", "old_string": "a", "new_string": "b"}),
        # Read-only tools on a protected file need no verdict.
        grok_payload(root, "read_file", {"file_path": target}, resolvedPath=str(root / target)),
        grok_payload(root, "grep", {"pattern": "x", "path": target}),
        grok_payload(root, "list_dir", {"path": ".ana/agents"}),
        # A tool with no path and no command, such as a subagent spawn.
        grok_payload(root, "spawn_subagent", {"prompt": "edit .ana/agents/worker/agent.md"}),
    ]
    for payload in allowed:
        got = grok_verdict(payload, {"ANA_AGENT": "worker"})
        check(got == {}, f"grok harmless call got a verdict: {payload}: {got}")
    # Other events are left alone.
    got = grok_verdict({"hook_event_name": "PostToolUse", "tool_name": "write",
                        "tool_input": {"file_path": str(root / target)}}, {"ANA_AGENT": "worker"})
    check(got == {}, f"grok PostToolUse got a verdict: {got}")
    # Only camelCase fields, as Grok's own event names spell them.
    got = grok_verdict({"hookEventName": "pre_tool_use", "cwd": str(root), "toolName": "write",
                        "toolInput": {"file_path": target}}, {"ANA_AGENT": "worker"})
    check(_grok_denies(got), f"grok camelCase-only payload not denied: {got}")
    # A payload the guard cannot read is refused inside a run, and left alone outside one.
    for raw, env, want in (("not json", {"ANA_AGENT": "worker"}, "deny"), ("[1]", {"ANA_AGENT": "worker"}, "deny"),
                           ("not json", {}, None)):
        got = grok_verdict(raw, env)
        check(isinstance(got, dict) and got.get("permission") == want,
              f"grok adapter on unreadable payload {raw!r} env={env}: {got}")
    # An adapter that cannot load agent-guard refuses every call it would check.
    with tempfile.TemporaryDirectory() as t:
        lone = Path(t) / "plugins" / "grok-guard" / "hooks" / "agent-guard-grok"
        lone.parent.mkdir(parents=True)
        lone.write_text(GROK_ADAPTER.read_text())
        got = grok_verdict(allowed[0], {"ANA_AGENT": "worker"}, adapter=lone)
        check(isinstance(got, dict) and got.get("permission") == "deny",
              f"grok adapter without agent-guard did not refuse: {got}")
    # hooks.json is Grok's format: a PreToolUse group with no matcher and one failClosed command handler,
    # and the command Grok runs, with ${GROK_PLUGIN_ROOT} expanded from its env, denies.
    groups = json.loads(GROK_HOOKS.read_text())["hooks"]["PreToolUse"]
    check(len(groups) == 1 and not groups[0].get("matcher"), f"grok PreToolUse group wrong: {groups}")
    handlers = groups[0].get("hooks") or []
    check(len(handlers) == 1 and handlers[0].get("type") == "command" and handlers[0].get("failClosed") is True
          and "${GROK_PLUGIN_ROOT}" in handlers[0].get("command", ""), f"grok handler wrong: {handlers}")
    manifest = json.loads(GROK_MANIFEST.read_text())
    check(manifest.get("name") == "grok-guard" and manifest.get("hooks") == "hooks/hooks.json",
          f"grok guard manifest wrong: {manifest}")
    hook_env = {**_cursor_env({"ANA_AGENT": "worker"}), "GROK_PLUGIN_ROOT": str(GROK_ADAPTER.parents[1])}
    out = subprocess.run(handlers[0]["command"], shell=True, input=json.dumps(denied[2]), capture_output=True,
                         text=True, env=hook_env)
    got = json.loads(out.stdout) if out.stdout.strip() else None
    check(_grok_denies(got), f"grok hooks.json command did not deny: {out.stderr} {got}")


def test_guard_wiring(root: Path) -> None:
    """A run may not edit or shell-write the Antigravity agent-guard wiring installed in ~/.gemini/config."""
    with tempfile.TemporaryDirectory() as t:
        home = Path(t).resolve()
        wiring = home / ".gemini" / "config" / "plugins" / "agent-guard" / "hooks.json"
        wiring.parent.mkdir(parents=True)
        wiring.write_text("{}\n")
        config = home / ".gemini" / "config" / "config.json"
        config.write_text("{}\n")
        agent = {"ANA_AGENT": "worker", "HOME": str(home)}
        for path in (str(wiring), "~/.gemini/config/plugins/agent-guard/hooks.json", str(config),
                     "~/.gemini/config/config.json"):
            check(decision(root, "Edit", {"file_path": path}, agent) == "deny", f"wiring edit not denied: {path}")
            check(decision(root, "Write", {"file_path": path}, agent) == "deny", f"wiring write not denied: {path}")
            check(decision(root, "Bash", {"command": f"echo x >> {path}"}, agent) == "deny",
                  f"wiring Bash write not denied: {path}")
            check(decision(root, "Bash", {"command": f"rm -f {path}"}, agent) == "deny",
                  f"wiring Bash removal not denied: {path}")
        config_dir = home / ".gemini" / "config"
        for command in (
            f"cd {config_dir} && echo x > config.json",
            f"cd {config_dir / 'plugins'} && rm -rf agent-guard",
            f"echo x > {home}/.gemini//config/plugins/agent-guard/hooks.json",
            f"cd {home}/.gemini && echo x > config/config.json",
            f"cd {home}/.gemini && echo x > config/plugins/agent-guard/hooks.json",
            f"cd {home}/.gemini; cd config; rm -rf plugins/agent-guard",
            f"cd {home}/.gemini && cd config && echo x > config.json",
        ):
            check(decision(root, "Bash", {"command": command}, agent) == "deny",
                  f"wiring Bash write not denied: {command}")
        event = {"hook_event_name": "PreToolUse", "tool_name": "Bash",
                 "tool_input": {"command": "echo x > config.json"}, "cwd": str(config_dir)}
        verdict = guard.decide(event, {"ANA_AGENT": "worker", "HOME": str(home)})
        check(verdict is not None and verdict[0] == "deny", "cwd-relative wiring write was not denied")
        check(decision(root, "Bash", {"command": "agy plugin disable agent-guard"}, agent) == "deny",
              "disabling the agy guard plugin was not denied")
        check(decision(root, "Bash", {"command": f"cat {wiring}"}, agent) is None, "reading the wiring was denied")
        check(decision(root, "Edit", {"file_path": str(wiring)}, {"HOME": str(home)}) == "ask",
              "interactive wiring edit was not asked")
        # The agy adapter maps run_command to a Bash decision, so it refuses a wiring write too.
        got = agy_verdict(agy_payload(root, "run_command", {"CommandLine": f"echo x >> {wiring}"}), agent)
        check(got is not None and got.get("decision") == "deny", f"agy run_command wiring write not denied: {got}")


def test_reason_says_whom_it_binds(root: Path) -> None:
    """The refusal is for autopilot runs. A prompt in any other session says so, and names what matched."""
    def reason(tool: str, tool_input: dict, env: dict | None = None) -> str:
        event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input,
                 "cwd": str(root), "permission_mode": "auto"}
        verdict = guard.decide(event, {"CLAUDE_PROJECT_DIR": str(root), "HOME": str(root), **(env or {})})
        return verdict[1] if verdict else ""

    run = {"ANA_AGENT": "worker"}
    agent_edit = ("Edit", {"file_path": ".ana/agents/peer/agent.md"})
    agent_bash = ("Bash", {"command": "sed -i '' s/a/b/ .ana/agents/peer/agent.md"})
    # The shape Tiago was asked about on 2026-12-29: a loop that only reads, naming a folder under ~/.gemini.
    wiring_bash = ("Bash", {"command": 'for d in ~/.claude/skills ~/.gemini/config/skills; do echo "$(find -L $d)"; done'})
    for call in (agent_edit, agent_bash, wiring_bash):
        asked, denied = reason(*call), reason(*call, run)
        check("not an autopilot run" in asked, f"the prompt does not say the session is not a run: {asked}")
        check("autopilot agent may not" not in asked, f"the prompt states the autopilot rule as this session's: {asked}")
        check(denied.startswith("ana rule: an autopilot agent may not change"), f"a run's refusal lost its rule: {denied}")
    for text in (reason(*wiring_bash), reason(*wiring_bash, run)):
        check("~/.gemini" in text and "ana skills" not in text, f"a ~/.gemini match is blamed on another rule: {text}")
    for text in (reason(*agent_edit), reason(*agent_bash)):
        check("ana skills" in text and "~/.gemini" not in text, f"an agent match is blamed on another rule: {text}")
    check("only reads" in reason(*wiring_bash), "a Bash prompt does not say the command may only read")
    check("only reads" not in reason(*agent_edit), "an edit prompt talks about reading")


LIST = "guard-read-only.json"
GLOBAL_LIST = ROOT / LIST


def write_list(path: Path, scope: str, *entries: dict) -> None:
    path.write_text(json.dumps({"version": 1, "scope": scope, "commands": list(entries)}))


def listed(command: str, *options: str) -> dict:
    return {"command": command, "options": list(options), "source": "tool.py, cmd: prints"}


def test_listed_commands(root: Path) -> None:
    """A command in the shipped list clears a line that names a protected path, given only its listed options."""
    agent = {"ANA_AGENT": "worker"}
    cat = "cat .ana/agents/peer/agent.md"
    skill = "grep -n foo .claude/skills/peer/SKILL.md"
    for command in (
        f"dev-env status; {cat}",
        f"/Users/tjdsneto/projects/tjdsneto-setup/bin/dev-env status; {cat}",
        f"~/projects/tjdsneto-setup/bin/dev-env status --json 2>/dev/null; {cat}",
        f"ana error list --json && {skill}",
        f"ana error list --all --json --dir /tmp/x 2>&1 | head -40; {cat}",
        f"ana error list --dir '/tmp/a b'; {cat}",
        f"dev-env status | grep am-videos; {cat}",
        f"{cat}; dev-env status; ana error list",
        f"X=1; dev-env status; {cat}",
        # The same for a line that names the guard's list or the Antigravity wiring.
        f"dev-env status; cat .ana/{LIST}",
        "dev-env status; cat ~/.gemini/config/config.json",
    ):
        check(decision(root, "Bash", {"command": command}, agent) is None, f"line with a listed command refused: {command}")
        check(decision(root, "Bash", {"command": command}) is None, f"line with a listed command asked: {command}")
    for command in (
        f"ana error add --slug x --class stop --signature s --steps t; {cat}",
        f"ana error approve x; {cat}",
        f"ana issue take 0640; {cat}",
        f"dev-env claim /tmp/x --who me; {cat}",
        f"dev-env; {cat}",
        f"ana error; {cat}",
        # An option, an argument or a word the entry does not list.
        f"dev-env status --nope; {cat}",
        f"dev-env status /tmp/x; {cat}",
        f"dev-env status --json=x; {cat}",
        f"dev-env --json status; {cat}",
        f"ana --dir /tmp/x error list; {cat}",
        f"ana error list --dir; {cat}",
        f"ana error list --dir --json; {cat}",
        f"ana error list extra; {cat}",
        # A value or a word the shell may turn into more words, an unlisted option among them.
        f"X='/tmp --nope'; ana error list --dir $X; {cat}",
        f"ana error list --dir {{/tmp,--nope}}; {cat}",
        f"ana error list --dir /tmp/*; {cat}",
        f"ana error {{list,add}}; {cat}",
        # A variable set in front of the command can change what runs.
        f"PYTHONPATH=/tmp/x ana error list; {cat}",
        f"PATH=/tmp/x dev-env status; {cat}",
        f"PATH=/tmp/dev-env status; {cat}",
        f"PATH+=/dev-env status; {cat}",
        # The whole line still has to read: a listed command clears only itself.
        "dev-env status > .ana/agents/peer/agent.md",
        "dev-env status >> .claude/skills/peer/SKILL.md",
        "dev-env status | tee .ana/agents/peer/agent.md",
        "ana error list $(rm .ana/agents/peer/agent.md)",
        "ana error list --dir `rm .ana/agents/peer/agent.md`",
        "dev-env status; rm .ana/agents/peer/agent.md",
        "dev-env status && cd .ana/agents/peer && vim agent.md",
        "dev-env status\nrm -r .ana/agents/peer",
        "dev-env status & rm -r .ana/agents/peer",
        "xargs dev-env status < .ana/agents/peer/agent.md",
        "env dev-env status .ana/agents/peer/agent.md",
        "sh -c 'dev-env status' .ana/agents/peer/agent.md",
        "dev-env status; ana agent set worker enabled false",
    ):
        check(decision(root, "Bash", {"command": command}, agent) == "deny", f"line not denied: {command}")
        check(decision(root, "Bash", {"command": command}) == "ask", f"line not asked: {command}")


def test_project_list(root: Path) -> None:
    """A project's entry holds in that project only, and replaces the global one with the same command."""
    agent = {"ANA_AGENT": "worker"}
    cat = "cat .ana/agents/peer/agent.md"
    mine = root / ".ana" / LIST

    def verdict(command: str, where: Path = root, **env: str) -> str | None:
        return decision(where, "Bash", {"command": f"{command}; {cat}"}, {**agent, **env})

    with tempfile.TemporaryDirectory() as t:
        other = Path(t).resolve() / "other"
        (other / ".ana").mkdir(parents=True)
        check(verdict("tool show") == "deny", "an unlisted command passed")
        write_list(mine, "project", listed("tool show", "--long"), {"command": "tool bare", "source": "tool.py"})
        for command in ("tool show", "tool show --long", "tool bare", "dev-env status --json", "ana error list"):
            check(verdict(command) is None, f"refused in the project whose list, or the global one, has it: {command}")
        check(verdict("tool bare --long") == "deny", "an entry with no options took one")
        check(verdict("tool show", other) == "deny", "a project's entry passed in another project")
        check(verdict("dev-env status", other) is None, "the global entry did not pass in a project with no list")
        # The project is the one the run or session belongs to, not the folder the command runs in.
        check(verdict("tool show", other, ANA_ROOT=str(root)) is None, "ANA_ROOT's list was not read")
        check(verdict("tool show", root, ANA_ROOT=str(other)) == "deny", "the list of the current folder was read")
        # Replaced, not merged: the project's narrower entry takes the global options away.
        write_list(mine, "project", listed("dev-env status", "--table"))
        check(verdict("dev-env status --table") is None, "the project's entry did not replace the global one")
        check(verdict("dev-env status --json") == "deny", "the global entry's options outlived the project's entry")
        check(verdict("ana error list --json") is None, "a global entry the project does not name was lost")
        # The first of two entries for one command counts.
        write_list(mine, "project", listed("tool show", "--a"), listed("tool show", "--b"))
        check(verdict("tool show --a") is None and verdict("tool show --b") == "deny", "a repeated entry was not read once")
        mine.unlink()


def test_broken_lists(root: Path) -> None:
    """Whatever either file holds, the guard still answers, a broken list adds nothing, and the other file counts.
    The script runs for real here: `main` lets a call through on an exception, which only its output shows."""
    good = listed("tool show")
    deep = "[" * 100_000 + "]" * 100_000

    def raw(text: str | bytes):
        return lambda path: path.write_bytes(text if isinstance(text, bytes) else text.encode())

    def store(**keys):
        return lambda path: path.write_text(json.dumps(
            {"version": 1, "scope": "global" if "agent-layer" in path.parts else "project", "commands": [good], **keys}))

    def unreadable(path: Path) -> None:
        store()(path)
        path.chmod(0)

    def linked(path: Path) -> None:
        store()(path)
        path.rename(path.with_name("elsewhere.json"))
        path.symlink_to("elsewhere.json")

    broken = {
        "missing": lambda path: None,
        "unreadable": unreadable,
        "a folder": lambda path: path.mkdir(),
        "a pipe": lambda path: os.mkfifo(path),
        "a link": linked,
        "a dangling link": lambda path: path.symlink_to("nowhere.json"),
        "empty": raw(""),
        "not JSON": raw("{not json"),
        "bad UTF-8": raw(b'{"version": 1, "commands": ["\xff\xfe"]}'),
        "nested too deep": raw(deep),
        "nested too deep inside commands": raw('{"version": 1, "commands": ' + deep + "}"),
        "a number too long": raw('{"version": ' + "1" * 10_000 + "}"),
        "over the size limit": lambda path: path.write_text(json.dumps(
            {"version": 1, "scope": "global" if "agent-layer" in path.parts else "project", "commands": [good]}) + " " * 1_000_000),
        "a list": raw("[]"),
        "null": raw("null"),
        "a later version": store(version=2),
        "version true": store(version=True),
        "another scope": store(scope="both"),
        "scope a list": store(scope=[]),
        "commands missing": raw('{"version": 1, "scope": "project"}'),
        "commands an object": store(commands={"command": "tool show", "source": "x"}),
        "commands a string": store(commands="tool show"),
        "commands null": store(commands=None),
        "unsound entries": store(commands=[
            None, 1, "tool show", [], {}, {"command": None}, {"command": ["tool", "show"], "source": "x"},
            {"command": {}, "source": "x"}, {"command": "", "source": "x"}, {"command": "tool show"},
            {"command": "tool show", "source": " "}, {"command": "tool show", "source": 1},
            {"command": "tool show", "source": "x", "options": "--json"}, {"command": "tool show", "source": "x", "options": None},
            {"command": "tool show", "source": "x", "options": [["--json"]]}, {"command": "tool show", "source": "x", "option": []},
            {"command": "tool *", "source": "x"}, {"command": "tool $X", "source": "x"}, {"command": "\ud800", "source": "x"},
        ]),
    }
    inherited = {k: v for k, v in os.environ.items() if not k.startswith("ANA_") and k != "CLAUDE_PROJECT_DIR"}
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t).resolve()
        for i, (what, spoil) in enumerate(broken.items()):
            for scope in ("global", "project"):
                # A copy of the hook in its own agent-layer, so its global list can be broken too.
                layer, proj = tmp / f"{i}-{scope}" / "agent-layer", tmp / f"{i}-{scope}" / "proj"
                hooks = layer / "plugins" / "claude" / "hooks"
                shutil.copytree(GUARD_PATH.parent, hooks, ignore=shutil.ignore_patterns("__pycache__"))
                (proj / ".ana" / "agents" / "peer").mkdir(parents=True)
                files = {"global": layer / LIST, "project": proj / ".ana" / LIST}
                spoil(files[scope])
                other = "project" if scope == "global" else "global"
                write_list(files[other], other, listed("tool other"))

                def denied(command: str) -> bool:
                    event = {"hook_event_name": "PreToolUse", "tool_name": "Bash", "cwd": str(proj),
                             "tool_input": {"command": command}}
                    out = subprocess.run([sys.executable, str(hooks / "agent-guard")], input=json.dumps(event), text=True,
                                         capture_output=True, timeout=30,
                                         env={**inherited, "ANA_AGENT": "worker", "ANA_ROOT": str(proj)})
                    check(out.returncode == 0 and not out.stderr, f"{scope} list {what}: the guard failed: {out.stderr[-300:]}")
                    return '"permissionDecision": "deny"' in out.stdout

                cat = "cat .ana/agents/peer/agent.md"
                check(denied(f"tool show; {cat}"), f"{scope} list {what}: a line only that list would allow passed")
                check(denied("echo x > .ana/agents/peer/agent.md"), f"{scope} list {what}: a write to agent.md passed")
                check(not denied(f"tool other; {cat}"), f"{scope} list {what}: the {other} list stopped counting")
    # An error the list's own code did not foresee refuses too.
    real = guard.ana_guard_list.granted
    guard.ana_guard_list.granted = lambda root: 1 / 0
    try:
        got = decision(root, "Bash", {"command": "dev-env status; cat .ana/agents/peer/agent.md"}, {"ANA_AGENT": "worker"})
        check(got == "deny", f"an error while reading the list opened the guard: {got}")
    finally:
        guard.ana_guard_list.granted = real


def test_list_read_only_when_needed(root: Path) -> None:
    """The hook runs on every tool call, so the files are opened only when the list could change the answer."""
    reads: list[object] = []
    real = guard.ana_guard_list.granted
    guard.ana_guard_list.granted = lambda root: reads.append(root) or real(root)
    try:
        for command in ("npm test", "dev-env status", "cat .ana/agents/peer/agent.md", f"cat .ana/{LIST}",
                        "echo x > .ana/agents/peer/agent.md"):
            decision(root, "Bash", {"command": command}, {"ANA_AGENT": "worker"})
            check(not reads, f"the list was read for: {command}")
        decision(root, "Bash", {"command": "dev-env status; cat .ana/agents/peer/agent.md"})
        check(reads == [str(root)], f"the list was not read once, for the project: {reads}")
    finally:
        guard.ana_guard_list.granted = real


def test_guard_list_is_protected(root: Path) -> None:
    """An autopilot agent may not change either list: it could allow itself anything."""
    agent = {"ANA_AGENT": "worker"}
    write_list(root / ".ana" / LIST, "project")
    (root / "link.json").symlink_to(f".ana/{LIST}")
    files = (f".ana/{LIST}", f"agent-layer/{LIST}", str(root / ".ana" / LIST), str(GLOBAL_LIST),
             f"/Users/tjdsneto/projects/ana-wt/0257-x/agent-layer/{LIST}", f"../proj-wt/one/.ana/{LIST}", LIST,
             f".ana/agents/../{LIST}", ".ANA/Guard-Read-Only.JSON", ".ana/guard-read-only.j\u017fon", "link.json")
    for path in files:
        for tool in ("Edit", "Write", "MultiEdit"):
            check(decision(root, tool, {"file_path": path}, agent) == "deny", f"autopilot {tool} of {path} not denied")
        check(decision(root, "NotebookEdit", {"notebook_path": path}, agent) == "deny", f"NotebookEdit of {path} not denied")
        check(decision(root, "Edit", {"file_path": path}) == "ask", f"interactive edit of {path} not asked")
        for mode in ("bypassPermissions", "dontAsk"):
            check(decision(root, "Edit", {"file_path": path}, mode=mode) is None, f"{mode} edit of {path} refused")
            check(decision(root, "Edit", {"file_path": path}, agent, mode=mode) == "deny", f"autopilot {mode} edit of {path} not denied")
    for command in (
        f"echo x > .ana/{LIST}",
        f"cd .ana && rm {LIST}",
        f"cp x agent-layer/{LIST}",
        f"cp x {GLOBAL_LIST}",
        f"mv /tmp/new.json .ana/{LIST}",
        f"ln -sf /tmp/new.json .ana/{LIST}",
        f"python3 -c \"open('.ana/{LIST}', 'w')\"",
        f"python3 - <<'E'\nopen('.ana/{LIST}', 'w')\nE",
        f"curl -o{LIST} http://127.0.0.1/x",
        f"git checkout other -- agent-layer/{LIST}",
        f"dev-env status > .ana/{LIST}",
        f"dev-env status; rm .ana/{LIST}",
        "echo x > link.json",
        # The name spelled so that only the shell puts it together.
        "echo x > .ana/GUARD-read-only.json",
        "echo x > .ana/guard-'read'-only.json",
        "echo x > .ana/guard-read\\-only.json",
        "echo x > .ana/guard-read-\\\nonly.json",
        "cp x .ana/guard-*.json",
        "cp x .ana/guard-read-only.jso?",
        "cp x .ana/[g]uard-read-only.json",
        "cp x .ana/[[:alpha:]]uard-read-only.json",
        "cp x .ana/*.json",
        "cp x .ana/{guard-read-only,y}.json",
        "cp x {.ana/guard-read-only,y}.json",
        "cp x .ana/guard-{read-{only,x},y}.json",
        "F=guard-read; cp x .ana/$F-only.json",
        "F=x; cp x .ana/${F}.json",
        f"F={LIST}; cp x .ana/$F",
        "cd .ana; cp x guard*",
        f"echo 'unclosed > .ana/{LIST}",
    ):
        check(decision(root, "Bash", {"command": command}, agent) == "deny", f"change to the list not denied: {command}")
        check(decision(root, "Bash", {"command": command}) == "ask", f"change to the list not asked: {command}")
        check(decision(root, "Bash", {"command": command}, mode="bypassPermissions") is None, f"bypass refused: {command}")
    # A folder reached by an earlier `cd`.
    event = {"tool_name": "Bash", "tool_input": {"command": "cp x *.json"}, "cwd": str(root / ".ana")}
    check((guard.decide(event, {**agent, "ANA_ROOT": str(root)}) or ("",))[0] == "deny", "a glob inside .ana was not denied")
    for command in (
        f"cat .ana/{LIST}",
        f"jq .commands .ana/{LIST} | head",
        f"cd .ana && grep -n command {LIST}",
        f"git diff -- agent-layer/{LIST}",
        f"diff .ana/{LIST} {GLOBAL_LIST}",
        "cat .ana/*.json",
        # A glob or a variable that does not reach the file.
        "cp *.json /tmp",
        "prettier --write src/**/*.json",
        "cp x .ana/issues/*.md",
        "F=x; echo y > .ana/notes/$F",
        "for p in am-videos ana; do du -sk ~/projects/$p/.ana/* | sort -rn; done",
        "cp x .ana/settings*.json",
        "rm agent-layer/scripts/*guard*.pyc",
        "ana validate",
    ):
        check(decision(root, "Bash", {"command": command}, agent) is None, f"harmless Bash refused: {command}")
    # Real lines agents ran from inside .ana: a bare variable or `*` says nothing of the name.
    for command in ("for f in 0155* 0156*; do echo \"== $f\"; grep -E '^state' $f; done",
                    "for id in 0268 0269; do find . -name \"*${id}-*\"; done",
                    "ls -la issues/*.md | awk '{print $6,$7}'", "ps -p 1 -o pid,etime | awk '{print $1}'"):
        event = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(root / ".ana")}
        check(guard.decide(event, {**agent, "ANA_ROOT": str(root)}) is None, f"harmless Bash refused in .ana: {command}")
    for path in (".ana/errors.json", ".ana/settings.json", "docs/guard-read-only.md", "guard-read-only/x.json"):
        check(decision(root, "Write", {"file_path": path}, agent) is None, f"ordinary write of {path} was touched")
    # The reason names the list, not agents and skills.
    for tool, data in (("Edit", {"file_path": f".ana/{LIST}"}), ("Bash", {"command": f"rm .ana/{LIST}"})):
        event = {"tool_name": tool, "tool_input": data, "cwd": str(root)}
        for env in (agent, {}):
            reason = (guard.decide(event, {"CLAUDE_PROJECT_DIR": str(root), **env}) or ("", ""))[1]
            check(LIST in reason and "list of read-only commands" in reason and "ana skills" not in reason,
                  f"the reason does not name the guard's list: {reason}")
    (root / "link.json").unlink()
    (root / ".ana" / LIST).unlink()


def test_list_through_adapters(root: Path) -> None:
    """The other harnesses' adapters load the same guard, so the list and its protection hold there with no change."""
    env = {"ANA_AGENT": "worker", "ANA_ROOT": str(root)}
    reads = "dev-env status; cat .ana/agents/peer/agent.md"
    writes = f"echo x > .ana/{LIST}"
    for command, want in ((reads, False), (writes, True)):
        got = agy_verdict(agy_payload(root, "run_command", {"CommandLine": command}), env)
        check(((got or {}).get("decision") == "deny") == want, f"agy: {command}: {got}")
        got = cursor_verdict(cursor_payload(root, "Shell", {"command": command}), env)
        check(((got or {}).get("permission") == "deny") == want, f"cursor: {command}: {got}")
        got = grok_verdict(grok_payload(root, "run_terminal_command", {"command": command}), env)
        check(_grok_denies(got) == want, f"grok: {command}: {got}")
    path = {"file_path": f".ana/{LIST}", "content": "x"}
    got = agy_verdict(agy_payload(root, "write_file", {"Path": f".ana/{LIST}", "Content": "x"}), env)
    check((got or {}).get("decision") == "deny", f"agy write of the list not denied: {got}")
    got = cursor_verdict(cursor_payload(root, "Write", path), env)
    check((got or {}).get("permission") == "deny", f"cursor write of the list not denied: {got}")
    check(_grok_denies(grok_verdict(grok_payload(root, "write", path), env)), "grok write of the list not denied")


def test_checked_commands_cannot_be_listed() -> None:
    """Every command whose options the guard's code reads is one the list refuses, so an entry cannot undo a check."""
    code = inspect.getsource(guard._known_read_only) + inspect.getsource(guard._writes_by_option)
    heads = set(re.findall(r'head == "(\w+)"', code))
    check({"git", "find", "sed"} <= heads, f"the guard's own checks were not found: {heads}")
    check(heads == guard.ana_guard_list.CHECKED_IN_CODE, f"the guard checks {heads}, the list refuses "
          f"{guard.ana_guard_list.CHECKED_IN_CODE}")


def test_blank_slate(root: Path) -> None:
    """Commands that used to be denied are not. The guard only closes agents and skills."""
    agent = {"ANA_AGENT": "worker"}
    allowed = [
        "cat repo/.engine_env",
        "op read op://vault/item/credential",
        "git merge feat",
        "git -C repo merge --no-ff tn/feat/0139",
        "git push origin master",
        "gh pr merge 12 --merge",
        "./x python3 craft/video-production/tools/tests/test_audio.py",
        "python3 craft/video-production/tools/tests/test_audio.py",
        "ffmpeg -i fixture.mp4 -frames:v 1 frame.png",
        "./x npm test",
    ]
    for command in allowed:
        check(decision(root, "Bash", {"command": command}, agent) is None, f"ordinary command refused: {command}")
    shaped = "/tmp/ana/agent-layer/skills/ana-project/SKILL.md"
    check(decision(root, "Edit", {"file_path": shaped}, agent) == "deny", "an ana skill source was not denied")
    check(decision(root, "Bash", {"command": f"echo x >> {shaped}"}, agent) == "deny", "a Bash write to an ana skill was not denied")
    cache = "/Users/tjdsneto/.claude/plugins/cache/ana/ana-learnings/1.3.3/skills/ana-project/SKILL.md"
    check(decision(root, "Edit", {"file_path": cache}, agent) == "deny", "the installed ana skill was not denied")


def main() -> int:
    with tempfile.TemporaryDirectory() as t:
        root = make_project(Path(t).resolve())
        test_blank_slate(root)
        test_edit_tools(root)
        test_claude_folders(root)
        test_bash(root)
        test_subagents(root)
        test_hook_output(root)
        test_linked_worktrees(root)
        test_agy_adapter(root)
        test_cursor_adapter(root)
        test_grok_adapter(root)
        test_guard_wiring(root)
        test_reason_says_whom_it_binds(root)
        test_listed_commands(root)
        test_project_list(root)
        test_broken_lists(root)
        test_list_read_only_when_needed(root)
        test_guard_list_is_protected(root)
        test_list_through_adapters(root)
    test_checked_commands_cannot_be_listed()
    test_registered()
    for msg in FAILURES:
        print(f"FAIL: {msg}")
    if FAILURES:
        return 1
    print("ok: agent-guard")
    return 0


if __name__ == "__main__":
    sys.exit(main())
