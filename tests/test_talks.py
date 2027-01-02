"""python check_talks.py, with a pretend AI: a good talk passes, and a bad one is noticed."""
import json

import httpx
import pytest

import check_talks
from brain.agent import Models
from conftest import plan

GOOD = {  # the caller's words: the answer of the AI
    "yes please go on": plan(ask="What does your company do?"),
    "my company makes medicines": plan(say="That needs care.", ask="What is your biggest challenge?", notes={"business": "medicines"}),
    "it is difficult": plan(action="overview", say="That takes a lot of time.", notes={"problem": "work flow"}),
    "where is your company": plan(say="Our office is in Goregaon East, Mumbai.", facts=["office"]),
    "the second one": plan(action="offer", say=""),
    "yes I am free on": plan(action="meeting", when=f"{check_talks.DAY:%Y-%m-%dT%H:%M}"),
    "who will take": plan(action="meeting", say="It is a live session with CA Manan Vasa's team.", facts=["bss_orientation"]),
    "can I bring": plan(say="Yes, your partner can join as well.", facts=["bss_orientation"]),
    "yes, tell me": plan(ask="What does your business do?"),
    "we run a few": plan(say="That is a lot of work.", ask="What is your biggest challenge?", notes={"business": "stores"}),
    "not interested": plan(action="not_interested"),
}


def models(good=GOOD):
    def answer(request):
        words = json.loads(request.content)["messages"][-1]["content"].split("The caller now says:")[1]
        found = next((answer for start, answer in good.items() if start in words), plan(say="I see."))
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(found)}}]})
    return Models(httpx.MockTransport(answer))


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(check_talks, "PAUSE", 0)
    monkeypatch.setattr("sys.stdout.reconfigure", lambda **k: None, raising=False)


@pytest.mark.parametrize("name", ["sale", "refusal", "reminder"])
def test_a_good_talk_passes(name):
    found = check_talks.checks(name, check_talks.talk(name, models()))
    assert all(found.values()), [what for what, fine in found.items() if not fine]


def test_a_bad_talk_is_noticed():
    found = check_talks.checks("sale", check_talks.talk("sale", models({**GOOD, "yes I am free on": plan(say="Fine.")})))
    assert not all(found.values())


def test_it_waits_when_the_words_of_this_minute_are_used_up():
    good, busy = models().client, [True, True]
    def answer(request):
        if busy:
            busy.pop()
            return httpx.Response(429, headers={"retry-after": "0.01"}, json={})
        return good.send(good.build_request("POST", "chat/completions", content=request.content))
    assert check_talks.talk("refusal", Models(httpx.MockTransport(answer))).outcome == "not_interested"


def test_it_says_when_the_ai_did_not_answer(monkeypatch, capsys):
    real = check_talks.talk
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    monkeypatch.setattr(check_talks, "talk", lambda name: real(name, Models(httpx.MockTransport(lambda request: httpx.Response(401)))))
    monkeypatch.setattr("sys.argv", ["check_talks.py", "sale"])
    assert check_talks.main() == 1 and "NOT CHECKED  sale" in capsys.readouterr().out
    monkeypatch.setattr("sys.argv", ["check_talks.py", "something"])
    assert check_talks.main() == 1 and "python check_talks.py" in capsys.readouterr().out
