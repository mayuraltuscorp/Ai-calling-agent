"""The web page to start calls from: who gets in, what can ring, and what the page is told. Nothing real is called."""
import json
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

import main
from config import settings
from panel import server
from phone.caller import block_number
from test_call import ME, FakeSpeech
from test_crm import FakeCRM, connect, lead, models
from test_main import Line

EMAIL, PASSWORD = "sales@example.com", "a long password"


@pytest.fixture
def crm(monkeypatch):
    fake = FakeCRM([lead("old", 1), lead("new", 10), lead("other phone", 20, phone="9111111111"),
                    lead("done", 12, resolution="Not Interested"), lead("stopped", 13, resolution="Do Not Call")])
    monkeypatch.setattr(server, "CRM", lambda: connect(fake))
    return fake


@pytest.fixture
def page(monkeypatch, tmp_path, crm):
    async def ready(*args):
        return True
    monkeypatch.setattr(settings, "panel_email", "Sales@example.com")
    monkeypatch.setattr(settings, "panel_password", PASSWORD)
    monkeypatch.setattr(main, "Speech", FakeSpeech)
    monkeypatch.setattr(main, "Plivo", Line)
    monkeypatch.setattr(main, "check", ready)
    monkeypatch.setattr(main, "CALLS", tmp_path / "calls")
    with TestClient(server.make_app()) as client:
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


def sign_in(page, email=EMAIL, password=PASSWORD):
    return page.post("/api/sign-in", json={"email": email, "password": password})


def wait_for(page, *stages):
    for _ in range(300):
        state = page.get("/api/state").json()
        if state["stage"] in stages:
            return state
        time.sleep(0.01)
    raise AssertionError(state)


# ---- who gets in ----

def test_nothing_is_shown_or_done_without_signing_in(page, crm):
    assert page.get("/").status_code == 200 and "Rahul" not in page.get("/").text
    for method, path in (("GET", "/api/state"), ("GET", "/api/leads"), ("POST", "/api/call"), ("POST", "/api/end")):
        assert page.request(method, path, json={"lead_id": "new", "agreed": True}).status_code == 401
    assert not page.rung and not crm.seen
    page.cookies.set("panel", "guess")
    assert page.get("/api/leads").status_code == 401


def test_only_the_one_person_gets_in(page):
    assert sign_in(page, "someone@example.com").status_code == 401 and sign_in(page, password="wrong").status_code == 401
    answer = sign_in(page)
    cookie = answer.headers["set-cookie"].lower()
    assert answer.status_code == 200 and "httponly" in cookie and "samesite=strict" in cookie and "secure" not in cookie
    assert page.get("/api/state").json()["stage"] == "idle"
    page.post("/api/sign-out", json={})
    assert page.get("/api/state").status_code == 401


def test_a_signed_out_cookie_is_worthless(page):
    sign_in(page)
    stolen = page.cookies["panel"]
    page.post("/api/sign-out", json={})
    page.cookies.set("panel", stolen)
    assert page.get("/api/state").status_code == 401


def test_the_cookie_is_for_https_only_on_a_server(page):
    answer = page.post("/api/sign-in", json={"email": EMAIL, "password": PASSWORD}, headers={"x-forwarded-proto": "https"})
    assert "secure" in answer.headers["set-cookie"].lower()


def test_guessing_passwords_is_stopped(page):
    assert [sign_in(page, password=f"guess {i}").status_code for i in range(6)] == [401] * 5 + [429]
    assert sign_in(page).status_code == 429  # even the right one has to wait


def test_other_websites_cannot_press_the_button(page):
    sign_in(page)
    answer = page.post("/api/call", json={"lead_id": "new", "agreed": True}, headers={"origin": "https://evil.example"})
    assert answer.status_code == 403 and not page.rung


@pytest.mark.parametrize("email, password", [("", PASSWORD), (EMAIL, ""), (EMAIL, "short")])
def test_it_does_not_start_without_a_person_and_a_real_password(monkeypatch, capsys, email, password):
    monkeypatch.setattr(settings, "panel_email", email)
    monkeypatch.setattr(settings, "panel_password", password)
    monkeypatch.setattr("sys.stdout.reconfigure", lambda **k: None, raising=False)
    monkeypatch.setattr(server.uvicorn, "run", lambda *a, **k: pytest.fail("started"))
    assert server.run() == 1 and "PANEL_" in capsys.readouterr().out


# ---- the leads ----

def test_the_leads_come_in_the_order_of_the_command(page, crm):
    sign_in(page)
    leads = page.get("/api/leads").json()["leads"]
    assert [x["id"] for x in leads] == ["new", "old", "done"] and leads[0]["ending"] == ME[-4:]
    assert leads[0]["id"] == connect(crm).next_lead([ME])["id"]
    assert ME[3:] not in json.dumps(leads)  # only the last digits are shown
    block_number(ME)
    assert page.get("/api/leads").json() == {"leads": [], "lists": "qualified_leads"}


def test_a_crm_that_does_not_answer_is_explained(page, crm):
    sign_in(page)
    crm.error = 500
    answer = page.get("/api/leads")
    assert answer.status_code == 502 and "CRM did not answer" in answer.json()["detail"]


# ---- the call ----

def test_a_call_needs_the_agreement(page):
    sign_in(page)
    assert page.post("/api/call", json={"lead_id": "new"}).status_code == 400 and not page.rung


def test_a_call_from_the_page_is_saved_like_any_other(page, crm):
    sign_in(page)
    assert page.post("/api/call", json={"lead_id": "new", "agreed": True}).status_code == 200
    state = wait_for(page, "finished", "failed")
    assert state["stage"] == "finished" and state["name"] == "Rahul Sharma" and page.rung == [ME]
    assert state["result"]["outcome"] == "Asked us not to call" and state["result"]["saved"].startswith("CRM updated")
    assert [t["speaker"] for t in state["talk"]][:2] == ["agent", "caller"]
    assert crm.changes[0]["resolution_name"] == "Do Not Call" and len(list(page.saved.glob("*.json"))) == 1


def test_only_one_call_at_a_time(page):
    sign_in(page)
    page.hold.clear()
    page.post("/api/call", json={"lead_id": "new", "agreed": True})
    assert page.post("/api/call", json={"lead_id": "old", "agreed": True}).status_code == 409
    assert wait_for(page, "talking")["talk"]
    assert page.post("/api/call", json={"ending": ME[-4:], "agreed": True}).status_code == 409
    page.hold.set()
    wait_for(page, "finished")
    assert page.rung == [ME]


def test_a_test_call_leaves_the_crm_alone(page, crm):
    sign_in(page)
    page.post("/api/call", json={"ending": ME[-4:], "agreed": True})
    state = wait_for(page, "finished", "failed")
    assert state["stage"] == "finished" and page.rung == [ME] and not crm.seen and not crm.changes


@pytest.mark.parametrize("body, reason", [({"lead_id": "stopped"}, "asked not to be called"), ({"lead_id": "other phone"}, "LIVE_ALLOWED_NUMBERS"),
                                          ({"ending": "9999"}, "LIVE_ALLOWED_NUMBERS"), ({}, "LIVE_ALLOWED_NUMBERS")])
def test_what_may_not_ring_does_not_ring(page, body, reason):
    sign_in(page)
    page.post("/api/call", json={**body, "agreed": True})
    state = wait_for(page, "finished", "failed")
    assert state["stage"] == "failed" and reason in state["problem"] and not page.rung


def test_a_failed_check_is_explained_and_the_next_call_works(page, monkeypatch):
    async def missing(speech, plivo, phone, say):
        say("Plivo      NOT READY: 401")
        return False
    good = main.check
    monkeypatch.setattr(main, "check", missing)
    sign_in(page)
    page.post("/api/call", json={"lead_id": "new", "agreed": True})
    assert "Plivo" in wait_for(page, "failed")["problem"] and not page.rung
    monkeypatch.setattr(main, "check", good)
    page.post("/api/call", json={"lead_id": "new", "agreed": True})
    assert wait_for(page, "finished")["problem"] == ""


def test_an_unexpected_error_does_not_block_the_page(page, monkeypatch):
    async def broken(*args):
        raise RuntimeError("secret detail")
    monkeypatch.setattr(main, "check", broken)
    sign_in(page)
    page.post("/api/call", json={"lead_id": "new", "agreed": True})
    problem = wait_for(page, "failed")["problem"]
    assert "RuntimeError" in problem and "secret detail" not in problem


def test_the_call_can_be_ended_from_the_page(page, monkeypatch):
    ended = []

    async def hang_up(self, line):
        ended.append(line)
        page.hold.set()
    monkeypatch.setattr(Line, "hang_up", hang_up, raising=False)
    sign_in(page)
    assert page.post("/api/end", json={}).status_code == 409
    page.hold.clear()
    page.said = "I run a bakery"
    page.post("/api/call", json={"ending": ME[-4:], "agreed": True})
    wait_for(page, "talking")
    assert page.post("/api/end", json={}).status_code == 200 and ended == ["line-1"]
    wait_for(page, "finished")


def test_stopping_the_program_waits_for_the_result(monkeypatch, tmp_path, crm, page):
    sign_in(page)
    page.hold.clear()
    page.post("/api/call", json={"ending": ME[-4:], "agreed": True})
    wait_for(page, "talking")
    threading.Timer(0.3, page.hold.set).start()
    page.__exit__(None, None, None)
    assert len(list(page.saved.glob("*.json"))) == 1
    page.__enter__()  # the fixture closes it again


def test_a_call_in_another_window_does_not_crash_the_page(page):
    import socket
    with socket.socket() as other:
        other.bind(("127.0.0.1", 8011))
        other.listen()
        sign_in(page)
        page.post("/api/call", json={"lead_id": "new", "agreed": True})
        assert "another call" in wait_for(page, "failed")["problem"] and not page.rung
    page.post("/api/call", json={"lead_id": "new", "agreed": True})
    assert wait_for(page, "finished", "failed")["stage"] == "finished"
