"""The service behind the CRM's "Call with AI" button: who gets in, what can ring, and what the CRM is told. Nothing real is called."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

import main
from config import settings
from crm import service
from phone.caller import block_number
from test_call import ME, FakeSpeech
from test_crm import FakeCRM, connect, lead, models
from test_main import Line

KEY = "k" * 32


@pytest.fixture
def crm(monkeypatch):
    fake = FakeCRM([lead("old", 1), lead("new", 10), lead("other phone", 20, phone="9111111111"),
                    lead("done", 12, resolution="Not Interested"), lead("stopped", 13, resolution="Do Not Call")])
    monkeypatch.setattr(service, "CRM", lambda: connect(fake))
    return fake


@pytest.fixture
def button(monkeypatch, tmp_path, crm):
    async def ready(*args):
        return True
    monkeypatch.setattr(settings, "agent_key", KEY)
    monkeypatch.setattr(main, "Speech", FakeSpeech)
    monkeypatch.setattr(main, "Plivo", Line)
    monkeypatch.setattr(main, "check", ready)
    monkeypatch.setattr(main, "CALLS", tmp_path / "calls")
    with TestClient(service.make_app(), headers={"Authorization": f"Bearer {KEY}"}) as client:
        client.rung, client.hold, client.said, client.saved = [], threading.Event(), "don't call me again", tmp_path / "calls"
        client.hold.set()

        async def conversation(self, phone, base_url):
            import asyncio
            client.rung.append(phone)
            self.streaming, self.line = True, "line-1"
            self.agent.models = models("Do Not Call")
            self.agent.reply(client.said)
            while not client.hold.is_set():
                await asyncio.sleep(0.01)
            self.done.set()
        monkeypatch.setattr(main.PhoneCall, "run", conversation)
        yield client


def wait_for(button, *stages):
    for _ in range(300):
        state = button.get("/api/state").json()
        if state["stage"] in stages:
            return state
        time.sleep(0.01)
    raise AssertionError(state)


# ---- who gets in ----

@pytest.mark.parametrize("given", ["", KEY, f"Bearer {KEY}x", "Bearer ", "Bearer k", f"Basic {KEY}", "Bearer é"])
def test_nothing_is_shown_or_done_without_the_key(button, crm, given):
    for method, path in (("GET", "/api/state"), ("GET", "/api/leads"), ("POST", "/api/run"), ("POST", "/api/stop"), ("POST", "/api/call"),
                         ("POST", "/api/end")):
        answer = button.request(method, path, json={"lead_id": "new", "agreed": True}, headers={"Authorization": given.encode()})
        assert answer.status_code == 401 and KEY not in answer.text
    assert not button.rung and not crm.seen


@pytest.mark.parametrize("key", ["", "k" * 31])
def test_a_missing_or_short_key_opens_nothing(monkeypatch, capsys, button, key):
    monkeypatch.setattr(settings, "agent_key", key)
    assert button.get("/api/state", headers={"Authorization": f"Bearer {key}"}).status_code == 401
    monkeypatch.setattr("sys.stdout.reconfigure", lambda **k: None, raising=False)
    monkeypatch.setattr(service.uvicorn, "run", lambda *a, **k: pytest.fail("started"))
    assert service.run() == 1 and "AGENT_KEY" in capsys.readouterr().out


def test_it_listens_on_this_computer_only(monkeypatch, button):
    started = {}
    monkeypatch.setattr("sys.stdout.reconfigure", lambda **k: None, raising=False)
    monkeypatch.setattr(service.uvicorn, "run", lambda app, **options: started.update(options))
    assert service.run() == 0 and started["host"] == "127.0.0.1" and started["port"] == 8000


# ---- the call ----

def test_a_call_needs_the_agreement(button):
    assert button.post("/api/call", json={"lead_id": "new"}).status_code == 400 and not button.rung


def test_a_call_from_the_crm_is_saved_like_any_other(button, crm):
    assert button.post("/api/call", json={"lead_id": "new", "agreed": True}).status_code == 200
    state = wait_for(button, "finished", "failed")
    assert state["stage"] == "finished" and state["name"] == "Rahul Sharma" and state["lead_id"] == "new" and button.rung == [ME]
    assert state["result"]["outcome"] == "Asked us not to call" and state["result"]["saved"].startswith("CRM updated")
    assert [t["speaker"] for t in state["talk"]][:2] == ["agent", "caller"]
    assert crm.changes[0]["resolution_name"] == "Do Not Call" and len(list(button.saved.glob("*.json"))) == 1


def test_only_one_call_at_a_time(button):
    button.hold.clear()
    button.post("/api/call", json={"lead_id": "new", "agreed": True})
    assert button.post("/api/call", json={"lead_id": "old", "agreed": True}).status_code == 409
    assert wait_for(button, "talking")["talk"]
    assert button.post("/api/call", json={"lead_id": "new", "agreed": True}).status_code == 409
    button.hold.set()
    wait_for(button, "finished")
    assert button.rung == [ME]


@pytest.mark.parametrize("body", [{"agreed": True}, {"lead_id": "", "agreed": True}, {"lead_id": None, "agreed": True}])
def test_a_call_needs_a_lead(button, body):
    assert button.post("/api/call", json=body).status_code == 422 and button.get("/api/state").json()["stage"] == "idle"


def test_a_blocked_number_does_not_ring(button):
    block_number(ME)
    button.post("/api/call", json={"lead_id": "new", "agreed": True})
    assert "asked not to be called" in wait_for(button, "failed")["problem"] and not button.rung


def test_a_crm_that_does_not_answer_is_explained(button, crm):
    crm.error = 500
    button.post("/api/call", json={"lead_id": "new", "agreed": True})
    state = wait_for(button, "failed")
    assert state["problem"] and "Unexpected" not in state["problem"] and not button.rung


@pytest.mark.parametrize("lead_id, reason", [("stopped", "asked not to be called"), ("other phone", "LIVE_ALLOWED_NUMBERS")])
def test_what_may_not_ring_does_not_ring(button, lead_id, reason):
    button.post("/api/call", json={"lead_id": lead_id, "agreed": True})
    state = wait_for(button, "finished", "failed")
    assert state["stage"] == "failed" and reason in state["problem"] and not button.rung


def test_a_failed_check_is_explained_and_the_next_call_works(button, monkeypatch):
    async def missing(speech, plivo, phone, say):
        say("Plivo      NOT READY: 401")
        return False
    good = main.check
    monkeypatch.setattr(main, "check", missing)
    button.post("/api/call", json={"lead_id": "new", "agreed": True})
    assert "Plivo" in wait_for(button, "failed")["problem"] and not button.rung
    monkeypatch.setattr(main, "check", good)
    button.post("/api/call", json={"lead_id": "new", "agreed": True})
    assert wait_for(button, "finished")["problem"] == ""


def test_an_unexpected_error_does_not_block_the_next_call(button, monkeypatch):
    async def broken(*args):
        raise RuntimeError("secret detail")
    monkeypatch.setattr(main, "check", broken)
    button.post("/api/call", json={"lead_id": "new", "agreed": True})
    problem = wait_for(button, "failed")["problem"]
    assert "RuntimeError" in problem and "secret detail" not in problem


def test_the_call_can_be_ended_from_the_crm(button, monkeypatch):
    ended = []

    async def hang_up(self, line):
        ended.append(line)
        button.hold.set()
    monkeypatch.setattr(Line, "hang_up", hang_up, raising=False)
    assert button.post("/api/end", json={}).status_code == 409
    button.hold.clear()
    button.said = "I run a bakery"
    button.post("/api/call", json={"lead_id": "new", "agreed": True})
    wait_for(button, "talking")
    assert button.post("/api/end", json={}).status_code == 200 and ended == ["line-1"]
    wait_for(button, "finished")


def test_stopping_the_program_waits_for_the_result(monkeypatch, tmp_path, crm, button):
    button.hold.clear()
    button.post("/api/call", json={"lead_id": "new", "agreed": True})
    wait_for(button, "talking")
    threading.Timer(0.3, button.hold.set).start()
    button.__exit__(None, None, None)
    assert len(list(button.saved.glob("*.json"))) == 1
    button.__enter__()  # the fixture closes it again


def test_a_call_in_another_window_does_not_crash_the_service(button):
    import socket
    with socket.socket() as other:
        other.bind(("127.0.0.1", 8011))
        other.listen()
        button.post("/api/call", json={"lead_id": "new", "agreed": True})
        assert "another call" in wait_for(button, "failed")["problem"] and not button.rung
    button.post("/api/call", json={"lead_id": "new", "agreed": True})
    assert wait_for(button, "finished", "failed")["stage"] == "finished"


# ---- a run through every lead ----

@pytest.fixture
def three(monkeypatch, crm):
    monkeypatch.setattr(settings, "call_all_leads", True)
    monkeypatch.setattr(settings, "live_allowed_numbers", "")
    crm.leads = [lead("a", 3, phone="9000000003"), lead("b", 2, phone="9000000002"), lead("c", 1),
                 lead("stop", 4, phone="9000000004", resolution="DND")]


def test_the_crm_can_have_everyone_called(button, crm, three):
    waiting = button.get("/api/leads").json()
    assert [x["lead_id"] for x in waiting["waiting"]] == ["a", "b", "c"] and waiting["left_out"] == {"do not call": 1}
    assert "phone" not in waiting["waiting"][0] and not button.rung
    assert button.post("/api/run", json={}).status_code == 400
    assert button.post("/api/run", json={"agreed": True, "most": 0}).status_code == 422
    assert button.post("/api/run", json={"agreed": True}).status_code == 200
    state = wait_for(button, "finished", "failed")
    run = state["run"]
    assert state["stage"] == "finished" and [phone[-1] for phone in button.rung] == ["3", "2", "1"]
    assert (run["total"], run["called"], run["ended"], run["left_out"]) == (3, 3, "Done: 3 of 3 called.", {"do not call": 1})
    assert [x["lead_id"] for x in run["calls"]] == ["a", "b", "c"] and run["calls"][0]["result"]["outcome"] == "Asked us not to call"
    assert len(crm.notes) == 3


def test_a_run_can_be_stopped_and_nothing_else_starts_meanwhile(button, crm, three):
    assert button.post("/api/stop").status_code == 409
    button.hold.clear()
    button.post("/api/run", json={"agreed": True})
    assert wait_for(button, "talking")["lead_id"] == "a"
    for path, body in (("/api/run", {"agreed": True}), ("/api/call", {"lead_id": "b", "agreed": True})):
        assert button.post(path, json=body).status_code == 409
    assert button.post("/api/stop").status_code == 200 and button.get("/api/state").json()["run"]["stopping"]
    button.hold.set()
    state = wait_for(button, "finished")
    assert len(button.rung) == 1 and "as asked" in state["run"]["ended"] and not state["run"]["stopping"]
    button.post("/api/run", json={"agreed": True, "most": 1})  # the next run goes on with the others
    assert wait_for(button, "finished")["run"]["calls"][0]["lead_id"] == "b" and len(button.rung) == 2


def test_stopping_the_program_ends_the_run_after_the_call(button, crm, three):
    button.hold.clear()
    button.post("/api/run", json={"agreed": True})
    wait_for(button, "talking")
    threading.Timer(0.3, button.hold.set).start()
    button.__exit__(None, None, None)
    assert len(button.rung) == 1 and len(crm.notes) == 1
    button.__enter__()


def test_a_run_that_cannot_start_says_why(button, crm, three):
    crm.error = 401
    assert button.get("/api/leads").status_code == 502
    button.post("/api/run", json={"agreed": True})
    state = wait_for(button, "failed")
    assert "Invalid or paused" in state["run"]["ended"] and not button.rung


def test_a_single_call_after_a_run_shows_no_run(button, crm, three):
    button.post("/api/run", json={"agreed": True, "most": 1})
    wait_for(button, "finished")
    button.post("/api/call", json={"lead_id": "b", "agreed": True})
    state = wait_for(button, "finished")
    assert state["run"] is None and state["lead_id"] == "b"
