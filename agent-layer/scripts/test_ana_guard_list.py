#!/usr/bin/env python3
"""Contract tests for the agent guard's list of read-only commands (guard-read-only.json, global and a project's):
which entries are sound, and what `ana validate` reports. How the guard uses the list is in test_agent_guard.py."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
from argparse import Namespace
from importlib.machinery import SourceFileLoader
from pathlib import Path
from typing import NoReturn

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parent / "plugins" / "claude" / "hooks"))
import ana_guard_list
import ana_rules

NAME = "guard-read-only.json"
GLOBAL = SCRIPTS.parent / NAME


def fail(msg: str) -> NoReturn:
    print(f"FAIL: {msg}")
    sys.exit(1)


def check(cond: object, msg: str) -> None:
    if not cond:
        fail(msg)


def entry(command: object = "tool show", **keys: object) -> dict:
    return {"command": command, "options": ["--json", "--dir <value>"], "source": "tool.py, cmd_show", **keys}


def grants(*entries: object) -> tuple[dict, list[str]]:
    """What a project file with these entries grants, and what is wrong with it."""
    with tempfile.TemporaryDirectory() as t:
        path = Path(t) / NAME
        path.write_text(json.dumps({"version": 1, "scope": "project", "commands": list(entries)}))
        return ana_guard_list.load(path, "project")


def test_never_listed() -> None:
    """A command that runs other code or writes files is unsound, whatever the entry says, and grants nothing."""
    for command, why in (
        ("python3 x.py", "is an interpreter"), ("python3.14 x.py", "is an interpreter"), ("python x.py", "is an interpreter"),
        ("node24 x.js", "is an interpreter"), ("Rscript x.R", "is an interpreter"), ("awk x", "is an interpreter"),
        ("bash -c", "is a shell"), ("sh x.sh", "is a shell"), ("BASH -c", "is a shell"), ("zsh -c", "is a shell"),
        ("vim -R", "is an editor"), ("nano x", "is an editor"),
        ("env cat", "runs another command"), ("xargs cat", "runs another command"), ("sudo cat", "runs another command"),
        ("time cat", "runs another command"), ("nohup cat", "runs another command"), ("gtimeout 5", "runs another command"),
        ("eval x", "runs another command"), ("exec x", "runs another command"), ("do x", "runs another command"),
        ("tee x", "writes files"), ("cp a b", "writes files"), ("mv a b", "writes files"), ("rm x", "writes files"),
        ("dd", "writes files"), ("gcp a b", "writes files"),
        ("git push", "in the guard's code"), ("git log", "in the guard's code"), ("find x", "in the guard's code"),
        ("sed x", "in the guard's code"), ("gsed x", "in the guard's code"), ("sort x", "in the guard's code"),
        ("tree", "in the guard's code"), ("yq x", "in the guard's code"), ("uniq x", "in the guard's code"),
    ):
        granted, problems = grants(entry(command))
        check(not granted, f"an entry for {command!r} was granted")
        check(len(problems) == 1 and f"`{command}`" in problems[0] and why in problems[0] and "cannot be listed" in problems[0],
              f"{command!r} not reported as something that {why}: {problems}")
    for command in ("dev-env status", "ana error list", "gh pr view", "gtr list", "goflow list", "base64", "docker ps",
                    "agt inbox get", "launchctl list", "bash-language-server --version", "time-report"):
        granted, problems = grants(entry(command))
        check(list(granted) == [tuple(command.split())] and not problems, f"{command!r} was refused: {problems}")


def test_unsound_entries() -> None:
    """Each malformed entry is reported for its own reason and skipped; the sound one beside it counts."""
    for bad, why in (
        ("tool show", "not an object"), (None, "not an object"), ([], "not an object"),
        ({}, "no command"), (entry(""), "no command"), (entry("  "), "no command"), (entry(None), "no command"),
        (entry(["tool", "show"]), "no command"),
        (entry("tool $X"), "not plain words"), (entry("tool *"), "not plain words"), (entry("tool; rm"), "not plain words"),
        (entry("tool 'a b'"), "not plain words"), (entry("tool {a,b}"), "not plain words"), (entry("tool > x"), "not plain words"),
        (entry("tool `x`"), "not plain words"), (entry("\ud800"), "not plain words"), (entry("t\u014dol"), "not plain words"),
        (entry("/bin/bash -c"), "without its folder"), (entry("./tool show"), "without its folder"),
        (entry("X=1 tool"), "not a command's name"), (entry("-x"), "not a command's name"), (entry(". x"), "not a command's name"),
        (entry(options="--json"), "options must be"), (entry(options=None), "options must be"), (entry(options={}), "options must be"),
        (entry(options=[1]), "options must be"), (entry(options=["json"]), "options must be"), (entry(options=["--"]), "options must be"),
        (entry(options=["--dir X"]), "options must be"), (entry(options=["--dir=<value>"]), "options must be"),
        (entry(options=["--json --all"]), "options must be"), (entry(options=["--json\n"]), "options must be"),
        (entry(options=["$X"]), "options must be"), (entry(options=["<value>"]), "options must be"),
        ({"command": "tool show"}, "source is empty"), (entry(source=""), "source is empty"), (entry(source=["x"]), "source is empty"),
        (entry(option=["--all"]), "unknown key 'option'"),
    ):
        granted, problems = grants(bad, entry("tool other"))
        check(list(granted) == [("tool", "other")], f"{bad!r}: granted {granted}")
        check(len(problems) == 1 and why in problems[0], f"{bad!r} not reported as {why!r}: {problems}")
    granted, problems = grants(entry(), entry("tool  show", options=[]))
    check(granted == {("tool", "show"): entry()["options"]} and len(problems) == 1 and "more than once" in problems[0],
          f"a command listed twice: {granted} {problems}")
    granted, problems = grants({"command": "tool bare", "source": "tool.py"})
    check(granted == {("tool", "bare"): []} and not problems, f"an entry with no options was refused: {problems}")


def test_shipped_list() -> None:
    """The global file is sound and starts with the two commands Tiago named, and no other."""
    check(ana_guard_list.GLOBAL_FILE == GLOBAL, f"the global list is read from {ana_guard_list.GLOBAL_FILE}")
    granted, problems = ana_guard_list.load(GLOBAL, "global")
    check(not problems, f"the shipped list has problems: {problems}")
    check(granted == {("dev-env", "status"): ["--json"], ("ana", "error", "list"): ["--all", "--json", "--dir <root>"]},
          f"the shipped list changed: {granted}")


def test_validate() -> None:
    """`ana validate` reports both files by the guard's own check, and nothing for sound or missing ones."""
    loader = SourceFileLoader("ana_cli", str(ROOT / "cli" / "ana"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    cli = importlib.util.module_from_spec(spec)
    loader.exec_module(cli)
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t).resolve()
        root = tmp / "proj"
        (root / ".ana" / "issues").mkdir(parents=True)
        (root / ".ana" / "settings.json").write_text(json.dumps({"version": 1}))
        ana_rules.ensure_boundaries(root)
        ana_rules.ensure(root)
        registry = tmp / "registry.json"
        registry.write_text(json.dumps({"protocolVersion": 1, "projects": [
            {"path": str(root), "name": "proj", "layout": "local", "appliedVersion": 1, "appliedAt": "2026-12-13"}]}))
        mine, world = root / ".ana" / NAME, tmp / NAME

        def validate() -> tuple[int, list[tuple[str, str]]]:
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.cmd_validate(Namespace(dir=root, registry=registry, json=True))
            found = json.loads(out.getvalue())["problems"]
            with contextlib.redirect_stdout(io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
                cli.cmd_validate(Namespace(dir=root, registry=registry, json=False))  # the text form prints too
            check(all(p["area"] == "guard" for p in found), f"an unrelated problem: {found}")
            return code, [(p["ref"], p["message"]) for p in found]

        def write(path: Path, scope: str, *entries: object) -> None:
            path.write_text(json.dumps({"version": 1, "scope": scope, "commands": list(entries)}))

        got = validate()
        check(got == (0, []), f"no project list and the shipped global one: {got}")
        cli.ana_guard_list.GLOBAL_FILE = world
        got = validate()
        check(got == (0, []), f"neither file: {got}")
        write(mine, "project", entry())
        write(world, "global", entry(), entry("tool other"))
        got = validate()
        check(got == (0, []), f"two sound files, one command in both: {got}")
        for path, ref, scope in ((mine, f".ana/{NAME}", "project"), (world, str(world), "global")):
            for text, why in (("{not json", "Expecting"), ("[]", "not a JSON object"), ('{"version": 1}', "scope is not"),
                              (json.dumps({"version": 1, "scope": scope}), "no commands list"),
                              (json.dumps({"scope": scope, "commands": []}), "version is not 1"),
                              ("[" * 100_000, "does not load")):
                path.write_text(text)
                code, found = validate()
                check(code == 1 and len(found) == 1 and found[0][0] == ref and "does not load" in found[0][1]
                      and why in found[0][1], f"{ref} holding {text[:40]!r}: {code} {found}")
            write(path, scope, entry(), entry("python3 x.py"), entry("bash -c"), entry("git push"), entry("env cat"), entry(),
                  entry("\ud800"))
            code, found = validate()
            check(code == 1 and [f[0] for f in found] == [ref] * 6, f"{ref} with unsound entries: {code} {found}")
            for (_, message), needle in zip(found, ("`python3 x.py`", "`bash -c`", "`git push`", "`env cat`", "more than once",
                                                    "not plain words")):
                check(needle in message, f"{ref}: expected {needle!r} in {message!r}")
            path.unlink()
            path.mkdir()
            code, found = validate()
            check(code == 1 and found == [(ref, "the file does not load, so it adds nothing: it is not a plain file")],
                  f"{ref} as a folder: {code} {found}")
            path.rmdir()
            write(path, scope, entry())


def main() -> int:
    test_never_listed()
    test_unsound_entries()
    test_shipped_list()
    test_validate()
    print("ok: ana guard list")
    return 0


if __name__ == "__main__":
    sys.exit(main())
