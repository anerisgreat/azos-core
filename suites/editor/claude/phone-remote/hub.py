"""Phone remote hub: the phone's mic feeds Claude Code's own /voice dictation.

Usage: hub.py STATE_DIR SOCKET PORT PAGE
Tools come from the environment: AZOS_EMACSCLIENT, AZOS_OPENSSL,
AZOS_PW_CAT, AZOS_PW_DUMP, AZOS_WPCTL.

Serves PAGE and a small API over HTTPS on PORT, with a self-signed
certificate made on first start. While the phone talks to a session, the
hub runs a virtual microphone, "Phone mic" (a pw-cat stream that acts as a
source, so it exists only while recording), makes it the default input,
plays the phone's audio into it, and taps
Space in the session's Emacs buffer, which starts and stops dictation in
voice mode tap. The previous default input comes back afterwards.

WebSocket /ws, after {"type": "hello", "token"}:
  {"type": "start", "session"}  make Phone mic the default, tap Space
  binary frames                 16 kHz mono s16le audio for the mic
  {"type": "stop"}              tap Space (Claude transcribes and submits)
  {"type": "cancel"}            tap Escape (Claude drops the recording)
The unix SOCKET answers {"type": "pair"} with a one-time pairing code.
"""

import asyncio
import ctypes
import hashlib
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import sys
import time

from aiohttp import WSMsgType, web

STATE_DIR, SOCKET_PATH, PORT, PAGE = sys.argv[1:5]
PORT = int(PORT)
EMACSCLIENT = os.environ["AZOS_EMACSCLIENT"]
OPENSSL = os.environ["AZOS_OPENSSL"]
PW_CAT = os.environ["AZOS_PW_CAT"]
PW_DUMP = os.environ["AZOS_PW_DUMP"]
WPCTL = os.environ["AZOS_WPCTL"]

TOKENS = os.path.join(STATE_DIR, "tokens.json")
PREVIOUS_SOURCE = os.path.join(STATE_DIR, "previous-source")
MIC = "azos-phone-mic"
CODE_SECONDS = 600
MAX_BAD_PAIRS = 10
SESSION_ID = re.compile(r"^[0-9a-f-]{8,64}$")
# Claude keeps reading the mic briefly after the stop tap.
TAIL_SECONDS = 0.6

codes = {}  # pairing code -> expiry time
bad_pairs = 0
talk = None  # the one recording: {"ws", "session", "cat"}
talk_lock = asyncio.Lock()


def log(msg):
    print(msg, flush=True)


# --- tokens and pairing ---------------------------------------------------

def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def load_tokens():
    try:
        with open(TOKENS) as f:
            return set(json.load(f))
    except (OSError, ValueError):
        return set()


def save_tokens(hashes):
    tmp = TOKENS + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(sorted(hashes), f)
    os.replace(tmp, TOKENS)


def ensure_cert():
    cert = os.path.join(STATE_DIR, "cert.pem")
    key = os.path.join(STATE_DIR, "key.pem")
    if not (os.path.exists(cert) and os.path.exists(key)):
        host = socket.gethostname()
        subprocess.run([
            OPENSSL, "req", "-x509", "-newkey", "ec",
            "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
            "-days", "3650", "-subj", f"/CN={host} phone remote",
            "-addext", f"subjectAltName=DNS:{host},DNS:{host}.local",
            "-keyout", key, "-out", cert], check=True,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.chmod(key, 0o600)
    ctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ctx.load_cert_chain(cert, key)
    return ctx


def lan_addresses():
    """The address of the default route's interface, and the hostname."""
    found = []
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))  # no packet is sent
            found.append(s.getsockname()[0])
    except OSError:
        pass
    found.append(socket.gethostname() + ".local")
    return found


async def on_socket(reader, writer):
    global bad_pairs
    try:
        line = await reader.readline()
        if json.loads(line or b"{}").get("type") == "pair":
            code = "".join(secrets.choice("23456789ABCDEFGHJKMNPQRSTUVWXYZ")
                           for _ in range(8))
            codes[code] = time.time() + CODE_SECONDS
            bad_pairs = 0
            urls = [f"https://{a}:{PORT}/#pair={code}" for a in lan_addresses()]
            writer.write((json.dumps({"code": code, "urls": urls,
                                      "minutes": CODE_SECONDS // 60}) + "\n").encode())
            await writer.drain()
    except ValueError:
        pass
    finally:
        writer.close()


# --- PipeWire ---------------------------------------------------------------

async def run(*args, timeout=5):
    proc = await asyncio.create_subprocess_exec(
        *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        return ""
    return out.decode(errors="replace")


async def node_id(name):
    try:
        for obj in json.loads(await run(PW_DUMP) or "[]"):
            if ((obj.get("info") or {}).get("props") or {}).get("node.name") == name:
                return obj["id"]
    except ValueError:
        pass
    return None


async def default_source_name():
    out = await run(WPCTL, "inspect", "@DEFAULT_AUDIO_SOURCE@")
    m = re.search(r'node\.name = "([^"]+)"', out)
    return m.group(1) if m else None


async def set_default_source(name):
    nid = await node_id(name)
    if nid is not None:
        await run(WPCTL, "set-default", str(nid))
    return nid is not None


async def use_phone_mic():
    previous = await default_source_name()
    if previous and previous != MIC:
        with open(PREVIOUS_SOURCE, "w") as f:
            f.write(previous)
    return await set_default_source(MIC)


async def restore_default_source():
    try:
        with open(PREVIOUS_SOURCE) as f:
            previous = f.read().strip()
    except OSError:
        return
    if previous and await set_default_source(previous):
        os.unlink(PREVIOUS_SOURCE)


def die_with_hub():
    """Make a child exit when the hub does, even if the hub is killed."""
    ctypes.CDLL(None, use_errno=True).prctl(1, 9)  # PR_SET_PDEATHSIG, SIGKILL


async def start_mic():
    """Start Phone mic; return its pw-cat process, or None if it never shows up."""
    cat = await asyncio.create_subprocess_exec(
        PW_CAT, "--playback", "--raw", "--format", "s16", "--rate", "16000",
        "--channels", "1", "-P",
        f'{{ media.class=Audio/Source node.name={MIC} node.description="Phone mic" '
        "audio.position=[MONO] node.autoconnect=false }", "-",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL, preexec_fn=die_with_hub)
    for _ in range(25):
        if await node_id(MIC) is not None:
            return cat
        await asyncio.sleep(0.1)
    cat.kill()
    return None


# --- Emacs ------------------------------------------------------------------

async def emacs(form):
    out = (await run(EMACSCLIENT, "--eval", form, timeout=4)).strip()
    try:
        return json.loads(out)  # a printed Lisp string reads as a JSON string
    except ValueError:
        return out


async def tap(session, key):
    return await emacs(f'(azos/claude/session-key "{session}" "{key}")') == "t"


# --- talking ----------------------------------------------------------------

async def start_talk(ws, session):
    global talk
    async with talk_lock:
        if talk is not None:
            return "another session is recording"
        if not SESSION_ID.match(session or ""):
            return "unknown session"
        cat = await start_mic()
        if cat is None:
            return "the virtual microphone did not start"
        if not await use_phone_mic():
            cat.kill()
            return "the virtual microphone is missing"
        if not await tap(session, "talk"):
            cat.kill()
            await restore_default_source()
            return "that session is not open in Emacs"
        talk = {"ws": ws, "session": session, "cat": cat}
        log(f"recording into session {session}")
        return None


async def end_talk(ws, key):
    """Stop (key "space": transcribe and submit) or cancel (key "escape")."""
    global talk
    async with talk_lock:
        if talk is None or talk["ws"] is not ws:
            return
        current, talk = talk, None
        await tap(current["session"], key)
        await asyncio.sleep(TAIL_SECONDS)
        cat = current["cat"]
        try:
            cat.stdin.close()
            await asyncio.wait_for(cat.wait(), 2)
        except (OSError, asyncio.TimeoutError):
            cat.kill()
        await restore_default_source()
        log(f"recording {'sent' if key == 'space' else 'cancelled'} for {current['session']}")


# --- HTTP -------------------------------------------------------------------

def authorized(app, token):
    return bool(token) and hash_token(token) in app["tokens"]


async def page(request):
    return web.FileResponse(PAGE, headers={"Cache-Control": "no-store"})


async def pair(request):
    global bad_pairs
    try:
        code = str((await request.json()).get("code", "")).upper()
    except ValueError:
        code = ""
    now = time.time()
    for c in [c for c, t in codes.items() if t < now]:
        del codes[c]
    if code not in codes:
        bad_pairs += 1
        if bad_pairs >= MAX_BAD_PAIRS:
            codes.clear()
        return web.json_response({"error": "unknown or expired code"}, status=403)
    del codes[code]
    token = secrets.token_urlsafe(32)
    request.app["tokens"].add(hash_token(token))
    save_tokens(request.app["tokens"])
    return web.json_response({"token": token})


async def sessions(request):
    header = request.headers.get("Authorization", "")
    if not (header.startswith("Bearer ") and authorized(request.app, header[7:])):
        return web.json_response({"error": "not paired"}, status=401)
    listed = await emacs("(azos/claude/sessions-json)")
    try:
        result = json.loads(listed) if isinstance(listed, str) else []
    except ValueError:
        result = []
    recording = talk["session"] if talk else None
    for s in result:
        s["recording"] = s["id"] == recording
    result.sort(key=lambda s: s["name"])
    return web.json_response({"sessions": result})


async def websocket(request):
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20)
    await ws.prepare(request)
    paired = False
    try:
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                if talk is not None and talk["ws"] is ws:
                    try:
                        talk["cat"].stdin.write(msg.data)
                        await talk["cat"].stdin.drain()
                    except (OSError, ConnectionError):
                        pass
                continue
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                data = json.loads(msg.data)
            except ValueError:
                continue
            kind = data.get("type")
            if kind == "hello":
                paired = authorized(request.app, data.get("token"))
                await ws.send_json({"type": "hello", "ok": paired})
                if not paired:
                    break
            elif not paired:
                break
            elif kind == "start":
                error = await start_talk(ws, data.get("session"))
                await ws.send_json({"type": "error", "message": error} if error
                                   else {"type": "recording"})
            elif kind in ("stop", "cancel"):
                await end_talk(ws, "space" if kind == "stop" else "escape")
                await ws.send_json({"type": "stopped", "sent": kind == "stop"})
    finally:
        # A phone that drops mid-recording should not submit half a prompt.
        await end_talk(ws, "escape")
    return ws


async def main():
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    os.makedirs(os.path.dirname(SOCKET_PATH), mode=0o700, exist_ok=True)
    if os.path.exists(SOCKET_PATH):
        os.unlink(SOCKET_PATH)
    # A hub that died mid-recording left Phone mic as the default input.
    await restore_default_source()
    server = await asyncio.start_unix_server(on_socket, SOCKET_PATH)
    os.chmod(SOCKET_PATH, 0o600)

    app = web.Application(client_max_size=256 * 1024)
    app["tokens"] = load_tokens()
    app.add_routes([web.get("/", page), web.post("/api/pair", pair),
                    web.get("/api/sessions", sessions), web.get("/ws", websocket)])
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    await web.TCPSite(runner, None, PORT, ssl_context=ensure_cert()).start()
    log(f"phone remote hub on port {PORT}")
    try:
        async with server:
            await server.serve_forever()
    finally:
        await restore_default_source()


asyncio.run(main())
