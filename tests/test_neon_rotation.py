"""Neon account rotation logic.  A fake browser stands in for Chrome: this checks the
selection, caching, restart-ordering and loop-bound logic only.  It is NOT a Chrome
end-to-end test; real signed-in tabs still need that."""
import pytest

import bridge_server as bs
import neon_rotation as nr


class FakeBrowser:
    """Google account indexes and what each /u/N page shows as its account prefix."""

    def __init__(self, accounts):
        self.accounts = dict(accounts)
        self.index = 0
        self.goto_calls = []

    def goto(self, index):
        self.goto_calls.append(index)
        self.index = index
        return self.accounts.get(index)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(nr, "STATE_FILE", tmp_path / "neon_state.json")
    browser = FakeBrowser({0: "jimj", 1: "baol", 2: "roob", 3: "zhij", 4: "baoc"})
    monkeypatch.setattr(bs, "goto_neon", browser.goto)
    monkeypatch.setattr(bs, "wait_composer", lambda *a, **k: None)
    return browser


def seed(index_map=None, exhausted=(), now=None):
    state = nr.load_state()
    if index_map is not None:
        nr.remember_found(state, index_map, now)
    for prefix in exhausted:
        nr.mark_exhausted(state, prefix, now)
    nr.save_state(state)


def test_switch_uses_cache_and_skips_exhausted_without_probing(env):
    seed({0: "jimj", 1: "baol", 2: "roob"}, exhausted=["jimj"])
    assert bs.switch_neon() == "baol"
    assert env.goto_calls == [1]  # straight to the chosen index, no 9-page probe


def test_switch_reprobes_once_when_indexes_moved(env):
    env.accounts = {0: "baol", 1: "jimj", 2: "roob", 3: "zhij", 4: "baoc"}
    seed({0: "jimj", 1: "baol"}, exhausted=["jimj"])  # stale: cache thinks baol is at /u/1
    assert bs.switch_neon() == "baol"
    assert env.index == 0
    # the stale index was tried first, then every index was probed, then the real one
    assert env.goto_calls[0] == 1 and len(env.goto_calls) == 1 + len(nr.PROBE_INDEXES) + 1
    assert nr.cached_found(nr.load_state()) == {0: "baol", 1: "jimj", 2: "roob", 3: "zhij", 4: "baoc"}


def test_all_exhausted_returns_none_without_probing(env):
    seed({0: "jimj", 1: "baol", 2: "roob", 3: "zhij", 4: "baoc"}, exhausted=list(nr.PREFIXES))
    assert bs.switch_neon() is None
    assert env.goto_calls == []


def test_switch_probes_when_there_is_no_cache(env):
    seed(None, exhausted=["jimj"])
    assert bs.switch_neon() == "baol"
    assert len(env.goto_calls) == len(nr.PROBE_INDEXES) + 1


def test_exhausted_state_expires(env):
    seed({0: "jimj", 1: "baol"}, exhausted=["jimj"], now=1000.0)
    state = nr.load_state()
    assert nr.active_exhausted(state, 1000.0 + nr.EXHAUSTED_TTL_SEC - 1) == {"jimj"}
    assert nr.active_exhausted(state, 1000.0 + nr.EXHAUSTED_TTL_SEC + 1) == set()


def test_state_file_keeps_only_prefixes_and_indexes(env, tmp_path):
    seed({0: "jimj"}, exhausted=["baol"])
    text = (tmp_path / "neon_state.json").read_text(encoding="utf-8")
    assert "@" not in text and "gmail" not in text


def test_corrupt_state_file_is_ignored(env, tmp_path):
    (tmp_path / "neon_state.json").write_text("{not json", encoding="utf-8")
    assert nr.load_state() == {"exhausted": {}, "index_map": {}, "probed_at": 0.0}


def test_prepare_refuses_when_account_cannot_be_identified(env, monkeypatch):
    monkeypatch.setattr(bs, "current_neon", lambda: None)
    account, err = bs.prepare_neon(0)
    assert account is None and err["error"] == bs.NEON_ERR_UNKNOWN_ACCOUNT


def test_prepare_marks_quota_wall_and_switches(env, monkeypatch):
    seed({0: "jimj", 1: "baol"})
    monkeypatch.setattr(bs, "current_neon", lambda: "jimj")
    monkeypatch.setattr(bs, "gemini_page_text", lambda: "You've reached your limit for today")
    account, err = bs.prepare_neon(0)
    assert err is None and account == "baol"
    assert "jimj" in nr.active_exhausted(nr.load_state())


def test_prepare_keeps_current_account_when_it_is_usable(env, monkeypatch):
    seed({0: "jimj", 1: "baol"})
    monkeypatch.setattr(bs, "current_neon", lambda: "jimj")
    monkeypatch.setattr(bs, "gemini_page_text", lambda: "Hello")
    assert bs.prepare_neon(0) == ("jimj", None)
    assert env.goto_calls == []


def test_prepare_skips_straight_to_next_account_when_state_says_exhausted(env, monkeypatch):
    seed({0: "jimj", 1: "baol"}, exhausted=["jimj"])
    monkeypatch.setattr(bs, "current_neon", lambda: "jimj")  # restart reopened the default account
    monkeypatch.setattr(bs, "gemini_page_text", lambda: "Hello")
    assert bs.prepare_neon(0) == ("baol", None)


def test_rotation_attempts_are_bounded(env, monkeypatch):
    seed({0: "jimj", 1: "baol"}, exhausted=["jimj"])
    monkeypatch.setattr(bs, "current_neon", lambda: "jimj")
    monkeypatch.setattr(bs, "gemini_page_text", lambda: "Hello")
    account, err = bs.prepare_neon(len(nr.PREFIXES))
    assert account is None and err["error"] == bs.NEON_ERR_EXHAUSTED
    assert env.goto_calls == []


def test_goto_neon_waits_for_the_label_then_gives_up(monkeypatch):
    monkeypatch.setattr(bs.HUB, "send_command", lambda *a, **k: {"ok": True})
    monkeypatch.setattr(bs.time, "sleep", lambda s: None)
    labels = iter(["", "", "Google Account: jimj0222@example.com"])
    monkeypatch.setattr(bs, "gemini_label", lambda: next(labels))
    assert bs.goto_neon(0) == "jimj"
    monkeypatch.setattr(bs, "NEON_PAGE_WAIT_SEC", 0.05)
    monkeypatch.setattr(bs, "gemini_label", lambda: "")
    assert bs.goto_neon(7) is None


class FakeHub:
    """Minimal extension stand-in for a whole orchestrate_ask run."""

    def __init__(self, browser, log, replies):
        self.browser, self.log, self.replies = browser, log, list(replies)
        self.current = ""

    def send_command(self, action, **kw):
        self.log.append(action)
        if action == "restart":
            self.browser.index = 0  # a restart reopens the default account
            return {"ok": True, "result": {}}
        if action == "status":
            return {"ok": True, "result": {"composerFound": True}}
        if action == "count":
            return {"ok": True, "result": {"count": 0}}
        if action == "send_prompt":
            # one reply per prompt sent; the last one repeats if asked again
            self.current = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
            return {"ok": True, "result": {"sent": True, "via": "fake"}}
        if action == "poll_state":
            return {"ok": True, "result": {"count": 1, "text": self.current, "generating": False}}
        return {"ok": True, "result": {}}


def run_ask(env, monkeypatch, replies, body_extra=None):
    log = []
    monkeypatch.setattr(bs, "HUB", FakeHub(env, log, replies))
    monkeypatch.setattr(bs.time, "sleep", lambda s: None)
    monkeypatch.setattr(bs, "gemini_label", lambda: env.accounts.get(env.index) or "")
    monkeypatch.setattr(bs, "current_neon", lambda: env.accounts.get(env.index))
    monkeypatch.setattr(bs, "gemini_page_text", lambda: "")
    orig_goto = env.goto
    monkeypatch.setattr(bs, "goto_neon", lambda i: (log.append(f"goto{i}"), orig_goto(i))[1])
    resp = bs.orchestrate_ask({"site": "gemini", "prompt": "hi", "timeoutSec": 5, **(body_extra or {})})
    return resp, log


def test_known_exhausted_account_is_switched_after_restart_not_before(env, monkeypatch):
    seed({0: "jimj", 1: "baol"}, exhausted=["jimj"])
    resp, log = run_ask(env, monkeypatch, ["a real review"])
    assert resp["ok"] and resp["result"]["account"] == "baol"
    assert log.index("restart") < log.index("goto1") < log.index("send_prompt")


def test_quota_wall_in_reply_rotates_and_reports_the_answering_account(env, monkeypatch):
    seed({0: "jimj", 1: "baol"})
    resp, log = run_ask(env, monkeypatch, ["You've reached your limit", "a real review"])
    assert resp["ok"] and resp["result"]["text"] == "a real review"
    assert resp["result"]["account"] == "baol"
    assert "jimj" in nr.active_exhausted(nr.load_state())


def test_every_account_walled_ends_with_an_error_not_a_loop(env, monkeypatch):
    seed({i: p for i, p in enumerate(nr.PREFIXES)})
    resp, log = run_ask(env, monkeypatch, ["You've reached your limit"])
    assert resp["ok"] is False and resp["error"] == bs.NEON_ERR_EXHAUSTED
    assert log.count("send_prompt") <= len(nr.PREFIXES)
