"""The agent guard's configured list: commands known to only read, on top of the ones `agent-guard` has in its code.

Two files share one shape. `agent-layer/guard-read-only.json`, versioned in the ana repo, holds in every
project. A project's `.ana/guard-read-only.json` holds in that project, and an entry there replaces the
global one with the same `command`.

An entry has a `command` (the exact words, such as `ana error list`), `options` (the ones it may be given;
one that takes a value is written `--dir <value>`), and `source` (where the code that shows it only reads is).

The list only adds permission, so every doubt refuses: a file that does not load adds nothing, and an unsound
entry is skipped. Nothing here may raise for what a file holds, because `agent-guard` lets a call through on an
exception. `load` is the one check: the guard uses what it grants, `ana validate` reports what it found wrong.

This file ships beside the hook, which runs by path and may run under the system's Python (3.9).
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import stat
from pathlib import Path

NAME = "guard-read-only.json"
# agent-layer/. A copy of the hook that runs from somewhere else finds no file here, and so adds nothing.
GLOBAL_FILE = Path(__file__).resolve().parents[3] / NAME
VERSION = 1
MAX_BYTES = 1_000_000
ENTRY_KEYS = {"command", "options", "source"}

WORD = re.compile(r"[A-Za-z0-9_.:/@%+,=-]+")
HEAD = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*")
OPTION = re.compile(r"(--?[A-Za-z0-9][A-Za-z0-9_-]*)( <[A-Za-z0-9_ -]+>)?")
# A value the shell passes on as one word. `$X`, a glob or `{a,b}` may become more words, an option among them.
VALUE = re.compile(r"[^-$*?\[\]{}`][^$*?\[\]{}`]*")

# First words that can never be listed: they run other code or write files, whatever the entry says.
SHELLS = {
    "sh", "bash", "zsh", "dash", "ksh", "mksh", "ash", "csh", "tcsh", "fish", "nu", "elvish", "xonsh", "pwsh",
    "busybox", "toybox",
}
INTERPRETERS = {
    "python", "pypy", "ipython", "node", "nodejs", "deno", "bun", "tsx", "ts-node", "ruby", "irb", "perl", "php",
    "lua", "luajit", "tclsh", "wish", "expect", "osascript", "swift", "java", "jshell", "groovy", "scala", "kotlin",
    "r", "rscript", "julia", "elixir", "iex", "erl", "escript", "guile", "racket", "sbcl", "ocaml", "ghci", "runghc",
    "go", "awk", "gawk", "mawk", "nawk", "m4", "dc", "sqlite", "gdb", "lldb",
}
EDITORS = {
    "vi", "vim", "nvim", "view", "ex", "ed", "emacs", "emacsclient", "nano", "pico", "micro", "helix", "hx", "kak",
    "code", "cursor", "subl", "mate", "zed",
}
WRAPPERS = {
    "env", "xargs", "sudo", "doas", "su", "time", "nohup", "nice", "ionice", "timeout", "stdbuf", "setsid", "chroot",
    "caffeinate", "arch", "xcrun", "watch", "parallel", "entr", "flock", "lockf", "script", "strace", "dtruss",
    "ssh", "at", "batch", "crontab", "open", "make", "just", "rake", "npm", "npx", "pnpm", "yarn", "bunx", "uv",
    "uvx", "pipx", "poetry", "direnv",
    # The shell's own words that run what follows them.
    "eval", "exec", "source", "command", "builtin", "trap", "alias", "export", "coproc", "function",
    "if", "then", "elif", "else", "while", "until", "do", "for", "select", "case",
}
WRITERS = {
    "tee", "sponge", "cp", "mv", "rm", "dd", "ln", "link", "unlink", "install", "rsync", "scp", "sftp", "touch",
    "mkdir", "rmdir", "mktemp", "mkfifo", "mknod", "truncate", "shred", "srm", "split", "csplit", "chmod", "chown",
    "chgrp", "chflags", "patch", "tar", "zip", "unzip", "gzip", "gunzip", "bzip2", "bunzip2", "xz", "unxz", "zstd",
    "ditto", "pax", "cpio", "wget",
}
# Their options decide whether they write, and `agent-guard` checks those itself.
CHECKED_IN_CODE = {"git", "find", "sed", "sort", "tree", "yq", "uniq"}
NEVER = (
    (SHELLS, "is a shell"),
    (INTERPRETERS, "is an interpreter"),
    (EDITORS, "is an editor"),
    (WRAPPERS, "runs another command"),
    (WRITERS, "writes files"),
    (CHECKED_IN_CODE, "has its options checked in the guard's code"),
)


def _never(head: str) -> str | None:
    """Why no entry may start with this word, or None. `python3.14` counts as python, and GNU's `gsed` as sed."""
    name = head.lower()
    bare = re.split(r"\d", name)[0].rstrip("-.")
    for names, why in NEVER:
        if any(n in names for n in (name, bare, name[1:] if name.startswith("g") else name)):
            return why
    return None


def problem(entry: object) -> str | None:
    """Why an entry is unsound, or None."""
    if not isinstance(entry, dict):
        return "an entry is not an object"
    command = entry.get("command")
    words = command.split() if isinstance(command, str) else []
    if not words:
        return "an entry has no command"
    if not all(WORD.fullmatch(w) for w in words):
        return f"command {command!r} is not plain words (it has a quote, a variable, a glob or a shell operator)"
    name = f"`{' '.join(words)}`"
    if "/" in words[0]:
        return f"{name}: name the command without its folder"
    if not HEAD.fullmatch(words[0]):
        return f"{name}: {words[0]!r} is not a command's name"
    why = _never(words[0])
    if why:
        return f"{name}: `{words[0]}` {why}, so it cannot be listed"
    options = entry.get("options", [])
    if not isinstance(options, list) or not all(isinstance(o, str) and OPTION.fullmatch(o) for o in options):
        return f"{name}: options must be a list of options, each written `--name` or `--name <value>`"
    source = entry.get("source")
    if not isinstance(source, str) or not source.strip():
        return f"{name}: source is empty; say where the code that shows it only reads is"
    unknown = sorted(set(entry) - ENTRY_KEYS)
    if unknown:
        return f"{name}: unknown key {unknown[0]!r}"
    return None


def _entries(path: Path, scope: str) -> list:
    """The file's entries, unchecked. None at all when the file is missing. Raises when it does not load."""
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return []
    if not stat.S_ISREG(info.st_mode):
        # Reading a pipe would hang the hook, and the file behind a link is not protected.
        raise ValueError("it is not a plain file")
    if info.st_size > MAX_BYTES:
        raise ValueError(f"it is over {MAX_BYTES} bytes")
    store = json.loads(Path(path).read_bytes().decode("utf-8"))
    if not isinstance(store, dict):
        raise ValueError("it is not a JSON object")
    if type(store.get("version")) is not int or store["version"] != VERSION:
        raise ValueError(f"its version is not {VERSION}")
    if store.get("scope") != scope:
        raise ValueError(f"its scope is not {scope!r}")
    if not isinstance(store.get("commands"), list):
        raise ValueError("it has no commands list")
    return store["commands"]


def load(path: Path, scope: str) -> tuple[dict[tuple[str, ...], list[str]], list[str]]:
    """What the file grants, as {command words: options}, and everything wrong with it. A missing file grants
    nothing and has nothing wrong. Never raises. A command listed twice counts as its first entry says."""
    try:
        entries = _entries(path, scope)
    except Exception as err:  # noqa: BLE001 - whatever is wrong with the file, it adds nothing
        return {}, [f"the file does not load, so it adds nothing: {err}"]
    granted: dict[tuple[str, ...], list[str]] = {}
    problems: list[str] = []
    for entry in entries:
        why = problem(entry)
        if why:
            problems.append(why)
            continue
        words = tuple(entry["command"].split())
        if words in granted:
            problems.append(f"`{' '.join(words)}` is listed more than once")
            continue
        granted[words] = entry.get("options", [])
    return granted, problems


def granted(root: str | Path) -> dict[tuple[str, ...], list[str]]:
    """What the project at `root` may use: the global list, with the project's entries over it."""
    return {**load(GLOBAL_FILE, "global")[0], **load(Path(root) / ".ana" / NAME, "project")[0]}


def _only_options(args: list[str], options: list[str]) -> bool:
    flags = {o for o in options if " " not in o}
    valued = {o.split(" ", 1)[0] for o in options if " " in o}
    i = 0
    while i < len(args):
        if args[i] in valued and i + 1 < len(args) and VALUE.fullmatch(args[i + 1]):
            i += 2
        elif args[i] in flags:
            i += 1
        else:
            return False
    return True


def allows(words: list[str], commands: dict[tuple[str, ...], list[str]]) -> bool:
    """True when a simple command is one of `commands`, given nothing but its listed options. A variable set in
    front of it refuses: `PYTHONPATH=x ana error list` runs whatever code is in x."""
    if "=" in words[0]:
        return False
    words = [os.path.basename(words[0]), *words[1:]]
    return any(tuple(words[:len(command)]) == command and _only_options(words[len(command):], options)
               for command, options in commands.items())


def names_file(text: str) -> bool:
    """True when the text holds the file's name, however it is cased (macOS opens it either way)."""
    return NAME in text.casefold()


def may_expand_to_file(word: str, cwd: str) -> bool:
    """True for a word the shell may turn into the file: `guard-*.json`, `.ana/*.json`. One that does not say
    `guard` counts only in `.ana` or `agent-layer`, or every `*.json` would. One with no
    letter of the name (`*`, `$f`, `*-*`) never counts: most lines that hold one have nothing to do with this file."""
    word = word.casefold()
    said = word.rpartition("/")[2]
    start, end = word.find("{"), word.rfind("}")
    if 0 <= start < end:
        said, word = word, f"{word[:start]}*{word[end + 1:]}"
    folder, _, pattern = word.rpartition("/")
    here = os.path.basename(os.path.normpath(os.path.join(cwd, folder))).casefold()
    if here not in (".ana", "agent-layer") and "guard" not in said:
        return False
    for _ in range(2):  # twice, for a class inside a class: `[[:alpha:]]`
        pattern = re.sub(r"\[[^\[\]]*\]", "?", pattern)
    pattern = re.sub(r"\$\w*", "*", pattern)
    literal = re.sub(r"[*?]", "", pattern)
    return literal != pattern and re.search(r"[a-z]", literal) is not None and fnmatch.fnmatchcase(NAME, pattern)
