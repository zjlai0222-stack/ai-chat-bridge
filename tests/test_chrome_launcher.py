"""Chrome auto-launch logic with fake processes and a fake clock.  This is NOT a Windows
end-to-end test: whether chrome.exe really starts and the extension reconnects still
needs a run on the machine that hosts the bridge."""
import pytest

import chrome_launcher as cl

WIN = "win32"


class Clock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


class Popen:
    def __init__(self):
        self.calls = []

    def __call__(self, args, **kw):
        self.calls.append((args, kw))


@pytest.fixture(autouse=True)
def reset_state(monkeypatch):
    monkeypatch.setattr(cl, "_last_launch", 0.0)


def run(connected_after=None, *, env=None, running=lambda: False, platform=WIN, clock=None,
        popen=None, chrome_exists=True):
    """connected_after = number of is_connected() polls before it turns True (None = never)."""
    clock = clock or Clock()
    popen = popen or Popen()
    polls = {"n": 0}

    def is_connected():
        polls["n"] += 1
        return connected_after is not None and polls["n"] > connected_after

    env = {"PROGRAMFILES": r"C:\Program Files"} if env is None else env
    result = cl.ensure_chrome(is_connected, env=env, now=clock.now, sleep=clock.sleep, popen=popen,
                              running=running, exists=lambda p: chrome_exists, platform=platform)
    return result, popen, clock


def test_already_connected_never_launches():
    result, popen, _ = run(connected_after=0)
    assert result == {"ok": True, "action": "already-connected"} and popen.calls == []


def test_launches_once_then_waits_for_the_extension():
    result, popen, clock = run(connected_after=6)
    assert result == {"ok": True, "action": "launched"}
    assert len(popen.calls) == 1 and popen.calls[0][0][0].endswith("chrome.exe")
    assert clock.t > 1000.0  # it actually waited


def test_running_chrome_without_extension_is_not_launched_again():
    result, popen, _ = run(running=lambda: True)
    assert result["ok"] is False and result["action"] == "chrome-running" and popen.calls == []


def test_unknown_process_state_still_launches():
    result, popen, _ = run(connected_after=3, running=lambda: None)
    assert result["ok"] is True and len(popen.calls) == 1


def test_second_attempt_inside_cooldown_does_not_launch_again():
    clock = Clock()
    first, popen, _ = run(None, clock=clock)  # never connects -> timeout
    assert first["action"] == "connect-timeout" and len(popen.calls) == 1
    second, popen2, _ = run(None, clock=clock, popen=popen)
    assert second["action"] == "cooldown" and len(popen.calls) == 1


def test_timeout_is_bounded_and_explained():
    result, _, clock = run(None)
    assert result["action"] == "connect-timeout"
    assert clock.t - 1000.0 <= cl.CONNECT_WAIT_SEC + 1.0


def test_disabled_by_environment():
    result, popen, _ = run(env={"AICB_AUTO_LAUNCH_CHROME": "0"})
    assert result["action"] == "disabled" and popen.calls == []


def test_only_windows():
    result, popen, _ = run(platform="linux")
    assert result["action"] == "unsupported" and popen.calls == []


def test_missing_chrome_binary_has_a_clear_error():
    result, popen, _ = run(chrome_exists=False)
    assert result["action"] == "no-chrome" and "AICB_CHROME_PATH" in result["error"] and popen.calls == []


def test_explicit_path_and_profile_are_used():
    env = {"AICB_CHROME_PATH": r"D:\chrome\chrome.exe", "AICB_CHROME_PROFILE": "Profile 2"}
    result, popen, _ = run(connected_after=4, env=env)
    assert result["ok"] and popen.calls[0][0] == [r"D:\chrome\chrome.exe", "--profile-directory=Profile 2"]


def test_no_profile_flag_by_default():
    assert cl.launch_args(r"C:\x\chrome.exe", {}) == [r"C:\x\chrome.exe"]


def test_launch_failure_is_reported_not_raised():
    def boom(*a, **k):
        raise OSError("denied")
    result, _, _ = run(popen=boom)
    assert result["action"] == "launch-failed" and "denied" in result["error"]


def test_chrome_running_parses_tasklist_and_survives_errors():
    class Out:
        stdout = "chrome.exe                   4242 Console   1   210,000 K\n"
    assert cl.chrome_running(run=lambda *a, **k: Out()) is True
    class Empty:
        stdout = "INFO: No tasks are running which match the specified criteria.\n"
    assert cl.chrome_running(run=lambda *a, **k: Empty()) is False
    def broken(*a, **k):
        raise OSError("no tasklist")
    assert cl.chrome_running(run=broken) is None
