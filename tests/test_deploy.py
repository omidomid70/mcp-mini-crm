"""scripts/deploy.py with fake git, network and clock."""

import io
import urllib.error

import pytest

from scripts import deploy

HEAD = "abc1234" + "0" * 33
SECRET = "fake-hook-key"
HOOK = f"https://api.render.com/deploy/srv-fake?key={SECRET}"


class World:
    """Git, Render and time. No test touches the real ones."""

    def __init__(self):
        self.now = 0.0
        self.branch = "main"
        self.remote = HEAD
        self.hook_error = None
        self.health = [b'{"commit": "abc1234"}']
        self.requests = []

    def git(self, *arguments):
        if arguments[0] == "ls-remote":
            return f"{self.remote}\trefs/heads/main"
        return self.branch if "--abbrev-ref" in arguments else HEAD

    def urlopen(self, request, timeout):
        self.requests.append((request.get_method(), request.full_url))
        if request.full_url != deploy.HEALTH_URL:
            if self.hook_error:
                raise self.hook_error
            return io.BytesIO(b"{}")
        answer = self.health.pop(0) if len(self.health) > 1 else self.health[0]
        if isinstance(answer, Exception):
            raise answer
        return io.BytesIO(answer)

    def sleep(self, seconds):
        self.now += seconds


@pytest.fixture
def world(monkeypatch, tmp_path):
    world = World()
    monkeypatch.setattr(deploy, "git", world.git)
    monkeypatch.setattr("urllib.request.urlopen", world.urlopen)
    monkeypatch.setattr("time.sleep", world.sleep)
    monkeypatch.setattr("time.monotonic", lambda: world.now)
    monkeypatch.delenv(deploy.HOOK_VARIABLE, raising=False)
    env = tmp_path / ".env"
    env.write_text(f'OTHER=1\n{deploy.HOOK_VARIABLE}="{HOOK}"\n', encoding="utf-8")
    monkeypatch.setattr(deploy, "ENV_FILE", env)
    return world


def run(capsys):
    code = deploy.main()
    output = capsys.readouterr()
    assert SECRET not in output.out + output.err
    return code, output.out + output.err


def test_triggers_the_hook_and_waits_for_the_new_commit(world, capsys):
    world.health = [b"", b'{"commit": "0000000"}', TimeoutError(), b'{"commit": "abc1234"}']
    code, output = run(capsys)
    assert code == 0 and "Live: abc1234" in output
    assert world.requests[0] == ("POST", HOOK)
    assert world.requests.count(("GET", deploy.HEALTH_URL)) == 4


@pytest.mark.parametrize("answer", [b'{"commit": "0000000"}', b'{"commit": "unknown"}', b"", b"[]"])
def test_times_out_after_10_minutes(world, capsys, answer):
    world.health = [answer]
    code, output = run(capsys)
    assert code == 1 and "Timed out after 10 minutes" in output
    assert world.now == 600


@pytest.mark.parametrize("attribute, value", [("remote", "f" * 40), ("branch", "other")])
def test_nothing_is_called_unless_head_is_pushed(world, capsys, attribute, value):
    setattr(world, attribute, value)
    code, _ = run(capsys)
    assert code == 1 and world.requests == []


@pytest.mark.parametrize(
    "failure, shown",
    [
        (urllib.error.HTTPError(HOOK, 404, HOOK, None, None), "HTTP 404"),
        (urllib.error.URLError(HOOK), "URLError"),
        (ValueError(f"unknown url type: {HOOK}"), "ValueError"),
    ],
)
def test_hook_failure_is_reported_without_the_url(world, capsys, failure, shown):
    world.hook_error = failure
    code, output = run(capsys)
    assert code == 1 and shown in output
    assert len(world.requests) == 1


@pytest.mark.parametrize("line", ["", "RENDER_DEPLOY_HOOK_URL=http://example.com/" + SECRET])
def test_missing_or_wrong_hook_url(world, capsys, line):
    deploy.ENV_FILE.write_text(line, encoding="utf-8")
    code, output = run(capsys)
    assert code == 1 and deploy.HOOK_VARIABLE in output
    assert world.requests == []


def test_unexpected_errors_show_only_their_type(world, capsys, monkeypatch):
    def explode():
        raise RuntimeError(HOOK)

    monkeypatch.setattr(deploy, "hook_url", explode)
    code, output = run(capsys)
    assert code == 1 and "RuntimeError" in output
