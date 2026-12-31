"""The service behind the CRM's "Call with AI" button: who gets in, what can ring, and what the CRM is told. Nothing real is called."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

import workflow
from config import settings
from crm import service
from phone.caller import block_number
from test_call import ME, FakeSpeech
from test_crm import FakeCRM, connect, lead, models
from test_workflow import Line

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
    monkeypatch.setattr(workflow, "Speech", FakeSpeech)
    monkeypatch.setattr(workflow, "Plivo", Line)
    monkeypatch.setattr(workflow, "check", ready)
    monkeypatch.setattr(workflow, "CALLS", tmp_path / "calls")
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
        monkeypatch.setattr(workflow.PhoneCall, "run", conversation)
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
    good = workflow.check
    monkeypatch.setattr(workflow, "check", missing)
    button.post("/api/call", json={"lead_id": "new", "agreed": True})
    assert "Plivo" in wait_for(button, "failed")["problem"] and not button.rung
    monkeypatch.setattr(workflow, "check", good)
    button.post("/api/call", json={"lead_id": "new", "agreed": True})
    assert wait_for(button, "finished")["problem"] == ""


def test_an_unexpected_error_does_not_block_the_next_call(button, monkeypatch):
    async def broken(*args):
        raise RuntimeError("secret detail")
    monkeypatch.setattr(workflow, "check", broken)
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


# ---- every sales executive with a button of their own ----

@pytest.fixture
def two(monkeypatch, crm):
    """Asha owns a1 and a2, Ravi owns r1 and r2."""
    monkeypatch.setattr(settings, "call_all_leads", True)
    monkeypatch.setattr(settings, "live_allowed_numbers", "")
    crm.leads = [lead("a1", 9, phone="9000000011", assigned_to="asha"), lead("a2", 8, phone="9000000012", assigned_to="asha"),
                 lead("r1", 7, phone="9000000021", assigned_to="ravi"), lead("r2", 6, phone="9000000022", assigned_to="ravi")]


def start(button, user, *lead_ids):
    return button.post("/api/run", json={"agreed": True, "user": user, "lead_ids": list(lead_ids)})


def state_of(button, user, *stages):
    for _ in range(300):
        state = button.get("/api/state", params={"user": user}).json()
        if state["stage"] in stages or not stages:
            return state
        time.sleep(0.01)
    raise AssertionError(state)


def test_two_executives_take_turns_on_one_line(button, crm, two):
    crm.leads.append(lead("a3", 5, phone="9000000013", assigned_to="asha"))
    button.hold.clear()
    assert start(button, "asha", "a1", "a2", "a3").status_code == 200
    assert state_of(button, "asha", "talking")["lead_id"] == "a1"
    assert start(button, "ravi", "r1", "r2").status_code == 200  # nobody is refused
    waits = state_of(button, "ravi", "waiting")
    assert waits["ahead"] == 1 and len(button.rung) == 1
    assert start(button, "asha", "a1").status_code == 409  # but one run each
    button.hold.set()
    asha, ravi = state_of(button, "asha", "finished"), state_of(button, "ravi", "finished")
    assert [c["lead_id"] for c in asha["run"]["calls"]] == ["a1", "a2", "a3"] and [c["lead_id"] for c in ravi["run"]["calls"]] == ["r1", "r2"]
    assert [phone[-2:] for phone in button.rung] == ["11", "12", "21", "13", "22"]  # Ravi's first turn is used to look up the leads


def test_two_calls_never_run_at_once(button, crm, two, monkeypatch):
    talk, now, most = workflow.PhoneCall.run, [], []

    async def counted(self, phone, base_url):
        now.append(phone)
        most.append(len(now))
        try:
            await talk(self, phone, base_url)
        finally:
            now.remove(phone)
    monkeypatch.setattr(workflow.PhoneCall, "run", counted)
    start(button, "asha", "a1", "a2")
    start(button, "ravi", "r1", "r2")
    state_of(button, "asha", "finished"), state_of(button, "ravi", "finished")
    assert most == [1, 1, 1, 1]


def test_nobody_calls_the_leads_of_a_colleague(button, crm, two):
    start(button, "asha", "a1", "r1", "gone")
    run = state_of(button, "asha", "finished")["run"]
    assert [c["lead_id"] for c in run["calls"]] == ["a1"] and run["left_out"] == {"assigned to somebody else": 1, "not found in the CRM": 1}
    crm.leads[3]["resolution"] = "DND"  # not told to a colleague either
    button.post("/api/call", json={"agreed": True, "user": "asha", "lead_id": "r2"})
    state = state_of(button, "asha", "failed")
    assert state["problem"] == "This lead is assigned to somebody else." and not state["name"] and len(button.rung) == 1


def test_a_lead_that_moved_to_a_colleague_during_the_run_is_not_called(button, crm, two):
    button.hold.clear()
    start(button, "asha", "a1", "a2")
    state_of(button, "asha", "talking")
    crm.leads[1]["assigned_to"] = "ravi"
    button.hold.set()
    calls = state_of(button, "asha", "finished")["run"]["calls"]
    assert "changed in the CRM" in calls[1]["problem"] and len(button.rung) == 1


def test_nobody_sees_or_stops_the_calls_of_a_colleague(button, crm, two):
    button.hold.clear()
    start(button, "asha", "a1", "a2")
    state_of(button, "asha", "talking")
    for other in ("ravi", ""):
        state = state_of(button, other)
        assert state["stage"] == "idle" and not state["talk"] and not state["name"] and state["run"] is None
        assert button.post("/api/stop", json={"user": other}).status_code == 409 and button.post("/api/end", json={"user": other}).status_code == 409
    assert button.post("/api/stop", json={"user": "asha"}).status_code == 200
    button.hold.set()
    assert "as asked" in state_of(button, "asha", "finished")["run"]["ended"] and len(button.rung) == 1


def test_who_waits_can_change_their_mind(button, crm, two):
    button.hold.clear()
    start(button, "asha", "a1")
    state_of(button, "asha", "talking")
    button.post("/api/call", json={"agreed": True, "user": "ravi", "lead_id": "r1"})
    state_of(button, "ravi", "waiting")
    assert button.post("/api/stop", json={"user": "ravi"}).status_code == 200
    button.hold.set()
    assert state_of(button, "ravi", "failed")["problem"] == "Stopped before the call." and len(button.rung) == 1


def test_an_executive_has_to_choose_the_leads(button, crm, two):
    assert button.post("/api/run", json={"agreed": True, "user": "asha"}).status_code == 422
    assert start(button, "asha").status_code == 422
    assert button.post("/api/run", json={"user": "asha", "lead_ids": ["a1"]}).status_code == 400 and not button.rung


def test_do_not_call_on_another_lead_of_the_same_person_counts(button, crm, two):
    crm.leads.append(lead("other", 1, phone="+91 90000 00011", assigned_to="ravi", resolution="DND"))
    start(button, "asha", "a1", "a2")
    run = state_of(button, "asha", "finished")["run"]
    assert [c["lead_id"] for c in run["calls"]] == ["a2"] and run["left_out"] == {"do not call": 1}


def test_it_is_kept_who_started_the_call(button, crm, two):
    import json
    start(button, "ravi", "r1")
    state_of(button, "ravi", "finished")
    assert json.loads(next(button.saved.glob("*.json")).read_text(encoding="utf-8"))["started_by"] == "ravi"


def test_a_failed_call_leaves_the_line_to_the_next_one(button, crm, two, monkeypatch):
    talk = workflow.PhoneCall.run

    async def breaks(self, phone, base_url):
        if phone.endswith("11"):
            raise RuntimeError("something unexpected")
        await talk(self, phone, base_url)
    monkeypatch.setattr(workflow.PhoneCall, "run", breaks)
    start(button, "asha", "a1")
    start(button, "ravi", "r1")
    assert "RuntimeError" in state_of(button, "asha", "failed")["problem"]
    assert state_of(button, "ravi", "finished")["run"]["called"] == 1


def test_closing_the_program_saves_the_call_and_starts_no_other(button, crm, two):
    button.hold.clear()
    start(button, "asha", "a1", "a2")
    state_of(button, "asha", "talking")
    start(button, "ravi", "r1")
    state_of(button, "ravi", "waiting")
    threading.Timer(0.3, button.hold.set).start()
    button.__exit__(None, None, None)
    assert len(button.rung) == 1 and len(crm.notes) == 1
    button.__enter__()
