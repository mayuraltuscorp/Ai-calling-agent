"""Calling: who may be called, the routes Plivo uses, and the sound of a call with fake speech."""
import asyncio
import base64
import json
import math
from array import array
from datetime import datetime

import httpx
import pytest
import websockets
from fastapi.testclient import TestClient

import caller
from agent import IST
from caller import NotCalled, PhoneCall, Plivo, why_not
from config import normalise_phone, settings
from conftest import plan
from conversation import FRAME_BYTES, UNFINISHED, Conversation, Listener, sentences
from speech import Ears, Speech, SpeechError, pcm_to_ulaw, ulaw_to_pcm

ME = "+919000000001"
LOUD = array("h", [int(8000 * math.sin(i / 3)) for i in range(FRAME_BYTES // 2)]).tobytes()


def test_phone_numbers():
    assert {normalise_phone(n) for n in ("9000000001", "09000000001", "+91 90000 00001")} == {ME}
    assert normalise_phone("12345") is None and normalise_phone("call me") is None


# ---- who may be called ----

def test_only_allowed_numbers_can_ring(monkeypatch):
    assert why_not(ME) == []
    assert "not in LIVE_ALLOWED_NUMBERS" in why_not("+919111111111")[0]
    caller.block_number(ME)
    assert "asked not to be called" in why_not(ME)[0]
    monkeypatch.setattr(settings, "live_calls_enabled", False)
    assert len(why_not(ME)) == 2


@pytest.mark.parametrize("setting, value", [("live_allowed_numbers", "*"), ("live_allowed_numbers", ""),
                                            ("live_calls_approved_by", ""), ("plivo_auth_token", "")])
def test_missing_settings_stop_the_call(monkeypatch, setting, value):
    monkeypatch.setattr(settings, setting, value)
    assert why_not(ME)


def test_calling_hours(monkeypatch):
    monkeypatch.setattr(settings, "call_window_start", 10)
    monkeypatch.setattr(settings, "call_window_end", 19)
    assert not why_not(ME, datetime(2026, 12, 28, 10, 0, tzinfo=IST))
    assert why_not(ME, datetime(2026, 12, 28, 19, 0, tzinfo=IST))


def test_ringing():
    seen = []

    def plivo(request):
        seen.append(json.loads(request.content))
        return httpx.Response(201, json={"request_uuid": "u"})

    async def go():
        line = Plivo(httpx.MockTransport(plivo))
        await line.ring(ME, "https://test.example/call/s")
        with pytest.raises(NotCalled):
            await line.ring("+919111111111", "https://test.example/call/s")
    asyncio.run(go())
    assert len(seen) == 1 and seen[0]["to"] == ME and seen[0]["answer_url"] == "https://test.example/call/s/answer"


# ---- the routes ----

def test_routes_need_the_secret_of_this_call(make_agent):
    agent = make_agent()
    call = PhoneCall(agent, None, None)
    call.address = f"https://test.example/call/{call.secret}"
    web = TestClient(call.app)
    assert web.post("/call/wrong/answer").status_code == 403 and web.post("/call/wrong/hangup").status_code == 403
    assert f"wss://test.example/call/{call.secret}/stream" in web.post(f"/call/{call.secret}/answer").text
    assert web.get("/docs").status_code == 404
    web.post(f"/call/{call.secret}/hangup", content="CallStatus=no-answer")
    assert call.done.is_set() and agent.outcome == "no_answer"


# ---- hearing ----

def test_sound_conversion_is_reversible():
    assert pcm_to_ulaw(ulaw_to_pcm(bytes(range(256)))).count(0xFF) >= 1
    sound = ulaw_to_pcm(pcm_to_ulaw(LOUD))
    assert max(abs(a - b) for a, b in zip(array("h", sound), array("h", LOUD))) < 300


def test_listener_finds_a_sentence():
    listener = Listener()
    assert listener.feed(LOUD * 25) == [] and listener.talking
    assert len(listener.feed(b"\0" * FRAME_BYTES * 40)) == 1 and not listener.talking


def test_recognised_words():
    async def go():
        found = []
        ears = Ears(found.append, lambda: None, url="ws://127.0.0.1:1")

        def say(text, sure=0.9, over=True):
            ears._handle(json.dumps({"type": "Results", "is_final": True, "speech_final": over,
                                     "channel": {"alternatives": [{"transcript": text, "confidence": sure}]}}))
        say("I run", over=False)
        say("a bakery")
        say("something", sure=0.2)
        ears._handle("not json")
        await ears.close()
        return found
    assert asyncio.run(go()) == ["I run a bakery", "[unclear] something"]


@pytest.mark.parametrize("text, unfinished", [
    ("I run a bakery and", True), ("क्योंकि", True), ("the staff is good but,", True), ("मेरी दुकान है लेकिन", True),
    ("I run a bakery.", False), ("दुकान है", False)])
def test_unfinished_sentences(text, unfinished):
    assert bool(UNFINISHED.search(text)) is unfinished


def test_sentences_start_quickly():
    assert sentences("Yes. That is a longer sentence here. And one more.") == [
        "Yes. That is a longer sentence here.", "And one more."]
    long = "That is a problem many owners describe to me, and it usually starts with the team."
    assert sentences(long) == ["That is a problem many owners describe to me,", "and it usually starts with the team."]


# ---- a whole call ----

class FakeSpeech:
    def __init__(self):
        self.said = []

    def listen(self, on_text, on_fail):
        self.on_text = on_text
        return self

    async def feed(self, pcm):
        pass

    async def finish(self, seconds=0):
        pass

    async def close(self):
        pass

    async def speak(self, text):
        self.said.append(text)
        return LOUD * 5


class FakeSocket:
    """Plays the caller: after each finished line of the agent the next words are heard."""

    def __init__(self, speech, words):
        self.speech, self.words, self.inbox, self.sent = speech, list(words), asyncio.Queue(), []

    async def receive_json(self):
        message = await self.inbox.get()
        if message is None:
            raise RuntimeError("closed")
        return message

    async def send_json(self, message):
        self.sent.append(message["event"])
        if message["event"] == "checkpoint":
            self.inbox.put_nowait({"event": "playedStream", "name": message["name"]})
            if self.words:
                word = self.words.pop(0)
                asyncio.get_running_loop().call_later(0.1, lambda: self.inbox.put_nowait(None) if word is None
                                                      else self.speech.on_text(word))


def talk(agent, words, during_thought=None):
    async def go():
        speech = FakeSpeech()
        conversation = Conversation(FakeSocket(speech, words), "st", agent, speech, 30)
        if during_thought:
            think, waiting = agent.think, [during_thought]
            loop = asyncio.get_running_loop()

            def slow(text, *args, **kwargs):
                if waiting:
                    loop.call_soon_threadsafe(speech.on_text, waiting.pop())
                return think(text, *args, **kwargs)
            agent.think = slow
        await conversation.run()
        return speech
    return asyncio.run(go())


def test_a_whole_call(make_agent):
    agent = make_agent(plan(say="Five shops is a lot to run alone.", ask="What gets stuck?"), plan(action="goodbye"))
    speech = talk(agent, ["I run five shops", "bye"])
    assert "AI assistant" in speech.said[0] and "Thank you for your time. Goodbye." in speech.said[-1]
    assert agent.outcome == "completed" and not agent.faults


def test_words_said_while_thinking_are_included(make_agent):
    agent = make_agent(plan(), plan(), plan(action="goodbye"))
    talk(agent, ["I run five shops", "bye"], during_thought="but the staff waits for me")
    assert agent.transcript[1]["text"] == "I run five shops but the staff waits for me"


def test_hanging_up_ends_the_call(make_agent):
    agent = make_agent()
    talk(agent, [None])
    assert agent.outcome == "incomplete" and not agent.faults


@pytest.mark.parametrize("failures, works", [(1, True), (2, False)])
def test_one_network_failure_does_not_silence_the_agent(failures, works):
    asked = []

    def service(request):
        asked.append(request)
        if len(asked) <= failures:
            raise httpx.ConnectError("no network")
        return httpx.Response(200, content=b"\xff" * 160)

    async def go():
        speech = Speech(httpx.MockTransport(service))
        try:
            return await speech.speak("Hello")
        finally:
            await speech.close()
    if works:
        assert len(asyncio.run(go())) == 320
    else:
        with pytest.raises(SpeechError):
            asyncio.run(go())
    assert len(asked) == 2


def test_a_service_that_only_sends_errors_is_given_up():
    async def refuse(socket):
        await socket.send(json.dumps({"type": "error", "message": "no credit"}))

    async def go():
        failed = asyncio.Event()
        async with websockets.serve(refuse, "127.0.0.1", 0) as service:
            port = service.sockets[0].getsockname()[1]
            ears = Ears(lambda text: None, failed.set, url=f"ws://127.0.0.1:{port}")
            try:
                await asyncio.wait_for(failed.wait(), 10)
            finally:
                await ears.close()
    asyncio.run(go())
