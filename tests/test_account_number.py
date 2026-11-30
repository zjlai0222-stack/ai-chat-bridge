"""Numbered Neon accounts (1..5): pinning, refusal and no-rotation guarantees.

A fake browser stands in for Chrome.  These are unit tests of the selection
logic only — they do NOT prove anything about a real signed-in Chrome profile,
which is charlie's step to verify.
"""
import pytest

import bridge_server as bs
import neon_rotation as nr
from test_neon_rotation import FakeBrowser, run_ask, seed


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(nr, "STATE_FILE", tmp_path / "neon_state.json")
    browser = FakeBrowser({0: "jimj", 1: "baol", 2: "roob", 3: "zhij", 4: "baoc"})
    monkeypatch.setattr(bs, "goto_neon", browser.goto)
    monkeypatch.setattr(bs, "wait_composer", lambda *a, **k: None)
    return browser


def test_numbers_1_to_5_follow_the_authorized_prefix_order():
    assert [nr.prefix_for_number(n) for n in (1, 2, 3, 4, 5)] == list(nr.PREFIXES)
    assert nr.ACCOUNT_NUMBERS[1] == "jimj" and nr.ACCOUNT_NUMBERS[5] == "baoc"


def test_prefix_and_number_round_trip():
    for number, prefix in nr.ACCOUNT_NUMBERS.items():
        assert nr.number_for_prefix(prefix) == number
        assert nr.prefix_for_number(str(number)) == prefix
    assert nr.number_for_prefix("nobody") is None
    assert nr.number_for_prefix(None) is None


@pytest.mark.parametrize("bad", [0, 6, -1, 99, "x", "", None, True, 2.5, [2]])
def test_bad_account_number_is_rejected(bad):
    with pytest.raises(ValueError) as err:
        nr.prefix_for_number(bad)
    assert "1..5" in str(err.value)


def test_pick_number_reports_exhausted_and_signed_out_separately():
    state = {"exhausted": {}, "index_map": {}, "probed_at": 0.0}
    found = {0: "jimj", 2: "roob"}
    assert nr.pick_number(state, found, 3) == ((2, "roob"), "ok")
    assert nr.pick_number(state, found, 2) == (None, "not_signed_in")
    nr.mark_exhausted(state, "roob", now=100.0)
    assert nr.pick_number(state, found, 3, now=101.0) == (None, "exhausted")
    assert nr.pick_number(state, found, 3, now=100.0 + nr.EXHAUSTED_TTL_SEC + 1)[0] == (2, "roob")


def test_switch_to_number_uses_the_cached_index(env):
    seed({0: "jimj", 1: "baol", 2: "roob", 3: "zhij", 4: "baoc"})
    assert bs.switch_neon_to(2) == ("baol", "ok")
    assert env.goto_calls == [1]  # straight to baol, no 9-page probe


def test_switch_to_number_reprobes_once_when_indexes_moved(env):
    env.accounts = {0: "baol", 1: "jimj", 2: "roob", 3: "zhij", 4: "baoc"}
    seed({0: "jimj", 1: "baol"})  # stale: cache says baol is at /u/1
    assert bs.switch_neon_to(2) == ("baol", "ok")
    assert env.index == 0
    assert env.goto_calls[0] == 1  # tried the stale index first, then re-probed


def test_switch_to_number_never_touches_a_different_account_when_exhausted(env):
    seed({0: "jimj", 1: "baol", 2: "roob"}, exhausted=["jimj"])
    assert bs.switch_neon_to(1) == (None, "exhausted")
    assert env.goto_calls == []  # nothing was opened


def test_ask_pins_the_requested_account_even_when_another_is_available(env, monkeypatch):
    seed({0: "jimj", 1: "baol", 2: "roob", 3: "zhij", 4: "baoc"})
    resp, log = run_ask(env, monkeypatch, ["a review from baol"], body_extra={"account": 2})
    assert resp["ok"] is True
    assert resp["result"]["account"] == "baol"
    assert resp["result"]["accountNumber"] == 2
    assert log.index("goto1") < log.index("send_prompt")


def test_ask_on_an_exhausted_pinned_account_fails_instead_of_rotating(env, monkeypatch):
    seed({0: "jimj", 1: "baol", 2: "roob", 3: "zhij", 4: "baoc"}, exhausted=["baol"])
    resp, log = run_ask(env, monkeypatch, ["never sent"], body_extra={"account": 2})
    assert resp["ok"] is False
    assert resp["error"] == bs.NEON_ERR_NUMBER_EXHAUSTED.format(number=2)
    assert resp["accountNumber"] == 2
    assert "send_prompt" not in log  # no prompt was submitted


def test_ask_on_a_signed_out_pinned_account_says_so(env, monkeypatch):
    env.accounts.pop(3)  # zhij is not signed in on this profile
    seed({0: "jimj", 1: "baol", 2: "roob"})
    resp, log = run_ask(env, monkeypatch, ["never sent"], body_extra={"account": 4})
    assert resp["ok"] is False
    assert resp["error"] == bs.NEON_ERR_NUMBER_SIGNED_OUT.format(number=4)
    assert "send_prompt" not in log


def test_quota_wall_on_a_pinned_account_is_reported_not_rotated(env, monkeypatch):
    seed({0: "jimj", 1: "baol", 2: "roob", 3: "zhij", 4: "baoc"})
    resp, log = run_ask(env, monkeypatch, ["You've reached your limit"], body_extra={"account": 2})
    assert resp["ok"] is False
    assert resp["error"] == bs.NEON_ERR_NUMBER_EXHAUSTED.format(number=2)
    assert log.count("send_prompt") == 1  # no retry on another account
    assert "baol" in nr.active_exhausted(nr.load_state())


def test_bad_account_number_stops_before_the_browser_is_touched(env, monkeypatch):
    resp, log = run_ask(env, monkeypatch, ["unused"], body_extra={"account": 9})
    assert resp["ok"] is False and "1..5" in resp["error"]
    assert log == []  # no restart, no goto, no prompt


def test_account_only_applies_to_gemini(env, monkeypatch):
    resp, log = run_ask(env, monkeypatch, ["unused"], body_extra={"site": "chatgpt", "account": 2})
    assert resp["ok"] is False and resp["error"] == bs.NEON_ERR_NUMBER_ONLY_GEMINI
    assert log == []


@pytest.mark.parametrize("site,account,expected", [
    ("gemini", None, None),
    ("gemini", 1, None),
    ("gemini", "5", None),
    ("gemini", 0, "account 0 is not one of the 5 authorized accounts (use 1..5)"),
    ("chatgpt", 2, bs.NEON_ERR_NUMBER_ONLY_GEMINI),
])
def test_account_problem_is_the_single_validation_point(site, account, expected):
    assert bs.account_problem(site, account) == expected


def test_cli_rejects_an_account_out_of_range_before_any_http_call(monkeypatch):
    import bridge_cli
    monkeypatch.setattr("sys.argv", ["bridge_cli.py", "ask", "gemini", "hi", "--account", "9"])
    with pytest.raises(SystemExit) as exit_info:
        bridge_cli.main()
    assert exit_info.value.code == 2
