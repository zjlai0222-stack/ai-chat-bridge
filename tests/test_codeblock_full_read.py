"""BRIDGE-CODEBLOCK-1 驗收測試(PL 寫,施工者不可改)。

ChatGPT 長程式碼被截斷:完成後改從 /backend-api/conversation/<id> 拿原文。
擴充套件只負責拿對話 JSON(不回傳 token);挑「最後一則回覆」和退回邏輯在
chatgpt_conversation.py,這裡測它。
"""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

CODE = "```python\n" + "\n".join(f"L{i:03d} = {i}" for i in range(1, 501)) + "\n```"


def node(nid, parent, children, role=None, ctype="text", parts=None, recipient="all"):
    msg = None
    if role is not None:
        content = {"content_type": ctype}
        if parts is not None:
            content["parts"] = parts
        if ctype == "thoughts":
            content["thoughts"] = [{"content": "想一下"}]
        msg = {"id": nid, "author": {"role": role}, "content": content, "recipient": recipient}
    return {"id": nid, "message": msg, "parent": parent, "children": children}


def conv_long():
    m = {
        "root": node("root", None, ["u0"]),
        "u0": node("u0", "root", ["a0"], role="user", parts=["第一題"]),
        "a0": node("a0", "u0", ["u1"], role="assistant", parts=["舊回答,不該被拿到"]),
        "u1": node("u1", "a0", ["a1", "th"], role="user", parts=["給我 500 行"]),
        "a1": node("a1", "u1", [], role="assistant", parts=["另一個分支的回答"]),
        "th": node("th", "u1", ["call"], role="assistant", ctype="thoughts"),
        "call": node("call", "th", ["tool"], role="assistant", ctype="code", recipient="python"),
        "tool": node("tool", "call", ["a2"], role="tool", parts=["tool 輸出"]),
        "a2": node("a2", "tool", ["sys"], role="assistant", parts=[CODE]),
        "sys": node("sys", "a2", [], role="system", parts=[""]),
    }
    return {"conversation_id": "c1", "current_node": "sys", "mapping": m}


# ---- extract_last_assistant_text ----

def test_extract_returns_full_500_lines_from_current_branch():
    import chatgpt_conversation as cc
    text = cc.extract_last_assistant_text(conv_long())
    assert text == CODE
    lines = [l for l in text.splitlines() if l.startswith("L")]
    assert len(lines) == 500 and lines[0].startswith("L001") and lines[-1].startswith("L500")


def test_extract_joins_string_parts_and_skips_non_string_parts():
    import chatgpt_conversation as cc
    c = conv_long()
    c["mapping"]["a2"]["message"]["content"]["parts"] = ["前半", {"asset_pointer": "file-x"}, "後半"]
    assert cc.extract_last_assistant_text(c) == "前半後半"


def test_extract_skips_assistant_messages_sent_to_tools():
    import chatgpt_conversation as cc
    c = conv_long()
    c["mapping"]["a2"]["message"]["recipient"] = "python"
    # a2 是給工具的,往上只剩 tool/code/thoughts,再上去是 user:這一輪沒有回覆
    assert cc.extract_last_assistant_text(c) is None


def test_extract_never_returns_an_answer_from_an_earlier_turn():
    import chatgpt_conversation as cc
    c = conv_long()
    c["mapping"]["a2"]["message"]["content"]["parts"] = ["", "  "]
    assert cc.extract_last_assistant_text(c) is None  # 不可退到 a0「舊回答」


def test_extract_handles_bad_input():
    import chatgpt_conversation as cc
    assert cc.extract_last_assistant_text({}) is None
    assert cc.extract_last_assistant_text({"current_node": "x", "mapping": {}}) is None
    assert cc.extract_last_assistant_text(None) is None
    loop = {"current_node": "a", "mapping": {"a": node("a", "b", []), "b": node("b", "a", [])}}
    assert cc.extract_last_assistant_text(loop) is None  # 有環不可卡死


# ---- choose_reply ----

def test_choose_reply_uses_api_text_when_available():
    import chatgpt_conversation as cc
    r = cc.choose_reply("L001 = 1\nL002 = 2", {"ok": True, "conversation": conv_long()})
    assert r["text"] == CODE
    assert r["source"] == "api"
    assert r["incomplete_risk"] is False


def test_choose_reply_falls_back_to_dom_and_flags_risk_on_error():
    import chatgpt_conversation as cc
    r = cc.choose_reply("畫面文字", {"ok": False, "error": "HTTP 401"})
    assert r["text"] == "畫面文字"
    assert r["source"] == "dom"
    assert r["incomplete_risk"] is True
    assert "401" in r["note"]


def test_choose_reply_falls_back_when_api_has_no_reply_or_missing():
    import chatgpt_conversation as cc
    c = conv_long()
    c["mapping"]["a2"]["message"]["content"]["parts"] = [""]
    for full in ({"ok": True, "conversation": c}, None, {"ok": True}):
        r = cc.choose_reply("畫面文字", full)
        assert (r["text"], r["source"], r["incomplete_risk"]) == ("畫面文字", "dom", True)
        assert r["note"]


def test_choose_reply_never_leaks_credentials():
    import chatgpt_conversation as cc
    for full in (
        {"ok": True, "conversation": conv_long(), "accessToken": "SECRET-TOKEN-123"},
        {"ok": False, "error": "boom", "accessToken": "SECRET-TOKEN-123",
         "headers": {"Authorization": "Bearer SECRET-TOKEN-123"}},
    ):
        dumped = json.dumps(cc.choose_reply("x", full), ensure_ascii=False)
        assert "SECRET-TOKEN-123" not in dumped
        assert "accessToken" not in dumped and "Bearer" not in dumped and "Authorization" not in dumped
    assert set(cc.choose_reply("x", None)) == {"text", "source", "incomplete_risk", "note"}


# ---- 接線(靜態檢查)----

def test_extension_has_read_full_action_using_conversation_api():
    js = (ROOT / "extension" / "background.js").read_text(encoding="utf-8")
    assert "read_full" in js
    assert "/backend-api/conversation/" in js
    assert "/api/auth/session" in js


def test_server_uses_read_full_and_choose_reply():
    src = (ROOT / "bridge_server.py").read_text(encoding="utf-8")
    assert "read_full" in src
    assert "choose_reply" in src