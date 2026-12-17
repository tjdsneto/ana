"""Host-side HTTP adapter for a fixed set of ana CLI commands."""
from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlsplit

import autopilot_core as core

CLI = Path(__file__).resolve().parent.parent / "cli" / "ana"
BIND = "127.0.0.1"
DEFAULT_PORT = 8802
LOCAL_PEERS = {BIND, "::1"}
HOSTS = LOCAL_PEERS | {"localhost", "host.docker.internal"}
MAX_BODY = 8192
# Every lever request carries this per-install token as `Authorization: Bearer <token>`. It lives only in
# this 0600 file, never in an environment variable, so a run (which inherits the daemon's environment
# and .env) cannot pick it up by accident. The Compose server reads the file through its projects mount.
SECRET_FILE = Path(__file__).resolve().parent / "state" / "helper-secret"

# The fields are also the positional CLI arguments, in their command's order.
ACTIONS = {
    "issue.ready": (("issue", "ready"), ("id",)),
    "issue.backlog": (("issue", "backlog"), ("id",)),
    "issue.approve": (("issue", "approve"), ("id",)),
    "runs.look": (("runs", "look"), ("run",)),
    "agent.set": (("agent", "set"), ("agent", "key", "value")),
    "project.set": (("project", "set"), ("key", "value")),
}
# Levers that act on the daemon itself, not on a project: no `project` field.
DAEMON_ACTIONS = {"intensity.set"}
# `for` on intensity.set: no end, until the scheduled level next changes, or a duration.
INTENSITY_FOR = re.compile(r"|change|[1-9][0-9]{0,3}[mhd]")


class Refused(ValueError):
    pass


class Unauthorized(Refused):
    pass


def load_secret(path: Path) -> str:
    """The helper's token, written 0600 with a fresh random value when the file is missing."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as handle:
            handle.write(secrets.token_hex(32) + "\n")
    token = path.read_text().strip()
    if not token:
        raise OSError(f"{path} is empty: delete it and restart the helper to create a new secret")
    return token


def intensity_command(body: dict, event: dict, daemon_paths: list[str]) -> tuple[list[str], Path]:
    """`ana intensity` for the web app's control: the same override Tiago sets in a terminal."""
    if body.keys() != {"level", "for"}:
        raise Refused("expected fields: level, for")
    level, until = body["level"], body["for"]
    if not isinstance(level, str) or level not in (*core.INTENSITIES, "auto"):
        raise Refused("invalid level")
    if not isinstance(until, str) or not INTENSITY_FOR.fullmatch(until):
        raise Refused("invalid for: use \"\", change, or a duration like 2h")
    if level == "auto" and until:
        raise Refused("auto returns to the schedule now and takes no for")
    event.update({"level": level, "for": until})
    args = [sys.executable, str(CLI), "intensity", level, *daemon_paths]
    if until == "change":
        args.append("--until-change")
    elif until:
        args += ["--for", until]
    return args, CLI.parent.parent


def command(action: str, body: dict, registry: Path, event: dict, daemon_paths: list[str] | None = None) -> tuple[list[str], Path]:
    if action in DAEMON_ACTIONS:
        return intensity_command(body, event, daemon_paths or [])
    if action not in ACTIONS:
        raise Refused("unknown action")
    project = body.get("project")
    if not isinstance(project, str) or not project:
        raise Refused("project must be a registered project name")
    event["project"] = project
    root = next((path for name, path in core.registry_projects(registry) if name == project), None)
    if root is None:
        raise Refused("unregistered project")

    words, fields = ACTIONS[action]
    if body.keys() != {"project", *fields}:
        raise Refused("expected fields: project, " + ", ".join(fields))
    if action == "project.set" and (body["key"] != "autopilot.enabled" or body["value"] not in ("true", "false")):
        raise Refused("project.set only accepts autopilot.enabled true or false")
    values = []
    for field in fields:
        value = body[field]
        if not isinstance(value, str) or any(char in value for char in "\0\r\n"):
            raise Refused(f"invalid {field}")
        if field != "value":
            pattern = r"[0-9]{4}" if field == "id" else r"[A-Za-z0-9][A-Za-z0-9_.-]*"
            if not re.fullmatch(pattern, value):
                raise Refused(f"invalid {field}")
            event[field] = value
        values.append(value)

    args = [sys.executable, str(CLI), *words]
    if action == "runs.look":
        run = root / ".ana" / "runs" / values[0]
        if run.is_symlink() or not run.resolve().is_relative_to(root.resolve()) or not run.is_dir():
            raise Refused("run must be a directory inside the registered project")
        # The CLI treats an existing project/run relative path as a literal path first.
        # Use the path derived from the registry so a same-named local directory cannot shadow it.
        return [*args, "--", str(run.resolve())], root
    return [*args, "--dir", str(root), "--", *values], root


class LeverHandler(BaseHTTPRequestHandler):
    def setup(self) -> None:
        self.request.settimeout(10)
        super().setup()

    def read_payload(self) -> dict:
        if self.client_address[0] not in LOCAL_PEERS:
            raise Refused("localhost peers only")
        if self.headers.get("Origin") is not None:
            raise Refused("browser origins are not accepted")
        if urlsplit("//" + self.headers.get("Host", "")).hostname not in HOSTS:
            raise Refused("invalid Host")
        if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
            raise Refused("expected an application/json body with Content-Length")
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= MAX_BODY:
            raise Refused("invalid body length")
        scheme, _, token = self.headers.get("Authorization", "").partition(" ")
        if scheme != "Bearer" or not token:
            raise Unauthorized("missing helper secret (Authorization: Bearer)")
        if not hmac.compare_digest(token.strip().encode("utf-8", "surrogateescape"), self.server.secret.encode()):
            raise Unauthorized("wrong helper secret")
        payload = json.loads(self.rfile.read(length))
        if not isinstance(payload, dict):
            raise Refused("expected a JSON object")
        return payload

    def do_POST(self) -> None:
        action = self.path.removeprefix("/levers/") if self.path.startswith("/levers/") else ""
        event = {"event": "lever", "action": action, "project": None, "exitCode": None}
        status = 200
        try:
            payload = self.read_payload()
            args, root = command(action, payload, self.server.registry, event, self.server.daemon_paths)
            try:
                # Refuse the command if the destination cannot even be opened for append.
                with core.open_dispatch_log(self.server.config):
                    pass
            except OSError as error:
                status = 500
                response = {"exitCode": None, "auditError": str(error)}
            else:
                result = subprocess.run(args, cwd=root, capture_output=True, text=True, errors="replace", timeout=30)
                event["exitCode"] = result.returncode
                if result.returncode:
                    status = 422
                response = {"stdout": result.stdout, "stderr": result.stderr, "exitCode": result.returncode}
        except Unauthorized as error:
            status = 401
            response = {"error": str(error), "exitCode": None}
        except (ValueError, TimeoutError) as error:
            status = 400
            response = {"error": str(error), "exitCode": None}
        except subprocess.TimeoutExpired:
            status = 504
            response = {"error": "ana command timed out", "exitCode": None}
        except (OSError, core.ana_registry.RegistryError) as error:
            status = 500
            response = {"error": str(error), "exitCode": None}
        try:
            core.log_event(self.server.config, event)
        except OSError as error:
            status = 500
            response["auditError"] = str(error)
        body = json.dumps(response).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class LeverServer(HTTPServer):
    def __init__(self, port: int, registry: Path, config: dict, secret_file: Path = SECRET_FILE,
                 config_path: Path | None = None, state_path: Path | None = None):
        self.secret = load_secret(secret_file)
        self.registry = registry.resolve()
        # The daemon files a daemon lever changes: the helper's own, so `ana intensity` from the web app
        # writes the state this helper's daemon reads. Unset, the CLI's defaults apply.
        self.daemon_paths = [
            *(["--config", str(config_path.resolve())] if config_path else []),
            *(["--state", str(state_path.resolve())] if state_path else []),
        ]
        self.config = {**config, "dispatchLog": config.get("dispatchLog") or "state/dispatch.jsonl"}
        super().__init__((BIND, port), LeverHandler)
