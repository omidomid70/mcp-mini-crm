"""Deploy the pushed commit to Render and wait until it is live: python scripts/deploy.py

Standard library only. The deploy hook URL is a secret: it is read from
RENDER_DEPLOY_HOOK_URL (environment or .env) and never printed. Exception
messages can contain the URL, so only error types and status codes are shown.
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
HOOK_VARIABLE = "RENDER_DEPLOY_HOOK_URL"
BRANCH = "main"
HEALTH_URL = "https://mcp-mini-crm.onrender.com/health"
TIMEOUT_SECONDS = 10 * 60
POLL_SECONDS = 10
REQUEST_SECONDS = 30
HEADERS = {"User-Agent": "deploy-script"}


class DeployError(Exception):
    """A failure whose message is safe to print."""


def git(*arguments: str) -> str:
    try:
        return subprocess.run(
            ["git", *arguments], cwd=ROOT, check=True, capture_output=True, text=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        raise DeployError(f"git {arguments[0]} failed.") from None


def pushed_head() -> str:
    """Return the local HEAD, if it is what the remote branch points to."""
    if git("rev-parse", "--abbrev-ref", "HEAD") != BRANCH:
        raise DeployError(f"Not on branch {BRANCH}, which is the one Render deploys.")
    head = git("rev-parse", "HEAD")
    remote = git("ls-remote", "origin", f"refs/heads/{BRANCH}").split()
    if not remote or remote[0] != head:
        raise DeployError(f"Local HEAD differs from origin/{BRANCH}. Push or pull first.")
    return head


def hook_url() -> str:
    value = os.environ.get(HOOK_VARIABLE, "")
    if not value and ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8-sig").splitlines():
            name, _, rest = line.partition("=")
            if name.strip() == HOOK_VARIABLE:
                value = rest.strip().strip("\"'")
    if not value:
        raise DeployError(f"{HOOK_VARIABLE} is not set.")
    parts = urlsplit(value)
    if parts.scheme != "https" or parts.hostname != "api.render.com":
        raise DeployError(f"{HOOK_VARIABLE} is not an https://api.render.com URL.")
    return value


def trigger(url: str) -> None:
    try:
        request = urllib.request.Request(url, method="POST", headers=HEADERS)
        with urllib.request.urlopen(request, timeout=REQUEST_SECONDS):
            pass
    except urllib.error.HTTPError as error:
        raise DeployError(f"The deploy hook answered HTTP {error.code}.") from None
    except Exception as error:
        raise DeployError(f"The deploy hook call failed: {type(error).__name__}.") from None


def live_commit() -> tuple[str | None, str]:
    """Return the commit reported by /health (or None) and a description for messages."""
    try:
        request = urllib.request.Request(HEALTH_URL, headers=HEADERS)
        with urllib.request.urlopen(request, timeout=REQUEST_SECONDS) as response:
            body = response.read(1000)
    except urllib.error.HTTPError as error:
        return None, f"HTTP {error.code}"
    except Exception as error:
        return None, type(error).__name__
    try:
        commit = json.loads(body)["commit"]
    except (ValueError, KeyError, TypeError):
        return None, "no commit in the answer"
    return str(commit), f"commit {str(commit)[:40]!r}"


def wait_until_live(head: str) -> None:
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while True:
        commit, seen = live_commit()
        if commit and len(commit) >= 7 and head.startswith(commit):
            return
        if time.monotonic() >= deadline:
            raise DeployError(
                f"Timed out after {TIMEOUT_SECONDS // 60} minutes: {head[:7]} is not live. "
                f"Last answer from /health: {seen}. Check the Events tab in the Render dashboard."
            )
        time.sleep(POLL_SECONDS)


def main() -> int:
    try:
        head = pushed_head()
        trigger(hook_url())
        print(f"Deploy triggered. Waiting for {head[:7]} to go live...", flush=True)
        wait_until_live(head)
    except DeployError as error:
        print(f"Deploy failed: {error}", file=sys.stderr)
        return 1
    except Exception as error:
        # No message or traceback: either could contain the hook URL.
        print(f"Deploy failed: {type(error).__name__}", file=sys.stderr)
        return 1
    print(f"Live: {head[:7]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
