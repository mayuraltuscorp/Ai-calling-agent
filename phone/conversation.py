"""Runs the sound of one phone call: listen, wait until the caller has finished, think, speak.

Plivo's audio stream: https://docs.plivo.com/docs/voice-agents/audio-streaming/concepts/audio-streaming-reference
The caller can interrupt the agent, except during the opening, which says that this is an AI.
"""
import asyncio
import base64
import logging
import re
import time
from collections import deque

from brain import rules
from brain.agent import Agent, ModelError
from phone.speech import RATE, SpeechError, loudness, pcm_to_ulaw, ulaw_to_pcm

log = logging.getLogger(__name__)

FRAME_MS = 20
FRAME_BYTES = RATE * 2 * FRAME_MS // 1000
CHUNK_BYTES = FRAME_BYTES * 5  # 100 ms
BYTES_PER_SECOND = RATE * 2
LEAD_SECONDS = 0.4  # how far ahead of real time sound is sent

# A sentence that ends in one of these is not over yet.
UNFINISHED = re.compile(
    r"(?:^|\s)(and|but|because|so|or|if|(?<!do )(?<!is )(?<!of )(?<!like )that|the|a|my|our|to|for|from|with|like|would|prefer|your|few|(?<!why )not|um+|uh+|actually|basically|aur|lekin|kyunki"
    r"|matlab|toh|ki|biggest|main|और|लेकिन|क्योंकि|मतलब|तो|कि|मगर|या|अगर)[\s,.…]*$", re.I)


def sentences(text: str) -> list[str]:
    """Pieces to voice separately, so the first one plays while the rest are being made."""
    pieces: list[str] = []
    for part in re.split(r"(?<=[.?!\u0964])\s+", text.strip()):
        if pieces and len(pieces[-1]) < 25:
            pieces[-1] += " " + part
        else:
            pieces.append(part)
    # A long first sentence is split at a comma, so the caller hears the first words sooner.
    early = re.match(r"(.{25,}?,)\s+(.{15,})", pieces[0])
    return [*early.groups(), *pieces[1:]] if early and len(pieces[0]) > 60 else pieces


class Piece:
    """One sentence being voiced. All sentences are made at the same time, and played as soon as sound arrives."""

    def __init__(self, speech, text: str):
        self.text, self.seconds = text, 0.0  # how much of it was made so far
        self.sound: asyncio.Queue = asyncio.Queue()  # parts, then None
        self.task = asyncio.create_task(self._make(speech, text))

    async def _make(self, speech, text: str) -> None:
        try:
            async for part in speech.stream(text):
                self.seconds += len(part) / BYTES_PER_SECOND
                self.sound.put_nowait(part)
        finally:
            self.sound.put_nowait(None)


async def chunks(pieces: list[Piece]):
    """The sentences one after the other, in even chunks."""
    for piece in pieces:
        rest = b""
        while (part := await piece.sound.get()) is not None:
            rest += part
            while len(rest) >= CHUNK_BYTES:
                yield rest[:CHUNK_BYTES]
                rest = rest[CHUNK_BYTES:]
        await piece.task  # raises the SpeechError, if there was one
        if rest:
            yield rest + b"\0" * (-len(rest) % FRAME_BYTES)  # partial frames sound like gaps


class Listener:
    """Notices by loudness when the caller starts and stops talking."""

    MIN_LEVEL = 400.0
    START_MS = 60
    END_MS = 700
    MIN_SPEECH_MS = 160
    MAX_MS = 25_000

    def __init__(self):
        self._partial = b""
        self._before: deque[bytes] = deque(maxlen=10)  # 200 ms, so first sounds are kept
        self._noise = 100.0
        self._voice = 0.0  # how loud the caller speaks; someone else in the room is much quieter
        self._loudest = 0.0  # the same, remembered longer
        self.usual = 0.0  # how loud the caller's words are, once the speech service has heard some
        self._strong: deque[bool] = deque(maxlen=75)  # the last 1.5 seconds: was it as loud as the caller?
        self.last_loud = self.last_strong = 0.0
        self._reset()

    def _reset(self) -> None:
        self._audio: list[bytes] = []
        self.speech_ms = self._quiet_ms = self._run_ms = self._sound_ms = 0

    @property
    def talking(self) -> bool:
        return bool(self._audio)

    @property
    def pending(self) -> bytes:
        """The sentence so far, while it is not over."""
        return b"".join(self._audio)

    @property
    def strong(self) -> float:
        """How much of the last 1.5 seconds was as loud as the caller: over 0.2 while they speak, and under 0.1
        when only somebody else in the room speaks, up to 40% as loud."""
        return sum(self._strong) / 75

    @property
    def only_others(self) -> bool:
        """The caller stopped, and somebody else goes on. A whole second, because people get softer within a sentence."""
        return self.strong < 0.12 and time.monotonic() - self.last_strong > 1.0

    def feed(self, data: bytes) -> list[bytes]:
        """Add sound; returns any utterances that just finished."""
        self._partial += data
        done = []
        while len(self._partial) >= FRAME_BYTES:
            frame, self._partial = self._partial[:FRAME_BYTES], self._partial[FRAME_BYTES:]
            finished = self._frame(frame)
            if finished:
                done.append(finished)
        return done

    def _frame(self, frame: bytes) -> bytes | None:
        level = loudness(frame)
        sound = level > max(self.MIN_LEVEL, self._noise * 3)  # perhaps the caller, softly: always passed on
        loud = sound and level > self._voice * 0.15  # surely the caller: decides when they stop
        clear = sound and level > self._loudest * 0.3  # as loud as the caller usually is: only this interrupts the agent
        self._voice = max(self._voice * 0.998, min(level, 6000.0))  # forgotten by half in 7 seconds
        self._loudest = max(self._loudest * 0.9995, min(level, 6000.0))  # in 28 seconds
        if loud:
            self.last_loud = time.monotonic()
        self._strong.append(sound and level > (self.usual * 0.45 or self._loudest * 0.3))
        if self._strong[-1]:
            self.last_strong = time.monotonic()
        if not self.talking:
            self._before.append(frame)
            self._run_ms = self._run_ms + FRAME_MS if sound else 0
            if not sound:
                self._noise = self._noise * 0.95 + level * 0.05
            if self._run_ms >= self.START_MS:
                self._audio, self._sound_ms = list(self._before), self._run_ms
                self.speech_ms = self._run_ms if clear else 0
                self._before.clear()
            return None
        self._audio.append(frame)
        self._sound_ms += FRAME_MS if sound else 0
        self.speech_ms += FRAME_MS if clear else 0
        if loud:
            self._quiet_ms = 0
        else:
            self._quiet_ms += FRAME_MS
        if self._quiet_ms >= self.END_MS or len(self._audio) * FRAME_MS >= self.MAX_MS:
            return self.flush()
        return None

    def flush(self) -> bytes | None:
        audio, speech = self.pending, self._sound_ms
        self._reset()
        return audio if speech >= self.MIN_SPEECH_MS else None


class Conversation:
    INTERRUPT_MS = 600  # a short "haan" while the agent talks is not an interruption
    SILENCE_SECONDS = 8.0
    QUIET_SECONDS = 0.5
    PAUSE_SECONDS = 1.8  # how long to wait when a sentence sounds unfinished
    HESITATION_SECONDS = 3.0  # after "so..." they are given time to go on
    RESUME_SECONDS = 2.0  # after noise cut the agent off
    MODEL_SECONDS = 25  # the free AI plan allows so many words a minute; a wait is better than the end of the call
    MAX_RETHINKS = 2

    def __init__(self, socket, stream_id: str, agent: Agent, speech, max_seconds: float):
        self.socket, self.stream_id, self.agent, self.speech = socket, stream_id, agent, speech
        self.deadline = time.monotonic() + max_seconds
        self.listener = Listener()
        self.heard: asyncio.Queue = asyncio.Queue()  # sentences, a SpeechError, or None at the end
        self.hung_up, self.interrupted, self.played = asyncio.Event(), asyncio.Event(), asyncio.Event()
        self.timings: list[dict] = []
        self._speaking, self._live, self._can_interrupt = False, True, False
        self._marks, self._quiet_from, self._voice_seconds = 0, 0.0, 0.0
        self._stopped_talking, self._ended = False, True
        self._cut = ""  # what the agent could not say, because it was cut off

    async def run(self) -> None:
        self.ears = self.speech.listen(
            self.heard.put_nowait, lambda: self.heard.put_nowait(SpeechError("speech to text stopped working")))
        reader = asyncio.create_task(self._read())
        try:
            await self._talk()
        except Exception as error:  # a person must pick up what the machine dropped
            log.exception("the call failed")
            self.agent.faults.append(f"{type(error).__name__}: {error}")
            self.agent.unanswered.append("(technical problem: the call was cut short)")
        finally:
            reader.cancel()
            await asyncio.gather(reader, return_exceptions=True)
            await self.ears.close()

    # ---- incoming sound ----

    async def _read(self) -> None:
        try:
            while True:
                message = await self.socket.receive_json()
                event = message.get("event")
                if event == "media":
                    sound = ulaw_to_pcm(base64.b64decode(message["media"]["payload"]))
                    self.listener.usual = getattr(self.ears, "usual", 0.0)
                    await self._to_ears(sound, self.listener.feed(sound))
                    if self._can_interrupt and self.listener.speech_ms >= self.INTERRUPT_MS and self.listener.strong >= 0.2:
                        self.interrupted.set()
                elif event == "playedStream" and message.get("name") == f"said-{self._marks}":
                    self.played.set()
        except asyncio.CancelledError:
            raise
        except Exception as error:  # Plivo sends no goodbye; the socket just closes
            log.info("stream ended: %s", type(error).__name__)
        self.hung_up.set()
        await self._finish_ears()  # the last words may be "don't call me again"
        self.heard.put_nowait(None)

    async def _to_ears(self, sound: bytes, finished: list[bytes]) -> None:
        if self._speaking:
            # Silence instead of our own echo; with no sound at all the service disconnects.
            self._live, parts = False, finished or [b"\0" * len(sound)]
        elif self._live:
            parts = [sound]
            # The caller stopped, but noise in the room keeps the service waiting: half a second of real silence
            # ends the sentence. It is added, so nothing the caller says is lost. Their words may arrive a little later.
            self._stopped_talking = bool(finished) or self._stopped_talking and not self.listener.speech_ms
            self._ended = self._ended and self.listener.strong < 0.2
            others = not self._ended and self.listener.only_others  # the caller stopped, and somebody else goes on
            if (self._stopped_talking or others) and getattr(self.ears, "waiting", False):
                self._stopped_talking, self._ended = False, True
                parts.append(b"\0" * RATE)
        else:  # the agent just stopped: catch up with a sentence begun over it
            self._live, parts = True, finished or [self.listener.pending or sound]
        for part in parts:
            await self.ears.feed(part)

    async def _finish_ears(self) -> None:
        last = self.listener.flush()
        if last and not self._live:
            await self.ears.feed(last)
        if time.monotonic() - self.listener.last_loud < 3:
            await self.ears.finish()

    # ---- the conversation ----

    async def _talk(self) -> None:
        agent = self.agent
        await self._say(agent.opening, interruptible=False)
        silent, begun = 0, ""
        while not agent.ended and time.monotonic() < self.deadline:
            try:
                since = time.monotonic() - max(self.listener.last_loud, self._quiet_from)  # what they waited already counts
                text = await asyncio.wait_for(self.heard.get(), max(0.2, self.HESITATION_SECONDS - since) if begun else
                                              self.RESUME_SECONDS if self._cut else self.SILENCE_SECONDS)
            except asyncio.TimeoutError:
                if self.listener.talking and time.monotonic() - self.listener.last_loud < 2 and not self.listener.only_others:
                    continue
                if begun:
                    begun = await self._answer(begun) or ""
                    continue
                if self._cut:  # nobody said anything: it was only noise
                    agent.goes_on()
                    await self._say(self._cut)
                    continue
                silent += 1
                if silent > 1:
                    break
                self.ears.forget_the_caller()
                await self._say(agent.line("still_there"))
                continue
            if text is None:
                break
            if isinstance(text, SpeechError):
                raise text
            text = await self._whole_turn(text)
            early = self.listener.last_loud < self._quiet_from - 1  # said while the agent was still talking
            if early and (rules.only_yes(text) or self.agent.is_leftover(text)):
                continue  # "haan, haan" is not an answer then
            if self._cut and "[unclear]" in text and self.agent.is_scrap(text):
                continue  # nor is a noise that sounded like a word or two
            silent = 0
            if rules.only_hesitation(text):
                if not early:
                    begun = f"{begun} {text}".strip()
                continue
            if early and not begun and self.agent.is_fragment(text):
                begun = text  # not the answer to a question they had not heard yet: they get time to go on
                continue
            begun = await self._answer(f"{begun} {text}".strip()) or ""
        await self._last_words()

    async def _answer(self, text: str) -> None:
        for attempt in range(self.MAX_RETHINKS + 1):
            heard = time.monotonic()
            quiet_since = min(self.listener.last_loud or heard, heard)
            try:
                plan = await asyncio.to_thread(self.agent.think, text)
            except ModelError as error:
                log.warning("no model answered: %s", error)
                self.agent.faults.append(str(error))
                plan = await self._after_a_moment(text)
            if attempt == self.MAX_RETHINKS or not (
                    self.listener.talking and self.listener.last_loud > heard and not self.listener.only_others
                    or not self.heard.empty()):
                break
            more = await self._whole_turn("")  # they went on talking: think again about all of it
            if not more:
                break
            text = f"{text} {more}"
        thought = time.monotonic()
        await self._say(self.agent.speak(text, plan))
        self.timings.append({"hear": round(heard - quiet_since, 2), "think": round(thought - heard, 2),
                             "voice": round(self._voice_seconds, 2), "model": self.agent.models.last,
                             "caller_level": round(getattr(self.ears, "caller", 0)), "room_words": getattr(self.ears, "left_out", 0)})

    async def _after_a_moment(self, text: str) -> dict | None:
        if not 0 < self.agent.models.next_in() <= self.MODEL_SECONDS:
            return None
        await self._say(self.agent.moment(text))
        ready = time.monotonic() + self.agent.models.next_in() + 0.2
        while time.monotonic() < ready and not self.hung_up.is_set():
            await asyncio.sleep(0.1)
        if self.hung_up.is_set():
            return None
        try:
            return await asyncio.to_thread(self.agent.think, text)
        except ModelError as error:
            self.agent.faults.append(str(error))
            return None

    async def _whole_turn(self, text: str) -> str:
        """The service splits at every short pause. Wait until the caller has really finished."""
        parts, limit = [text] if text else [], time.monotonic() + 25
        while time.monotonic() < limit:
            try:
                more = await asyncio.wait_for(self.heard.get(), 0.05)
            except asyncio.TimeoutError:
                others = self.listener.only_others  # then only the caller's own silence counts
                quiet = time.monotonic() - (self.listener.last_strong if others else self.listener.last_loud)
                unfinished = parts and (UNFINISHED.search(parts[-1]) or self.agent.wants_more(" ".join(parts)))
                if quiet < (self.PAUSE_SECONDS if unfinished else self.QUIET_SECONDS):
                    continue
                if parts or (quiet > 1.5 and (others or not self.listener.talking)):
                    break
                continue
            if not isinstance(more, str):  # the end of the call, or a fault: leave it for the main loop
                self.heard.put_nowait(more)
                break
            parts.append(more)
        return " ".join(parts)

    async def _last_words(self) -> None:
        """Someone may still say "and don't call again" over our goodbye."""
        await self._finish_ears()
        while not self.heard.empty():
            text = self.heard.get_nowait()
            if isinstance(text, str):
                self.agent.late_words(text)

    # ---- outgoing sound ----

    async def _say(self, text: str, interruptible: bool = True) -> None:
        if self.hung_up.is_set():
            return
        asked, self._cut, sent = time.monotonic(), "", 0.0
        pieces = [Piece(self.speech, piece) for piece in sentences(text)]
        sound = chunks(pieces)
        try:
            chunk = await anext(sound, None)
            self._voice_seconds = time.monotonic() - asked
            self.interrupted.clear()
            self.played.clear()
            if time.monotonic() - self.listener.last_loud > 0.4:
                self.listener.flush()  # what they just said was heard; it is not an interruption of this answer
            self._can_interrupt, self._speaking = interruptible, True
            ends = time.monotonic()  # when the sound sent so far will have been heard
            while chunk:
                ends = max(ends, time.monotonic())
                await asyncio.sleep(max(0.0, ends - time.monotonic() - LEAD_SECONDS))
                if self.hung_up.is_set() or await self._stopped(pieces, sent - (ends - time.monotonic())):
                    return
                await self._send("playAudio", media={
                    "contentType": "audio/x-mulaw", "sampleRate": RATE,
                    "payload": base64.b64encode(pcm_to_ulaw(chunk)).decode()})
                ends += len(chunk) / BYTES_PER_SECOND
                sent += len(chunk) / BYTES_PER_SECOND
                chunk = await anext(sound, None)
            self._marks += 1
            await self._send("checkpoint", streamId=self.stream_id, name=f"said-{self._marks}")
            while not (self.played.is_set() or self.hung_up.is_set()) and time.monotonic() < ends + 1.5:
                if await self._stopped(pieces, sent - (ends - time.monotonic())):
                    return
                await asyncio.sleep(0.02)
        finally:
            self._can_interrupt = self._speaking = False
            self._quiet_from = time.monotonic()
            await sound.aclose()
            for piece in pieces:
                piece.task.cancel()
            await asyncio.gather(*(piece.task for piece in pieces), return_exceptions=True)

    async def _stopped(self, pieces: list[Piece], played: float) -> bool:
        """Did the caller interrupt? Then the rest is kept, from the sentence that was being said."""
        if not self.interrupted.is_set():
            return False
        while pieces and played >= pieces[0].seconds:
            played, pieces = played - pieces[0].seconds, pieces[1:]
        self._cut = " ".join(piece.text for piece in pieces)
        await self._send("clearAudio", streamId=self.stream_id)
        self.agent.interrupted()
        return True

    async def _send(self, event: str, **fields) -> None:
        try:
            await self.socket.send_json({"event": event, **fields})
        except Exception:  # they hung up between our check and this message
            self.hung_up.set()
