"""Hearing and speaking over the phone, both through Plivo: Mayna hears, Koyal speaks."""
import asyncio
import base64
import json
import logging
import math
import re
from array import array
from collections import deque
from urllib.parse import urlencode

import httpx
import websockets

from config import settings

log = logging.getLogger(__name__)
RATE = 8000  # samples per second, 16-bit mono


class SpeechError(Exception):
    pass


# Phone networks carry 8-bit mu-law (G.711); everything else here works in 16-bit PCM.
def _decode_ulaw(byte: int) -> int:
    byte = ~byte & 0xFF
    size = (((byte & 0x0F) << 3) + 0x84 << (byte >> 4 & 7)) - 0x84
    return -size if byte & 0x80 else size


def _encode_ulaw(sample: int) -> int:
    sign, size = (0x80, -sample) if sample < 0 else (0, sample)
    size = min(size, 32635) + 0x84
    exponent = size.bit_length() - 8
    return ~(sign | exponent << 4 | size >> exponent + 3 & 0x0F) & 0xFF


_TO_PCM = [_decode_ulaw(b) for b in range(256)]
_TO_ULAW = bytes(_encode_ulaw(s - 65536 if s > 32767 else s) for s in range(65536))


def ulaw_to_pcm(data: bytes) -> bytes:
    return array("h", (_TO_PCM[b] for b in data)).tobytes()


def pcm_to_ulaw(data: bytes) -> bytes:
    return bytes(_TO_ULAW[s] for s in array("H", data))


def loudness(frame: bytes) -> float:
    samples = array("h", frame)
    return math.sqrt(sum(s * s for s in samples) / len(samples)) if samples else 0.0


# Company names in the spelling that Meera's voice pronounces correctly, from a colleague's tests. Nisha needs none.
MEERA = "6uWzc4xFj31t4jNJUaED"
SAY_AS = [(re.compile(rf"\b{word}\b", re.I), hindi) for word, hindi in (
    ("Altus Corp(oration)?", "ऐल्टस कॉर्प"), ("Altus", "ऐल्टस"))]


class Ears:
    """Live transcription of one call. Reconnects if the service drops mid-call.

    The service also hears people who talk quietly in the same room. It tells when each word was said, so words that
    were far quieter than the caller are left out. The sound itself is never changed: that would harm the caller's words."""

    UNSURE = 0.5  # below this the words are passed on marked as unclear
    # Measured with real speakers: within a sentence they often drop to a third of their loudness.
    ROOM = 0.25  # a word below this part of the caller's loudness is somebody else
    ROOM_UNSURE = 0.4  # the same for a word that the service is not sure of
    FRAME = RATE // 50  # 20 ms
    MAX_FAILURES = 4

    def __init__(self, on_text, on_fail, url: str | None = None):
        self.on_text, self.on_fail = on_text, on_fail
        query = urlencode({"model": "mayna-v1", "language": "multi", "mayna_languages": "hi,en", "encoding": "mulaw",
                           "sample_rate": RATE, "interim_results": "true", "endpointing": 400})
        self.url = url or f"wss://api.plivo.com/v1/Account/{settings.plivo_auth_id}/STT/Realtime/?{query}"
        self._socket = None
        self._waiting: deque[bytes] = deque(maxlen=150)  # audio that arrives while connecting
        self._parts: list[str] = []
        self._so_far = ""  # the same, with the words that were left out
        self._unclear = False
        self._levels: list[float] = []  # loudness of everything sent, for each 20 ms
        self._rest = b""
        self.caller, self.left_out = 1600.0, 0  # how loud the caller's words are; words of others left out so far
        self.usual = 0.0  # the same, or 0 while it is only a guess
        self.waiting = False  # words were heard, but the service has not ended the sentence yet
        self._answered = asyncio.Event()
        self._task = asyncio.create_task(self._run())

    async def _run(self) -> None:
        login = base64.b64encode(f"{settings.plivo_auth_id}:{settings.plivo_auth_token}".encode()).decode()
        failures = 0
        while failures < self.MAX_FAILURES:
            try:
                async with websockets.connect(self.url, additional_headers={"Authorization": f"Basic {login}"},
                                              open_timeout=8, close_timeout=1) as socket:
                    self._levels, self._rest = [], b""  # the service counts the time from here
                    while self._waiting:
                        await self._send(socket, self._waiting.popleft())
                    self._socket = socket
                    async for message in socket:
                        if '"Results"' in str(message):  # an error message does not mean that it works again
                            failures = 0
                        self._handle(message)
            except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as error:
                log.warning("speech to text connection: %s", type(error).__name__)
            finally:
                self._socket = None
            failures += 1
            await asyncio.sleep(0.3)
        self.on_fail()

    def _handle(self, message) -> None:
        try:
            data = json.loads(message)
            if data.get("type") == "error":
                log.warning("speech to text error: %s", str(data)[:200])
            if data.get("type") == "Results":
                words = ((data.get("channel", {}).get("alternatives") or [{}])[0].get("transcript") or "").strip()
                self.waiting = not data.get("speech_final") and (self.waiting or bool(words))
            if data.get("type") != "Results" or not (data.get("is_final") or data.get("speech_final")):
                return
            best = (data.get("channel", {}).get("alternatives") or [{}])[0]
            said = (best.get("transcript") or "").strip()
            text, sure = self._of_the_caller(best)
            text = text.strip().lstrip(".,\u0964 ")  # it may open with the last full stop
            unsure = sure is not None and float(sure) < self.UNSURE
        except (ValueError, TypeError, AttributeError):
            return
        if text:
            self._unclear = self._unclear or unsure
            if self._so_far and said.startswith(self._so_far):  # this message repeats the earlier parts
                self._parts, self._so_far = [], ""
            self._parts.append(text)
        self._so_far = f"{self._so_far} {said}".strip()
        if data.get("speech_final"):
            whole, self._parts, self._so_far = " ".join(self._parts), [], ""
            if whole:
                self.on_text(f"[unclear] {whole}" if self._unclear else whole)
                self._unclear = False
                self._answered.set()

    def _of_the_caller(self, best: dict) -> tuple[str, float | None]:
        """The text without the words of other people, and how sure the service is of it."""
        text, sure, words = best.get("transcript") or "", best.get("confidence"), best.get("words") or []
        if not text.strip(" .,?\u0964") or not all("start" in w and "end" in w for w in words) or not words:
            return text, sure
        levels = [max(self._levels[int(w["start"] * 50):int(w["end"] * 50) + 1], default=self.caller) for w in words]
        typical = sorted(levels)[-(len(levels) // 4) - 1]
        if typical > self.caller:
            self.caller += (typical - self.caller) * 0.7
        loud = [level >= self.caller * (self.ROOM if float(w.get("confidence") or 1) >= self.UNSURE else self.ROOM_UNSURE)
                for level, w in zip(levels, words)]
        if any(loud) and typical < self.caller:
            self.caller += (typical - self.caller) * 0.3
        self.usual = self.caller if any(loud) else self.usual

        surely = [w for w, near in zip(words, loud) if near]  # soft words right beside these are the caller's too
        kept = [w for w in words if any(max(w["start"] - s["end"], s["start"] - w["end"]) < 0.3 for s in surely)]
        if len(kept) == len(words):
            return text, sure
        self.left_out += len(words) - len(kept)
        known = [float(w["confidence"]) for w in kept if w.get("confidence") is not None]
        return " ".join(w.get("punctuated_word") or w.get("word") or "" for w in kept), sum(known) / len(known) if known else sure

    def forget_the_caller(self) -> None:
        """Nobody was heard for a while: perhaps a quieter person has the phone, so every voice counts again."""
        self.caller = self.usual = 0.0

    async def _send(self, socket, data: bytes) -> None:
        self._rest += data
        while len(self._rest) >= self.FRAME:
            frame, self._rest = self._rest[:self.FRAME], self._rest[self.FRAME:]
            self._levels.append(loudness(ulaw_to_pcm(frame)))
        await socket.send(data)

    async def feed(self, pcm: bytes) -> None:
        data = pcm_to_ulaw(pcm)
        if self._socket is None:
            self._waiting.append(data)
            return
        try:
            await self._send(self._socket, data)
        except websockets.WebSocketException:
            self._waiting.append(data)

    async def finish(self, seconds: float = 1.5) -> None:
        """Send silence, so the last words are recognised, and wait briefly for them."""
        self._answered.clear()
        await self.feed(b"\0" * RATE * 2)
        try:
            await asyncio.wait_for(self._answered.wait(), seconds)
        except asyncio.TimeoutError:
            pass

    async def close(self) -> None:
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)


class Speech:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None, listen_url: str | None = None):
        self.listen_url = listen_url
        self.client = httpx.AsyncClient(timeout=12.0, transport=transport,
                                        auth=(settings.plivo_auth_id, settings.plivo_auth_token))
        self._cache: dict[str, bytes] = {}

    def listen(self, on_text, on_fail) -> Ears:
        return Ears(on_text, on_fail, self.listen_url)

    async def transcribe(self, pcm: bytes) -> str:
        """One recording, for the check command. Calls use listen()."""
        found, failed = [], []
        ears = self.listen(found.append, lambda: failed.append(True))
        try:
            for start in range(0, len(pcm), RATE // 5 * 2):
                await ears.feed(pcm[start:start + RATE // 5 * 2])
            await ears.finish(12)
        finally:
            await ears.close()
        if failed:
            raise SpeechError("speech to text failed: no connection")
        return " ".join(found)

    async def speak(self, text: str) -> bytes:
        return b"".join([sound async for sound in self.stream(text)])

    async def stream(self, text: str):
        """Sound for one sentence, in parts as they are made. Repeated lines are kept in memory."""
        if text in self._cache:
            yield self._cache[text]
            return
        spoken, given = text, 0
        for pattern, replacement in SAY_AS if settings.plivo_voice_id == MEERA else ():
            spoken = pattern.sub(replacement, spoken)
        for last_try in (False, True):  # one short network failure must not end the call
            sound = b""
            try:
                async with self.client.stream(
                        "POST", f"https://api.plivo.com/v1/Account/{settings.plivo_auth_id}/TTS/",
                        json={"model_id": "koyal-v1", "voice_id": settings.plivo_voice_id, "text": spoken,
                              "output_format": {"container": "raw", "encoding": "pcm_mulaw", "sample_rate": RATE}}) as response:
                    response.raise_for_status()
                    async for part in response.aiter_bytes():
                        sound += part
                        if len(sound) > given:  # a second try continues where the first one stopped
                            new, given = sound[given:], len(sound)
                            yield ulaw_to_pcm(new)
                break
            except httpx.HTTPError as error:
                if last_try:
                    status = getattr(getattr(error, "response", None), "status_code", "")
                    raise SpeechError(f"text to speech failed: {type(error).__name__} {status}".strip()) from error
        if not sound:
            raise SpeechError("text to speech failed: no sound came back")
        if len(self._cache) >= 300:
            self._cache.pop(next(iter(self._cache)))
        self._cache[text] = ulaw_to_pcm(sound)

    async def close(self) -> None:
        await self.client.aclose()
