"""Print one read-only GitHub connectivity sample. Never retry or refresh auth."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
from datetime import datetime, timezone


def emit(name, value):
    print(datetime.now(timezone.utc).isoformat(timespec="seconds"), name, value, flush=True)


def run(*args):
    env = dict(os.environ, GH_NO_UPDATE_NOTIFIER="1", GH_NO_EXTENSION_UPDATE_NOTIFIER="1",
               GH_PROMPT_DISABLED="1", GH_NO_COLOR="1")
    try:
        result = subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, errors="replace", timeout=20, env=env)
        return result.returncode, result.stdout.strip(), result.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    except OSError as error:
        return error.errno, "", "unavailable"


def check_auth():
    local = Path.home() / ".local/bin/gh"
    gh = str(local) if local.is_file() else shutil.which("gh")
    if not gh:
        emit("gh", "not found")
        return
    match = re.search(r"gh version ([0-9.]+)", run(gh, "--version")[1])
    emit("gh", match.group(1) if match else "version unknown")
    if "--no-refresh" not in run(gh, "auth", "status", "--help")[1]:
        emit("auth", "skipped because --no-refresh unavailable")
        return
    rc, out, err = run(gh, "auth", "status", "--active", "--hostname", "github.com",
                       "--no-refresh", "--json", "hosts")
    # Never print raw CLI output, login, token, scopes or exception contents.
    try:
        accounts = json.loads(out)["hosts"]["github.com"]
        state = next(a["state"] for a in accounts if a.get("active") is True)
    except (ValueError, KeyError, TypeError, StopIteration, AttributeError):
        state = None
    emit("gh active auth", state if state in ("success", "error", "invalid", "failed") else "unknown")
    emit("gh exit", rc)
    for marker in ("no such host", "lookup", "timeout", "not logged", "expired", "unauthorized",
                   "forbidden", "operation not permitted", "connection refused"):
        if marker in (out + err).lower():
            emit("gh diagnostic marker", marker)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("context", choices=["original", "terminal", "fresh", "other"])
    parser.add_argument("phase", choices=["baseline", "failure", "recovery"])
    parser.add_argument("mode", choices=["local", "ssh", "cloud", "unknown"])
    args = parser.parse_args()
    emit("context/phase/mode (supplied)", f"{args.context} {args.phase} {args.mode}")
    emit("hostname", run("hostname")[1] or "unknown")
    emit("local user", run("whoami")[1] or "unknown")
    emit("OS", run("sw_vers", "-productVersion")[1] if os.uname().sysname == "Darwin"
         else os.uname().sysname)
    flag = os.getenv("CODEX_SANDBOX_NETWORK_DISABLED")
    emit("CODEX_SANDBOX_NETWORK_DISABLED", {None: "unset", "0": "0", "1": "1"}.get(flag, "other"))
    hosts = ("github.com", "api.github.com", "www.apple.com")
    for host in ("localhost", *hosts):
        try:
            socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            emit("DNS " + host, "resolved")
        except OSError as error:
            emit("DNS " + host, f"errno {error.errno}")
    for host in hosts:
        rc, out, _ = run("curl", "-q", "--silent", "--head", "--retry", "0",
                         "--connect-timeout", "5", "--max-time", "10", "--output", os.devnull,
                         "--write-out", "%{http_code}", "https://" + host + "/")
        status = out if re.fullmatch(r"\d{3}", out) else "unknown"
        emit("HTTPS " + host, f"curl exit {rc} HTTP {status}")
    check_auth()
    emit("sample", "complete")


if __name__ == "__main__":
    main()
