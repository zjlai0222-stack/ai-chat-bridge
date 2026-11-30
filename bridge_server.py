#!/usr/bin/env python3
"""AI Chat Bridge — local server (stdlib only, no pip install needed).

Architecture:
    your code / CLI --HTTP-->  this server  --WebSocket-->  Chrome extension
                              (127.0.0.1:8788)            (ws://127.0.0.1:8765/ws)

HTTP API (send header  X-Bridge-Token: <token> , token saved in bridge_token.txt):
    GET  /health                      -> {"extension_connected": true/false}
    POST /ask     {"site":"chatgpt","prompt":"...","timeoutSec":240}
    POST /command {"action":"status|read|new_chat|open|navigate","site":...,"url":...}

Run:  python bridge_server.py

Sites: chatgpt and gemini only.
"""
import base64
import hashlib
import json
import os
import chrome_launcher
import neon_rotation
import secrets
import socket
import struct
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Ports are configurable because 782 already has a daemon on 8765 (daemon/mail_bridge)
# and WinError 10013/10048 there used to kill the WebSocket thread silently: the HTTP
# API stayed up and looked healthy while no extension could ever connect.
WS_HOST, WS_PORT = "127.0.0.1", int(os.getenv("AICB_WS_PORT", "8765"))
HTTP_HOST, HTTP_PORT = "127.0.0.1", int(os.getenv("AICB_HTTP_PORT", "8788"))
WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
TOKEN_FILE = Path(__file__).with_name("bridge_token.txt")
CMD_TIMEOUT_DEFAULT = 300  # seconds


# --------------------------------------------------------------------------
# Token
# --------------------------------------------------------------------------
def load_or_create_token() -> str:
    if TOKEN_FILE.exists():
        tok = TOKEN_FILE.read_text(encoding="utf-8").strip()
        if tok:
            return tok
    tok = secrets.token_hex(16)
    TOKEN_FILE.write_text(tok, encoding="utf-8")
    return tok


TOKEN = load_or_create_token()


# --------------------------------------------------------------------------
# Minimal RFC6455 WebSocket server (text frames; client->server frames masked)
# --------------------------------------------------------------------------
def _recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("socket closed")
        buf += chunk
    return buf


def ws_send_text(conn: socket.socket, text: str) -> None:
    payload = text.encode("utf-8")
    header = bytearray([0x81])  # FIN + text opcode
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header += struct.pack(">H", n)
    else:
        header.append(127)
        header += struct.pack(">Q", n)
    conn.sendall(bytes(header) + payload)


def ws_recv_message(conn: socket.socket):
    """Returns (opcode, payload-bytes) for a complete (possibly fragmented) message.
    opcode: 0x1 text, 0x8 close, 0x9 ping, 0xA pong."""
    fragments = bytearray()
    msg_opcode = None
    while True:
        b1, b2 = _recv_exact(conn, 2)
        fin = b1 & 0x80
        opcode = b1 & 0x0F
        masked = b2 & 0x80
        length = b2 & 0x7F
        if length == 126:
            (length,) = struct.unpack(">H", _recv_exact(conn, 2))
        elif length == 127:
            (length,) = struct.unpack(">Q", _recv_exact(conn, 8))
        mask = _recv_exact(conn, 4) if masked else None
        payload = bytearray(_recv_exact(conn, length)) if length else bytearray()
        if mask:
            for i in range(len(payload)):
                payload[i] ^= mask[i % 4]

        if opcode == 0x9:  # ping -> pong
            _send_frame(conn, 0xA, bytes(payload))
            continue
        if opcode == 0xA:  # pong
            continue
        if opcode == 0x8:  # close
            return (0x8, bytes(payload))
        if opcode in (0x1, 0x2):
            msg_opcode = opcode
            fragments += payload
        elif opcode == 0x0 and msg_opcode is not None:  # continuation
            fragments += payload
        if fin and msg_opcode is not None:
            return (msg_opcode, bytes(fragments))


def _send_frame(conn: socket.socket, opcode: int, payload: bytes) -> None:
    header = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header += struct.pack(">H", n)
    else:
        header.append(127)
        header += struct.pack(">Q", n)
    conn.sendall(bytes(header) + payload)


# --------------------------------------------------------------------------
# Extension hub: tracks the one connected extension + pending command replies
# --------------------------------------------------------------------------
class ExtensionHub:
    def __init__(self):
        self._lock = threading.Lock()
        self._conn = None
        self._pending = {}  # id -> {"event": Event, "response": dict|None}

    def set_connection(self, conn):
        with self._lock:
            self._conn = conn

    def clear_connection(self, conn):
        with self._lock:
            if self._conn is conn:
                self._conn = None
            for p in self._pending.values():
                if p["response"] is None:
                    p["response"] = {"ok": False, "error": "extension disconnected"}
                    p["event"].set()

    def is_connected(self) -> bool:
        with self._lock:
            return self._conn is not None

    def handle_reply(self, msg: dict):
        mid = msg.get("id")
        if not mid:
            return
        with self._lock:
            p = self._pending.get(mid)
            if p:
                p["response"] = msg
                p["event"].set()

    def send_command(self, action: str, timeout: float = CMD_TIMEOUT_DEFAULT, **fields) -> dict:
        with self._lock:
            conn = self._conn
        if conn is None:
            return {"ok": False, "error": "extension not connected (open Chrome with the AI Chat Bridge extension)"}
        mid = uuid.uuid4().hex
        entry = {"event": threading.Event(), "response": None}
        with self._lock:
            self._pending[mid] = entry
        try:
            ws_send_text(conn, json.dumps({"id": mid, "action": action, **fields}, ensure_ascii=False))
        except OSError as e:
            with self._lock:
                self._pending.pop(mid, None)
            return {"ok": False, "error": f"failed to send to extension: {e}"}
        if not entry["event"].wait(timeout):
            with self._lock:
                self._pending.pop(mid, None)
            return {"ok": False, "error": f"timeout after {timeout}s waiting for extension reply"}
        with self._lock:
            self._pending.pop(mid, None)
        return entry["response"] or {"ok": False, "error": "empty reply"}


HUB = ExtensionHub()


def heartbeat_loop(conn: socket.socket, stop: threading.Event):
    """Push a heartbeat every 15s. Incoming WebSocket traffic resets the MV3
    service-worker idle timer, keeping the extension alive during long asks."""
    while not stop.wait(15):
        try:
            ws_send_text(conn, json.dumps({"type": "heartbeat", "at": time.time()}))
        except OSError:
            return


def ws_client_loop(conn: socket.socket):
    HUB.set_connection(conn)
    print(f"[bridge] extension connected from {conn.getpeername()}", flush=True)
    stop = threading.Event()
    hb = threading.Thread(target=heartbeat_loop, args=(conn, stop), daemon=True)
    hb.start()
    try:
        while True:
            opcode, payload = ws_recv_message(conn)
            if opcode == 0x8:
                break
            if opcode != 0x1:
                continue
            try:
                msg = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue
            if msg.get("type") in ("hello", "ping", "pong"):
                continue
            HUB.handle_reply(msg)
    except (ConnectionError, OSError):
        pass
    finally:
        stop.set()
        HUB.clear_connection(conn)
        try:
            conn.close()
        except OSError:
            pass
        print("[bridge] extension disconnected", flush=True)


def open_ws_listener() -> socket.socket:
    """Bind the extension port up front, so a busy port is a loud startup failure.

    Binding in the accept thread used to leave the HTTP API running and looking
    healthy while no extension could ever connect (WinError 10013/10048).
    """
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        srv.bind((WS_HOST, WS_PORT))
    except OSError as exc:
        srv.close()
        raise OSError(
            f"cannot bind ws://{WS_HOST}:{WS_PORT}/ws ({exc}). Another program already owns that port "
            f"(on 782 it is daemon/mail_bridge); set AICB_WS_PORT to a free port and point the "
            f"extension at it (background.js DEFAULT_WS_URL / popup)") from exc
    srv.listen(5)
    return srv


def serve_ws_clients(srv: socket.socket) -> None:
    print(f"[bridge] WebSocket listening on ws://{WS_HOST}:{WS_PORT}/ws", flush=True)
    while True:
        conn, _addr = srv.accept()
        conn.settimeout(None)
        try:
            handshake_done = handle_ws_handshake(conn)
        except (ConnectionError, OSError):
            handshake_done = False
        if handshake_done:
            threading.Thread(target=ws_client_loop, args=(conn,), daemon=True).start()
        else:
            try:
                conn.close()
            except OSError:
                pass


def websocket_server():
    serve_ws_clients(open_ws_listener())


def handle_ws_handshake(conn: socket.socket) -> bool:
    conn.settimeout(10)
    data = b""
    while b"\r\n\r\n" not in data:
        chunk = conn.recv(4096)
        if not chunk:
            return False
        data += chunk
        if len(data) > 65536:
            return False
    head = data.split(b"\r\n\r\n", 1)[0].decode("latin-1")
    lines = head.split("\r\n")
    if not lines or "upgrade" not in head.lower() or "websocket" not in head.lower():
        return False
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    key = headers.get("sec-websocket-key")
    if not key:
        return False
    accept = base64.b64encode(hashlib.sha1((key + WS_MAGIC).encode()).digest()).decode()
    resp = (
        "HTTP/1.1 101 Switching Protocols\r\n"
        "Upgrade: websocket\r\n"
        "Connection: Upgrade\r\n"
        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
    )
    conn.sendall(resp.encode("latin-1"))
    conn.settimeout(None)
    return True


ALLOWED_SITES = ("chatgpt", "gemini")


def reject_site(site: str) -> str | None:
    if site and site not in ALLOWED_SITES:
        return "site must be chatgpt or gemini"
    return None


ACCOUNT_EXPR = (
    "(() => { const labels = [...document.querySelectorAll('[aria-label]')]"
    ".map(e => e.getAttribute('aria-label') || '');"
    " return labels.find(s => s.includes('@')) || ''; })()"
)
PAGE_EXPR = "(() => (document.body && document.body.innerText || '').slice(0, 800))()"


def gemini_label() -> str:
    res = HUB.send_command("eval", timeout=20, site="gemini", expression=ACCOUNT_EXPR)
    if not res.get("ok"):
        return ""
    return str((res.get("result") or {}).get("value") or "")


def gemini_page_text() -> str:
    res = HUB.send_command("eval", timeout=20, site="gemini", expression=PAGE_EXPR)
    if not res.get("ok"):
        return ""
    return str((res.get("result") or {}).get("value") or "")


NEON_PAGE_WAIT_SEC = 8.0
ASK_LOCK = threading.Lock()
ASK_QUEUE_WAIT_SEC = 30.0


def goto_neon(index: int) -> str | None:
    """Open Gemini as Google account /u/<index> and return the authorized prefix
    read from the loaded page, or None.  Waits for the label instead of a fixed
    sleep, so a slow page is not mistaken for a missing account."""
    HUB.send_command(
        "eval", timeout=15, site="gemini",
        expression=f"window.location.assign('https://gemini.google.com/u/{index}/app')",
    )
    deadline = time.time() + NEON_PAGE_WAIT_SEC
    time.sleep(1.0)
    while True:
        prefix = neon_rotation.prefix_of(gemini_label())
        if prefix or time.time() >= deadline:
            return prefix
        time.sleep(0.5)


def probe_neon_accounts() -> dict[int, str]:
    found: dict[int, str] = {}
    for index in neon_rotation.PROBE_INDEXES:
        prefix = goto_neon(index)
        if prefix:
            found[index] = prefix
    return found


def current_neon() -> str | None:
    return neon_rotation.prefix_of(gemini_label())


def switch_neon() -> str | None:
    """Move the Gemini tab to the first authorized account that is not exhausted.

    Returns the prefix actually shown on the page afterwards, or None when no
    authorized account is usable or the page cannot be confirmed.  The cached
    index map is only a hint: it is verified against the page label, and a
    mismatch (accounts signed in/out, indexes moved) forces one re-probe.
    """
    state = neon_rotation.load_state()
    found = neon_rotation.cached_found(state)
    chosen = neon_rotation.choose_index(state, found)
    if chosen is not None:
        if goto_neon(chosen[0]) == chosen[1]:
            return chosen[1]
    elif set(found.values()) >= set(neon_rotation.PREFIXES):
        return None  # cache covers every authorized account and all are exhausted
    found = probe_neon_accounts()
    neon_rotation.remember_found(state, found)
    neon_rotation.save_state(state)
    chosen = neon_rotation.choose_index(state, found)
    if chosen is None:
        return None
    return chosen[1] if goto_neon(chosen[0]) == chosen[1] else None


def wait_composer(site: str, seconds: float = 20.0) -> None:
    ready_at = time.time() + seconds
    while time.time() < ready_at:
        st = HUB.send_command("status", timeout=15, site=site)
        if (st.get("result") or {}).get("composerFound"):
            return
        time.sleep(1)


NEON_ERR_EXHAUSTED = "gemini neon quota exhausted and no other authorized account"
NEON_ERR_UNKNOWN_ACCOUNT = ("cannot identify the signed-in Gemini account (not logged in, page not ready, "
                            "or not one of the authorized Neon accounts)")
# Pinned-account (numbered) errors.  A pinned caller never gets rotated to a
# different account: it either gets the one it asked for or an explicit reason.
NEON_ERR_NUMBER_EXHAUSTED = "gemini neon account {number} is marked quota-exhausted; pick another number or wait for the TTL"
NEON_ERR_NUMBER_SIGNED_OUT = "gemini neon account {number} is not signed in on this Chrome profile (no page showed it)"
NEON_ERR_NUMBER_ONLY_GEMINI = "account only applies to site gemini"


def account_problem(site: str, account) -> str | None:
    """Reject a bad pinned account number before anything touches the browser tab.

    Returns the 400-worthy message, or None when the account is absent/valid.
    """
    if account in (None, ""):
        return None
    if site != "gemini":
        return NEON_ERR_NUMBER_ONLY_GEMINI
    try:
        neon_rotation.prefix_for_number(account)
    except (TypeError, ValueError) as exc:
        return str(exc)
    return None



def switch_neon_to(number) -> tuple[str | None, str]:
    """Move the Gemini tab to the account pinned by number (1..N).

    Unlike switch_neon() this never rotates to a different account, because the
    caller named the one it wants.  Returns (prefix, "ok") or (None, reason)
    where reason is "exhausted" or "not_signed_in".
    """
    state = neon_rotation.load_state()
    found = neon_rotation.cached_found(state)
    chosen, why = neon_rotation.pick_number(state, found, number)
    if chosen is None and why == "not_signed_in":
        found = probe_neon_accounts()
        neon_rotation.remember_found(state, found)
        neon_rotation.save_state(state)
        chosen, why = neon_rotation.pick_number(state, found, number)
    if chosen is None:
        return None, why
    if goto_neon(chosen[0]) == chosen[1]:
        return chosen[1], "ok"
    # The index map moved (accounts signed in/out): re-probe once, then retry.
    found = probe_neon_accounts()
    neon_rotation.remember_found(state, found)
    neon_rotation.save_state(state)
    chosen, why = neon_rotation.pick_number(state, found, number)
    if chosen is None:
        return None, why
    return (chosen[1], "ok") if goto_neon(chosen[0]) == chosen[1] else (None, "not_signed_in")


def prepare_neon_number(number) -> tuple[str | None, dict | None]:
    """prepare_neon for a pinned account: confirm the pinned one, never rotate."""
    prefix = neon_rotation.prefix_for_number(number)  # ValueError -> caller turns it into a 4xx
    label = int(number) if str(number).isdigit() else number
    current = current_neon()
    if not current:
        return None, {"ok": False, "error": NEON_ERR_UNKNOWN_ACCOUNT, "account": prefix}
    state = neon_rotation.load_state()
    if neon_rotation.quota_hit(gemini_page_text()):
        neon_rotation.mark_exhausted(state, current)
        neon_rotation.save_state(state)
    if current == prefix:
        if prefix in neon_rotation.active_exhausted(state):
            return None, {"ok": False, "error": NEON_ERR_NUMBER_EXHAUSTED.format(number=label), "account": prefix}
        return current, None
    shown, why = switch_neon_to(number)
    if not shown:
        template = NEON_ERR_NUMBER_EXHAUSTED if why == "exhausted" else NEON_ERR_NUMBER_SIGNED_OUT
        return None, {"ok": False, "error": template.format(number=label), "account": prefix}
    wait_composer("gemini")
    return shown, None


def prepare_neon(attempts: int) -> tuple[str | None, dict | None]:
    """Make sure the Gemini tab is on a usable authorized account BEFORE asking.

    Returns (prefix, error_response).  Runs after any fresh restart, because a
    restart always reopens the default account and would undo a switch made
    earlier.
    """
    current = current_neon()
    if not current:
        return None, {"ok": False, "error": NEON_ERR_UNKNOWN_ACCOUNT}
    state = neon_rotation.load_state()
    if neon_rotation.quota_hit(gemini_page_text()):
        neon_rotation.mark_exhausted(state, current)
        neon_rotation.save_state(state)
    if current in neon_rotation.active_exhausted(state):
        if attempts >= len(neon_rotation.PREFIXES):
            return None, {"ok": False, "error": NEON_ERR_EXHAUSTED}
        switched = switch_neon()
        if not switched:
            return None, {"ok": False, "error": NEON_ERR_EXHAUSTED}
        wait_composer("gemini")
        return switched, None
    return current, None


# --------------------------------------------------------------------------
# Server-side ask orchestration.
# The ask loop lives HERE (not in the extension) as a sequence of short
# commands, so an MV3 service-worker restart mid-generation does not kill the
# whole ask — polling just resumes after the extension reconnects, and the AI
# site keeps generating in the tab regardless.
# --------------------------------------------------------------------------
def orchestrate_ask(body: dict) -> dict:
    site = body.get("site", "")
    prompt = body.get("prompt", "")
    timeout = float(body.get("timeoutSec", CMD_TIMEOUT_DEFAULT))
    selectors = body.get("selectors")
    model = body.get("model")
    fresh = body.get("fresh")
    if fresh is None:
        fresh = True

    attempts = int(body.get("_neon_attempts") or 0)
    pinned = body.get("account")
    account_number = None
    account = None
    if pinned not in (None, ""):
        # A numbered account is a pin: gemini only, never rotated, validated up front.
        problem = account_problem(site, pinned)
        if problem:
            return {"ok": False, "error": problem}
        account_number = int(pinned)
    if fresh:
        HUB.send_command("restart", timeout=45, site=site)
        wait_composer(site, 20.0)
    if site == "gemini":
        # After the restart on purpose: a restart reopens the default account.
        if account_number is None:
            account, err = prepare_neon(attempts)
        else:
            account, err = prepare_neon_number(account_number)
        if err:
            if account_number is not None:
                err.setdefault("accountNumber", account_number)
            return err
    if model:
        mres = HUB.send_command("set_model", timeout=25, site=site, model=model, selectors=selectors)
        model_info = mres.get("result") if mres.get("ok") else {"ok": False, "error": mres.get("error")}
    else:
        model_info = None

    baseline = 0
    c = HUB.send_command("count", timeout=30, site=site, selectors=selectors)
    if c.get("ok"):
        baseline = int(c["result"].get("count", 0) or 0)

    s = HUB.send_command("send_prompt", timeout=30, site=site, prompt=prompt, selectors=selectors)
    if not s.get("ok"):
        return s
    via = s["result"].get("via", "?")
    if not s["result"].get("sent"):
        return {"ok": False, "error": "send failed: " + str(s["result"].get("error", "unknown"))}

    def result_payload(text, completed, warning=None):
        p = {
            "site": site,
            "promptChars": len(prompt),
            "replyChars": len(text),
            "text": text,
            "completed": completed,
            "model": model_info,
        }
        if account:
            p["account"] = account  # authorized prefix only, never the e-mail
        if account_number is not None:
            p["accountNumber"] = account_number
        if warning:
            p["warning"] = warning
        return p

    deadline = time.time() + timeout
    send_at = time.time()
    saw_new = False
    last_text = ""
    stable = 0
    while time.time() < deadline:
        # Adaptive polling: 1s cadence for the first 90s (fast answers come back
        # quickly), then relax to 5s for long thinking runs. The timeout is only
        # a safety cap — completion returns immediately once detected.
        time.sleep(5.0 if time.time() - send_at > 90 else 1.0)
        st = HUB.send_command("poll_state", timeout=25, site=site, selectors=selectors)
        if not st.get("ok"):
            continue  # transient (SW restart / tab navigating); keep polling
        p = st.get("result") or {}
        count = int(p.get("count", 0) or 0)
        text = p.get("text") or ""
        gen = bool(p.get("generating"))
        if count > baseline:
            saw_new = True
        # Fail fast only when nothing is generating at all.
        if not saw_new and not gen and time.time() - send_at > 20:
            return {"ok": True, "result": result_payload(
                "", False,
                f"no reply and no generating indicator within 20s (send via {via}) — prompt may not have been submitted")}
        if saw_new and not gen and text and text == last_text:
            stable += 1
            need = 3 if time.time() - send_at <= 90 else 2  # ~3s vs ~10s of stable text
            if stable >= need:
                if site == "gemini" and neon_rotation.quota_hit(text):
                    state = neon_rotation.load_state()
                    neon_rotation.mark_exhausted(state, account or current_neon())
                    neon_rotation.save_state(state)
                    if account_number is not None:
                        # Pinned account hit its wall: say so instead of rotating.
                        return {"ok": False, "error": NEON_ERR_NUMBER_EXHAUSTED.format(number=account_number),
                                "accountNumber": account_number, "result": result_payload(text, False, "quota")}
                    if attempts + 1 >= len(neon_rotation.PREFIXES) or not switch_neon():
                        return {"ok": False, "error": NEON_ERR_EXHAUSTED,
                                "result": result_payload(text, False, "quota")}
                    wait_composer(site, 20.0)
                    return orchestrate_ask({**body, "fresh": False, "_neon_attempts": attempts + 1})
                return {"ok": True, "result": result_payload(text, True)}
        else:
            stable = 0
            last_text = text

    return {"ok": True, "result": result_payload(
        last_text, False, "timeout waiting for generation to finish; returning partial/last text")}


# --------------------------------------------------------------------------
# HTTP API
# --------------------------------------------------------------------------
class ApiHandler(BaseHTTPRequestHandler):
    server_version = "AIChatBridge/1.0"

    def log_message(self, fmt, *args):  # quieter logs
        print("[http] " + fmt % args, flush=True)

    def _json(self, code: int, obj: dict):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        return self.headers.get("X-Bridge-Token", "") == TOKEN

    def _read_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return {}

    def do_GET(self):
        if self.path == "/health":
            self._json(200, {"extension_connected": HUB.is_connected(), "time": time.time()})
        else:
            self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        if not self._authorized():
            self._json(401, {"ok": False, "error": "missing/invalid X-Bridge-Token (see bridge_token.txt)"})
            return
        body = self._read_body()

        if self.path in ("/ask", "/command"):
            launched = chrome_launcher.ensure_chrome(HUB.is_connected)
            if not launched["ok"]:
                self._json(502, {"ok": False, "error": launched["error"], "launch": launched["action"]})
                return

        if self.path == "/ask":
            site = body.get("site", "")
            prompt = body.get("prompt", "")
            timeout = float(body.get("timeoutSec", CMD_TIMEOUT_DEFAULT))
            if not site or not prompt:
                self._json(400, {"ok": False, "error": "site and prompt are required"})
                return
            blocked = reject_site(site)
            if blocked:
                self._json(400, {"ok": False, "error": blocked})
                return
            if body.get("account") not in (None, ""):
                # Numbered (pinned) account: validate here so a client typo is a 400, not a tab switch.
                problem = account_problem(site, body.get("account"))
                if problem:
                    self._json(400, {"ok": False, "error": problem})
                    return
            body.pop("_neon_attempts", None)  # internal recursion counter, not a client field
            # One ask at a time: every ask drives the same shared browser tab, and an
            # account switch navigates it.  A second caller waits briefly, then gets 429.
            if not ASK_LOCK.acquire(timeout=ASK_QUEUE_WAIT_SEC):
                self._json(429, {"ok": False, "error": "bridge busy: another ask is in progress, retry later"})
                return
            try:
                # Server-side orchestration: resumable across SW restarts.
                resp = orchestrate_ask(body)
            finally:
                ASK_LOCK.release()
            self._json(200 if resp.get("ok") else 502, resp)
            return

        if self.path == "/command":
            blocked = reject_site(body.get("site", ""))
            if blocked:
                self._json(400, {"ok": False, "error": blocked})
                return
            action = body.get("action", "")
            timeout = float(body.get("timeoutSec", 60))
            fields = {k: v for k, v in body.items() if k not in ("action", "timeoutSec")}
            resp = HUB.send_command(action, timeout=timeout, **fields)
            self._json(200 if resp.get("ok") else 502, resp)
            return

        self._json(404, {"ok": False, "error": "not found"})


def main() -> int:
    try:
        ws_sock = open_ws_listener()
    except OSError as exc:
        print(f"[bridge] {exc}", flush=True)
        return 2
    threading.Thread(target=serve_ws_clients, args=(ws_sock,), daemon=True).start()
    try:
        httpd = ThreadingHTTPServer((HTTP_HOST, HTTP_PORT), ApiHandler)
    except OSError as exc:
        print(f"[bridge] cannot bind http://{HTTP_HOST}:{HTTP_PORT} ({exc}). Set AICB_HTTP_PORT.", flush=True)
        ws_sock.close()
        return 2
    print(f"[bridge] HTTP API listening on http://{HTTP_HOST}:{HTTP_PORT}", flush=True)
    print(f"[bridge] auth token (also in {TOKEN_FILE.name}): {TOKEN}", flush=True)
    print("[bridge] ready. Load the extension in Chrome, then use bridge_cli.py or curl.", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[bridge] bye", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
