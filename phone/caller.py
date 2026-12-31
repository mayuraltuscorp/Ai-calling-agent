"""Makes the phone call through Plivo.

Plivo rings the phone -> the person answers -> Plivo asks our server what to do (/call/answer) ->
Plivo opens a two-way audio stream (/call/stream) -> conversation.py talks -> we hang up.
Plivo needs a public address for that. Without PUBLIC_BASE_URL a temporary Cloudflare tunnel is opened.
"""
import asyncio
import logging
import os
import re
import secrets
import shutil
import socket
import time
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs
from xml.sax.saxutils import escape

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response, WebSocket
from starlette.websockets import WebSocketDisconnect

from brain.agent import IST, Agent
from config import DO_NOT_CALL, settings
from phone.conversation import Conversation

log = logging.getLogger(__name__)
PORT = 8011
MAX_NUMBERS = 5
NOT_ANSWERED = {"busy", "no-answer", "timeout", "failed", "cancel"}


class NotCalled(Exception):
    pass


# ---- who may be called ----

def blocked_numbers() -> set[str]:
    return set(DO_NOT_CALL.read_text(encoding="utf-8").split()) if DO_NOT_CALL.exists() else set()


def block_number(phone: str) -> None:
    DO_NOT_CALL.parent.mkdir(exist_ok=True)
    with DO_NOT_CALL.open("a", encoding="utf-8") as file:
        file.write(phone + "\n")


def why_not(phone: str | None, now: datetime | None = None) -> list[str]:
    """Reasons this number may not be called now. Empty means it may."""
    reasons = [name.upper() + " is missing in .env" for name in (
        "live_calls_approved_by", "plivo_auth_id", "plivo_auth_token", "plivo_from_number")
        if not getattr(settings, name).strip()]
    if not settings.live_calls_enabled:
        reasons.append("LIVE_CALLS_ENABLED is not true in .env")
    if settings.call_all_leads:
        if not phone:
            reasons.append("this is not an Indian mobile number")
    elif not 1 <= len(settings.allowed_numbers) <= MAX_NUMBERS:
        reasons.append(f"LIVE_ALLOWED_NUMBERS must hold 1 to {MAX_NUMBERS} mobile numbers")
    elif phone not in settings.allowed_numbers:
        reasons.append("this number is not in LIVE_ALLOWED_NUMBERS")
    if phone in blocked_numbers():
        reasons.append(f"this person asked not to be called ({DO_NOT_CALL.name})")
    if not settings.call_window_start <= (now or datetime.now(IST)).hour < settings.call_window_end:
        reasons.append(f"calls are allowed from {settings.call_window_start}:00 to {settings.call_window_end}:00")
    return reasons


# ---- Plivo ----

class Plivo:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.client = httpx.AsyncClient(
            base_url=f"https://api.plivo.com/v1/Account/{settings.plivo_auth_id}/", timeout=15, transport=transport,
            auth=(settings.plivo_auth_id, settings.plivo_auth_token))

    async def account(self) -> str:
        response = await self.client.get("")
        response.raise_for_status()
        data = response.json()
        return f"{data.get('account_type')} account, credit {data.get('cash_credits')}"

    async def ring(self, phone: str, address: str) -> None:
        """The only place that makes a phone ring. Never repeated: after a timeout it may already be ringing."""
        reasons = why_not(phone)
        if reasons:
            raise NotCalled("; ".join(reasons))
        response = await self.client.post("Call/", json={
            "from": settings.plivo_from_number.strip(), "to": phone, "ring_timeout": 40,
            "time_limit": settings.max_call_seconds, "answer_url": f"{address}/answer", "answer_method": "POST",
            "hangup_url": f"{address}/hangup", "hangup_method": "POST"})
        if response.is_error:
            raise NotCalled(f"Plivo refused the call: {response.status_code} {response.text[:300]}")

    async def hang_up(self, call_uuid: str) -> None:
        try:
            response = await self.client.delete(f"Call/{call_uuid}/")
            if response.is_error and response.status_code != 404:  # 404: they hung up first
                log.warning("Plivo did not confirm the hangup: %s", response.status_code)
        except httpx.HTTPError as error:
            log.warning("could not hang up: %s", type(error).__name__)


# ---- the call ----

class PhoneCall:
    """One call and the small web server Plivo talks to. The secret in the address exists only for this call."""

    def __init__(self, agent: Agent, speech, plivo):
        self.agent, self.speech, self.plivo = agent, speech, plivo
        self.secret = secrets.token_urlsafe(24)
        self.done, self.streaming = asyncio.Event(), False
        self.ended_here = False  # somebody pressed the button to end the call
        self.answered_at: float | None = None
        self.line: str | None = None  # Plivo's id of the call, once somebody answered
        self.seconds = 0.0
        self.timings: list[dict] = []
        self.app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
        self.app.get("/health")(self.health)
        self.app.post("/call/{secret}/answer")(self.answer)
        self.app.post("/call/{secret}/hangup")(self.hangup)
        self.app.websocket("/call/{secret}/stream")(self.stream)

    def _check(self, secret: str) -> bool:
        return secrets.compare_digest(secret.encode(), self.secret.encode())

    async def health(self):
        return {"ok": True}

    async def answer(self, secret: str):
        if not self._check(secret) or self.streaming:
            raise HTTPException(403)
        address = escape(f"{self.address}/stream".replace("https://", "wss://", 1))
        return Response('<?xml version="1.0" encoding="UTF-8"?><Response><Stream bidirectional="true" '
                        f'keepCallAlive="true" contentType="audio/x-mulaw;rate=8000">{address}</Stream></Response>',
                        media_type="application/xml")

    async def hangup(self, secret: str, request: Request):
        if not self._check(secret):
            raise HTTPException(403)
        status = parse_qs((await request.body()).decode("utf-8", "replace")).get("CallStatus", [""])[0].lower()
        if not self.streaming:
            if status in NOT_ANSWERED:
                self.agent.outcome = "no_answer"
            self.done.set()
        return {"ok": True}

    async def stream(self, socket: WebSocket, secret: str):
        if not self._check(secret) or self.streaming:
            await socket.close(1008)
            return
        self.streaming, call_id = True, None
        self.answered_at = time.monotonic()
        try:
            await socket.accept()
            start = (await socket.receive_json()).get("start") or {}
            call_id = self.line = start.get("callId")
            media = start.get("mediaFormat") or {}
            if media.get("encoding") != "audio/x-mulaw" or int(media.get("sampleRate", 0)) != 8000:
                self.agent.faults.append(f"unexpected audio format {media}")
                return
            print("Answered. The conversation is running...")
            talk = Conversation(socket, start["streamId"], self.agent, self.speech, settings.max_call_seconds - 20)
            self.timings = talk.timings
            await talk.run()
        except WebSocketDisconnect:
            pass  # hung up before a word was said
        finally:
            if call_id:  # the stream keeps the call open, so closing the stream is not enough
                await self.plivo.hang_up(call_id)
            self.seconds = time.monotonic() - self.answered_at
            self.done.set()

    async def end(self) -> None:
        """Hangs up from our side. The conversation then ends as if the caller had hung up."""
        if self.line and not self.done.is_set():
            self.ended_here = True
            await self.plivo.hang_up(self.line)

    async def run(self, phone: str, base_url: str) -> None:
        self.address = f"{base_url.rstrip('/')}/call/{self.secret}"
        await self.plivo.ring(phone, self.address)
        try:
            await asyncio.wait_for(self.done.wait(), settings.max_call_seconds + 90)
        except asyncio.TimeoutError:
            self.agent.faults.append("Plivo never reported the end of the call")


@asynccontextmanager
async def server(app: FastAPI, port: int = PORT):
    with socket.socket() as probe:  # uvicorn would end the whole program if the port is taken
        if os.name == "posix":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            raise NotCalled(f"could not start on port {port}; is another call running?") from None
    running = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    running.install_signal_handlers = lambda: None
    task = asyncio.create_task(running.serve())
    try:
        while not running.started:
            if task.done():
                raise NotCalled(f"could not start on port {port}; is another call running?")
            await asyncio.sleep(0.05)
        yield
    finally:
        running.should_exit = True
        await asyncio.gather(task, return_exceptions=True)


# ---- the public address ----

def tunnel_program() -> str | None:
    usual = Path(r"C:\Program Files (x86)\cloudflared\cloudflared.exe")
    return shutil.which("cloudflared") or (str(usual) if usual.exists() else None)


async def _reachable(host: str) -> bool:
    """Asks Cloudflare for the new name. Asking the local network too early makes it remember "no such name"."""
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            found = (await client.get("https://cloudflare-dns.com/dns-query", params={"name": host, "type": "A"},
                                      headers={"accept": "application/dns-json"})).json()
            ip = next((a["data"] for a in found.get("Answer", []) if a["type"] == 1), None)
            return bool(ip) and (await client.get(f"https://{ip}/health", headers={"host": host},
                                                  extensions={"sni_hostname": host})).status_code == 200
    except (httpx.HTTPError, ValueError):
        return False


async def _answers(address: str) -> bool:
    """Does our fixed address lead to this program? Otherwise the phone would ring and nobody would speak."""
    async with httpx.AsyncClient(timeout=5) as client:
        for _ in range(3):
            try:
                if (await client.get(f"{address.rstrip('/')}/health")).status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            await asyncio.sleep(1)
    return False


class Tunnel:
    """One run of the Cloudflare tunnel program."""

    def __init__(self, port: int):
        self.port, self.url, self.last_line = port, None, "no output"
        self.connected, self.ended = asyncio.Event(), False

    async def start(self) -> bool:
        self.process = await asyncio.create_subprocess_exec(
            tunnel_program(), "tunnel", "--url", f"http://127.0.0.1:{self.port}",
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        self.reader = asyncio.create_task(self._read())
        try:
            await asyncio.wait_for(self.connected.wait(), 20)
        except asyncio.TimeoutError:
            pass
        return bool(self.url) and not self.ended

    async def _read(self) -> None:  # keeps draining, or the program would block
        async for line in self.process.stderr:
            text = line.decode("utf-8", "replace").strip()
            match = re.search(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com", text)
            self.url = self.url or (match and match.group(0))
            if " ERR " in text or "failed" in text:
                self.last_line = text[:200]
            if self.url and "Registered tunnel connection" in text:
                self.connected.set()
        self.ended = True  # the program stopped by itself
        self.connected.set()

    async def stop(self) -> None:
        self.reader.cancel()
        await asyncio.gather(self.reader, return_exceptions=True)
        if self.process.returncode is None:
            self.process.terminate()
            await self.process.wait()


@asynccontextmanager
async def public_address(say=print, port: int = PORT):
    if settings.public_base_url:
        if not await _answers(settings.public_base_url):
            raise NotCalled(f"{settings.public_base_url} does not lead to this computer; is its tunnel running?")
        yield settings.public_base_url
        return
    opened = False
    for attempt in range(1, 4):  # Cloudflare sometimes refuses the first request
        if attempt > 1:
            say(f"That public address did not work. Trying a new one ({attempt} of 3)...")
        tunnel = Tunnel(port)
        try:
            limit = time.monotonic() + 60
            if not await tunnel.start():
                continue
            opened = True
            while not (ready := await _reachable(tunnel.url.removeprefix("https://"))) and time.monotonic() < limit:
                await asyncio.sleep(1)
            if ready:
                yield tunnel.url
                return
        finally:
            await tunnel.stop()
    if opened:
        raise NotCalled("Cloudflare gave 3 temporary addresses, but none of them could be reached. This is usually a fault at "
                        "Cloudflare: try again later, or set a fixed address as PUBLIC_BASE_URL")
    raise NotCalled(f"no public address after 3 tries; check the internet connection ({tunnel.last_line})")
