"""Calling: who may be called, the routes Plivo uses, and the sound of a call with fake speech."""
import asyncio
import json
import math
import threading
import time
from array import array
from datetime import datetime
from types import SimpleNamespace

import httpx
import pytest
import websockets
from fastapi.testclient import TestClient

from phone import caller
from brain.agent import IST, LINES, ModelError
from phone.caller import NotCalled, PhoneCall, Plivo, _answers, why_not
from config import normalise_phone, settings
from conftest import plan
from phone.conversation import FRAME_BYTES, UNFINISHED, Conversation, Listener, Piece, chunks, sentences
from phone.speech import Ears, Speech, SpeechError, pcm_to_ulaw, ulaw_to_pcm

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


def heard(*messages, forget=False):
    """Each message is a list of (word, loudness, certainty), or None for a pause: what is passed on as the caller's words?"""
    async def go():
        found, at = [], 0.0
        ears = Ears(found.append, lambda: None, url="ws://127.0.0.1:1")
        for message in messages:
            words = []
            for said in message:
                if said:
                    words.append({"word": said[0], "start": at, "end": at + 0.38, "confidence": said[2]})
                ears._levels += [said[1]] * 20 + [0.0] * 5 if said else [0.0] * 25
                at = len(ears._levels) / 50
            if forget:
                ears.forget_the_caller()
            ears._handle(json.dumps({"type": "Results", "is_final": True, "speech_final": True, "channel": {"alternatives": [
                {"transcript": " ".join(w["word"] for w in words), "confidence": 0.9, "words": words}]}}))
        await ears.close()
        return found, ears.left_out
    return asyncio.run(go())


def test_other_people_in_the_room_are_left_out():
    caller = [("my", 4000, .9), ("company", 5000, .9), ("owns", 700, .9), ("a", 600, .9), ("logistics", 5000, .9), ("firm", 3000, .9)]
    room = [("meeting", 600, .9), ("में", 400, .9), ("madam", 500, .9)]
    assert heard(caller, room, [("हाँ", 500, .3)]) == (["my company owns a logistics firm"], 4)  # soft words inside a sentence stay
    assert heard(caller, room + [None] + caller)[0][1] == "my company owns a logistics firm"
    assert heard(caller, [("हाँ", 600, .2), None] + caller)[0][1] == "my company owns a logistics firm"  # and it is no longer unclear


def test_an_uncertain_word_must_be_nearly_as_loud_as_the_caller():
    caller = [("yes", 4000, .9), ("please", 4000, .9)]
    assert heard(caller, [("हाँ", 1200, .3)], [("sure", 1600, .8)], [("हाँ", 3000, .4)])[0] == ["yes please", "sure", "हाँ"]


def test_a_caller_who_gets_softer_keeps_their_words():
    loud = [("business", 6700, .9), ("run", 6500, .9), ("for", 6600, .9)]
    softer = [("logistics", 2100, .9), ("and", 600, .4), ("supply", 1900, .9), ("chain", 1800, .8), ("management", 1200, .9)]
    assert heard(loud, softer, softer) == (["business run for"] + ["logistics and supply chain management"] * 2, 0)
    assert heard(loud, softer, [("madam", 700, .9), ("meeting", 800, .9)])[0] == ["business run for", "logistics and supply chain management"]


def voices(*parts):
    """Sound as (loudness, seconds)."""
    return b"".join(array("h", [level, -level] * (FRAME_BYTES // 4) * int(seconds * 50)).tobytes() for level, seconds in parts)


def test_the_caller_is_told_from_a_colleague():
    listener = Listener()
    listener.usual = 4000
    listener.feed(voices((3000, 1), (300, 0.3), (3000, 0.7)))
    assert listener.strong > 0.7 and not listener.only_others
    listener.last_strong -= 1
    listener.feed(voices(*[(1200, 0.4), (2000, 0.02)] * 5))  # single sounds may be as loud
    assert listener.talking and listener.strong < 0.12
    listener.last_strong = time.monotonic() - 0.7
    assert not listener.only_others  # the caller may only have become softer within the sentence
    listener.last_strong -= 0.5
    assert listener.only_others


@pytest.mark.parametrize("others, least, most", [(True, 0, 0.3), (False, 1.2, 1.7)])
def test_colleagues_who_go_on_talking_do_not_hold_up_the_answer(others, least, most):
    async def go():
        conversation = Conversation(None, "st", SimpleNamespace(wants_more=lambda text: False), None, 30)
        start = time.monotonic()

        class Noisy:  # there is a voice for one more second
            talking, only_others, last_strong = True, others, start - 1
            last_loud = property(lambda self: min(time.monotonic(), start + 1))
        conversation.listener = Noisy()
        return await conversation._whole_turn("my company owns a logistics firm"), time.monotonic() - start
    said, waited = asyncio.run(asyncio.wait_for(go(), 5))
    assert said == "my company owns a logistics firm" and least <= waited < most


def test_a_soft_caller_is_heard():
    soft = [("yes", 700, .7), ("tell", 900, .9), ("me", 600, .9)]
    assert heard(soft, soft)[0] == ["yes tell me"] * 2
    loud = [("hello", 6000, .9), ("hello", 6000, .9)]
    assert heard(loud, soft)[0] == ["hello hello"]
    assert heard(loud, soft, forget=True)[0] == ["hello hello", "yes tell me"]  # after "are you still there?"


def test_only_a_voice_like_the_callers_interrupts():
    def tone(level, frames):
        return array("h", [level, -level] * (FRAME_BYTES // 4) * frames).tobytes()
    listener = Listener()
    listener.feed(tone(4000, 50) + tone(0, 250))
    listener.feed(tone(1000, 60))  # a colleague, 5 seconds later
    assert listener.talking and listener.speech_ms == 0
    listener.feed(tone(2500, 40))
    assert listener.speech_ms >= Conversation.INTERRUPT_MS


@pytest.mark.parametrize("noise", [None, "[unclear] हाँ", "[unclear] hello sir [unclear] हाँ"])
def test_after_a_noise_the_agent_goes_on_where_it_was(make_agent, monkeypatch, noise):
    monkeypatch.setattr(Conversation, "RESUME_SECONDS", 0.3)

    async def go():
        agent, speech = make_agent(), FakeSpeech()
        socket = FakeSocket(speech, [])
        conversation = Conversation(socket, "st", agent, speech, 30)
        conversation.ears = speech.listen(conversation.heard.put_nowait, None)
        agent.opening, line = "", agent._agent_says("This is the first sentence of it. This is the second sentence of it. And is this the question?")

        async def long(text):
            speech.said.append(text)
            yield LOUD * 50  # one second
        speech.stream = long
        first = asyncio.create_task(conversation._say(line))
        await asyncio.sleep(1.2)
        conversation.interrupted.set()
        await first
        assert agent.transcript[-1]["text"].endswith("[caller interrupted]") and "clearAudio" in socket.sent
        conversation.listener.last_loud = time.monotonic()
        speech.said.clear()
        if noise:
            conversation.heard.put_nowait(noise)

        async def nothing(text, interruptible=True):
            return None if not text else await say(text, interruptible)
        say, conversation._say = conversation._say, nothing
        talk = asyncio.create_task(conversation._talk())
        while len(speech.said) < 2:
            await asyncio.sleep(0.01)
        conversation.hung_up.set()
        conversation.heard.put_nowait(None)
        await talk
        return speech.said, agent.transcript
    said, transcript = asyncio.run(asyncio.wait_for(go(), 10))
    assert said == ["This is the second sentence of it.", "And is this the question?"]
    assert transcript[-1]["speaker"] == "agent" and "interrupted" not in transcript[-1]["text"]


@pytest.mark.parametrize("text, unfinished", [
    ("I run a bakery and", True), ("क्योंकि", True), ("the staff is good but,", True), ("मेरी दुकान है लेकिन", True), ("sure sure but I had few", True), ("not", True), ("why not", False), ("I would prefer", True),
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
        return LOUD * 5

    async def stream(self, text):
        self.said.append(text)
        yield LOUD * 5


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
                if waiting:  # the pretend AI answers at once, so wait until the words have really arrived
                    arrived = threading.Event()
                    loop.call_soon_threadsafe(lambda words=waiting.pop(): (speech.on_text(words), arrived.set()))
                    arrived.wait(5)
                return think(text, *args, **kwargs)
            agent.think = slow
        await conversation.run()
        return speech
    return asyncio.run(go())


def test_a_whole_call(make_agent):
    agent = make_agent(plan(say="Five shops is a lot to run alone.", ask="What gets stuck?"), plan(action="goodbye"))
    speech = talk(agent, ["I run five shops", "bye", "no thanks, bye"])
    assert "AI assistant" in speech.said[0] and "Thank you for your time. Goodbye." in speech.said[-1]
    assert agent.outcome == "completed" and not agent.faults


def test_words_said_while_thinking_are_included(make_agent):
    agent = make_agent(plan(), plan(), plan(action="goodbye"))
    talk(agent, ["I run five shops", "bye", "no, bye"], during_thought="but the staff waits for me")
    assert agent.transcript[1]["text"] == "I run five shops but the staff waits for me"


def said_over_the_agent(agent, monkeypatch, first, then=None, early=True):
    """The caller says a few words over the agent's line, and perhaps goes on after it. Returns the seconds until the reply."""
    monkeypatch.setattr(Conversation, "HESITATION_SECONDS", 1.0)

    async def go():
        speech, thought = FakeSpeech(), []
        conversation = Conversation(FakeSocket(speech, [first]), "st", agent, speech, 30)
        if not early:
            conversation.listener.last_loud = float("inf")
            monkeypatch.setattr(Conversation, "QUIET_SECONDS", float("-inf"))
        think = agent.think
        agent.think = lambda text: (thought.append(time.monotonic()), think(text))[1]
        call = asyncio.create_task(conversation.run())
        while len(speech.said) < len(sentences(agent.opening)) or not conversation._quiet_from:
            await asyncio.sleep(0.01)
        spoken = time.monotonic()
        if then:
            asyncio.get_running_loop().call_later(0.5, speech.on_text, then)
        while not thought:
            await asyncio.sleep(0.01)
        conversation.socket.inbox.put_nowait(None)
        await call
        return thought[0] - spoken
    return asyncio.run(go())


def test_half_a_sentence_over_the_agent_waits_for_the_rest(make_agent, monkeypatch):
    agent = make_agent(plan())
    said_over_the_agent(agent, monkeypatch, "सबसे बड़े", "challenge team को संभालना है")  # from a real call
    assert agent.transcript[1]["text"] == "सबसे बड़े challenge team को संभालना है"
    agent = make_agent(plan())
    assert said_over_the_agent(agent, monkeypatch, "[unclear] सब से ज्यादा") > 0.9  # nothing more came: it is answered after all
    assert agent.transcript[1]["text"] == "[unclear] सब से ज्यादा"


@pytest.mark.parametrize("text", ["not interested", "I own a manufacturing unit", "the second one", "BSS", "tomorrow", "how much?", "नहीं"])
def test_a_clear_answer_over_the_agent_is_answered_at_once(make_agent, monkeypatch, text):
    assert said_over_the_agent(make_agent(plan()), monkeypatch, text) < 0.9


def test_a_short_answer_after_the_question_is_answered_at_once(make_agent, monkeypatch):
    assert said_over_the_agent(make_agent(plan()), monkeypatch, "steel parts", early=False) < 0.9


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


def test_sound_is_played_while_the_rest_is_still_being_made():
    async def go():
        more = asyncio.Event()

        class Slow:
            async def stream(self, text):
                yield b"\x01\x00" * 800 + b"\x02\x00" * 5
                await more.wait()
                yield b"\x02\x00" * 5
        piece = Piece(Slow(), "Hello")
        sound = chunks([piece])
        first = await asyncio.wait_for(anext(sound), 1)
        more.set()
        return first, [part async for part in sound]
    first, rest = asyncio.run(go())
    assert first == b"\x01\x00" * 800 and rest == [b"\x02\x00" * 10 + b"\0" * (FRAME_BYTES - 20)]


def test_a_voice_that_breaks_off_continues_where_it_stopped():
    class Broken(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"\x10" * 100
            raise httpx.ReadError("cut")

    answers = [httpx.Response(200, stream=Broken()), httpx.Response(200, content=b"\x10" * 160)]

    async def go():
        speech = Speech(httpx.MockTransport(lambda request: answers.pop(0)))
        try:
            return await speech.speak("Hello")
        finally:
            await speech.close()
    assert asyncio.run(go()) == ulaw_to_pcm(b"\x10" * 160)


def test_the_words_before_a_quick_answer_are_not_an_interruption(make_agent):
    async def go():
        conversation = Conversation(FakeSocket(FakeSpeech(), []), "st", make_agent(), FakeSpeech(), 30)
        conversation.listener.feed(LOUD * 50 + b"\0" * FRAME_BYTES * 25)  # one second of speech, half a second of quiet
        assert conversation.listener.talking
        conversation.listener.last_loud -= 0.5
        saying = asyncio.create_task(conversation._say("Hello there."))
        await asyncio.sleep(0.05)
        assert not conversation.listener.talking
        conversation.hung_up.set()
        await saying
    asyncio.run(go())


def test_a_quiet_voice_in_the_room_does_not_keep_the_caller_talking():
    from phone.conversation import FRAME_BYTES, Listener
    import array

    def tone(level, frames):
        return array.array("h", [level, -level] * (FRAME_BYTES // 4) * frames).tobytes()
    listener = Listener()
    assert not listener.feed(tone(4000, 50)) and listener.talking
    before = listener.last_loud
    assert listener.feed(tone(500, 40)) and listener.last_loud == before  # someone in the background
    listener = Listener()
    listener.feed(tone(500, 20))
    assert listener.talking  # a caller who speaks softly is still heard


def test_words_said_softly_after_a_loud_hello_are_passed_on():
    from phone.conversation import FRAME_BYTES, Listener
    import array

    def tone(level, frames):
        return array.array("h", [level, -level] * (FRAME_BYTES // 4) * frames).tobytes()
    listener = Listener()
    listener.feed(tone(6000, 50) + tone(0, 40))
    done = listener.feed(tone(500, 60) + tone(0, 40))
    assert sum(map(len, done)) >= FRAME_BYTES * 60


def test_silence_is_added_when_the_service_keeps_waiting():
    from phone.conversation import FRAME_BYTES, Conversation

    class Ears:
        waiting, got = True, []

        async def feed(self, sound):
            self.got.append(sound)

    async def go():
        talk = Conversation(None, "s", None, None, 60)
        talk.ears, noise = Ears(), b"\x10\x00" * (FRAME_BYTES // 2)
        await talk._to_ears(noise, [])
        await talk._to_ears(noise, [b"sentence"])
        talk.ears.waiting = False
        await talk._to_ears(noise, [b"sentence"])
        talk.ears.waiting = True  # the words came after the caller had stopped
        await talk._to_ears(noise, [])
        await talk._to_ears(noise, [])
        return talk.ears.got, noise
    got, noise = asyncio.run(go())
    assert [s == noise for s in got] == [True, True, False, True, True, False, True]  # the caller's sound always goes through
    assert not any(got[2]) and not any(got[5])


# ---- the public address ----

@pytest.fixture
def addresses(monkeypatch):
    """Temporary addresses that work or not, in this order. None: the tunnel program itself did not get one."""
    def use(*states):
        states, stopped = list(states), []

        class FakeTunnel:
            last_line = "no output"

            def __init__(self, port):
                self.works = states.pop(0)
                self.url = f"https://{'good' if self.works else 'dead'}.trycloudflare.com"

            async def start(self):
                return self.works is not None

            async def stop(self):
                stopped.append(self.url)

        async def reachable(host):
            return host.startswith("good")
        clock = iter(range(0, 100000, 25))
        monkeypatch.setattr(settings, "public_base_url", "")
        monkeypatch.setattr(caller, "Tunnel", FakeTunnel)
        monkeypatch.setattr(caller, "_reachable", reachable)
        monkeypatch.setattr(caller, "time", SimpleNamespace(monotonic=lambda: next(clock)))
        real = asyncio.sleep
        monkeypatch.setattr(caller, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": lambda seconds: real(0)}))
        return stopped
    return use


def open_address(said):
    async def go():
        async with caller.public_address(said.append) as address:
            return address
    return asyncio.run(go())


def test_a_dead_temporary_address_is_replaced_and_said(addresses):
    stopped, said = addresses(False, True), []
    assert open_address(said) == "https://good.trycloudflare.com" and len(stopped) == 2
    assert len(said) == 1 and "2 of 3" in said[0]


def test_addresses_that_never_work_are_explained(addresses):
    addresses(False, False, False)
    with pytest.raises(caller.NotCalled, match="fault at Cloudflare.*PUBLIC_BASE_URL"):
        open_address([])


def test_no_address_at_all_points_to_the_internet_connection(addresses):
    addresses(None, None, None)
    with pytest.raises(caller.NotCalled, match="check the internet connection"):
        open_address([])


def test_a_fixed_address_that_leads_nowhere_is_noticed_before_ringing(monkeypatch):
    assert open_address([]) == "https://test.example"

    async def silent(address):
        return False
    monkeypatch.setattr(caller, "_answers", silent)
    with pytest.raises(caller.NotCalled, match="does not lead to this computer"):
        open_address([])


@pytest.mark.parametrize("answers, expected", [([200], True), ([530, "down", 200], True), ([530, 530, 530], False)])
def test_the_fixed_address_is_asked_up_to_three_times(monkeypatch, answers, expected):
    asked, real_client, real_sleep = [], httpx.AsyncClient, asyncio.sleep

    def reply(request):
        asked.append(str(request.url))
        answer = answers[len(asked) - 1]
        if answer == "down":
            raise httpx.ConnectError("down")
        return httpx.Response(answer)
    monkeypatch.setattr(caller.httpx, "AsyncClient", lambda **options: real_client(transport=httpx.MockTransport(reply)))
    monkeypatch.setattr(caller.asyncio, "sleep", lambda seconds: real_sleep(0))
    assert asyncio.run(_answers("https://agent.example/")) is expected
    assert asked == ["https://agent.example/health"] * len(answers)


def resting(agent, seconds, times=1):
    """Every model is over the limit of words a minute, for so many answers."""
    think = agent.think

    def limited(text, *args, **kwargs):
        nonlocal times
        if times:
            times -= 1
            agent.models.resting = {name: time.monotonic() + seconds for name in agent.models.names}
            raise ModelError("every model is out of quota for now")
        return think(text, *args, **kwargs)
    agent.think = limited


def test_a_short_limit_of_the_ai_does_not_end_the_call(make_agent):
    agent = make_agent(plan(), plan(say="Five shops is a lot."), plan(action="goodbye"))
    resting(agent, 0.3)
    speech = talk(agent, ["I run five shops", "and two offices", "bye", "bye"])  # the second one while they wait
    said = " ".join(speech.said)
    assert LINES["moment"][0] in said and said.index(LINES["moment"][0]) < said.index("Five shops is a lot.")
    assert LINES["fault"][0] not in said and LINES["repeat"][0] not in said
    assert agent.transcript[1]["text"] == "I run five shops and two offices" and len(agent.faults) == 1
    assert LINES["moment"][0] not in [turn["text"] for turn in agent.transcript]


def test_a_long_limit_is_not_waited_for(make_agent):
    agent = make_agent(plan(action="goodbye"))
    resting(agent, 600)
    speech = talk(agent, ["I run five shops", "bye", "bye"])
    assert LINES["moment"][0] not in speech.said and LINES["repeat"][0] in " ".join(speech.said)
