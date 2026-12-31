"""python main.py --watch: a lead is called when somebody sets "AI Call" to "Call now" in the CRM. Nothing real is called."""
import asyncio
import json

import httpx
import pytest

import workflow
from config import settings
from phone import caller
from test_call import FakeSpeech
from test_crm import FakeCRM, connect, lead, models
from test_workflow import Line

FIELD = "ai_call_1a2b3c"  # the CRM adds a code to the names of its fields


def person(number, wish="Call now", **changes):
    return lead(f"lead {number}", number, phone=f"900000000{number}", custom_data={FIELD: wish, "company_name": "Shah Textiles"}, **changes)


class FieldCRM(FakeCRM):
    """Keeps the fields of each lead, as the real one does. deaf: it says ok and changes nothing."""
    deaf = False

    def __init__(self, leads):
        super().__init__(leads)
        self.shown = []  # (lead, value) in the order the CRM got them

    def __call__(self, request):
        lead_id = request.url.path.split("/")[-1]
        fields = request.method == "PATCH" and json.loads(request.content).get("custom_data")
        if fields and FIELD in fields:
            self.shown.append((lead_id[-1], fields[FIELD]))
            if not self.deaf:
                next(x for x in self.leads if x["id"] == lead_id)["custom_data"].update(fields)
            return httpx.Response(200, json={"ok": True})
        self.custom = next((x["custom_data"] for x in self.leads if x["id"] == lead_id), {})
        return super().__call__(request)


@pytest.fixture
def watch(monkeypatch, tmp_path):
    """Watches the CRM for some rounds. on_call(phone, desk) can change things while somebody is on the phone."""
    async def ready(*args):
        return True
    monkeypatch.setattr(settings, "call_all_leads", True)
    monkeypatch.setattr(settings, "live_allowed_numbers", "")
    monkeypatch.setattr(workflow, "Speech", FakeSpeech)
    monkeypatch.setattr(workflow, "Plivo", Line)
    monkeypatch.setattr(workflow, "check", ready)
    monkeypatch.setattr(workflow, "CALLS", tmp_path / "calls")

    def start(server, typed="yes", rounds=3, on_call=lambda phone, desk: None):
        rung, desk, crm = [], workflow.Terminal(), connect(server)
        look = crm.wishes

        def wishes():
            start.rounds += 1
            desk.stopping = start.rounds > rounds
            return look()

        async def conversation(self, phone, base_url):
            rung.append(phone[-1])
            assert server.shown[-1:] == [(phone[-1], "Calling")] or not server.shown  # shown before the phone rings
            on_call(phone, desk)
            self.agent.models = models("Not Interested")
            self.agent.outcome = "not_interested"
            self.agent.transcript.append({"speaker": "caller", "text": "No thank you, I do not want this."})
        start.rounds, crm.wishes = 0, wishes
        monkeypatch.setattr(workflow.PhoneCall, "run", conversation)
        monkeypatch.setattr("builtins.input", lambda prompt: typed)
        start.end = asyncio.run(workflow.watch(crm, desk, every=0))
        return "".join(rung)
    return start


def test_a_lead_set_to_call_now_is_called_once_and_updated(watch):
    server = FieldCRM([person(1), person(2, ""), person(3, "Done"), person(4, "Not called")])
    assert watch(server) == "1" and watch.end == "Stopped. 1 called."
    assert server.shown == [("1", "Calling"), ("1", "Done")]
    assert server.changes == [{"resolution_name": "Not Interested"}] and len(server.notes) == 1
    assert server.leads[0]["custom_data"]["company_name"] == "Shah Textiles"  # the other fields stay


def test_a_lead_that_was_called_before_can_be_called_again(watch):
    assert watch(FieldCRM([person(1, " call now ", resolution="Scheduled", next_follow_up_at="2099-01-01T09:00:00Z")])) == "1"


def test_nothing_rings_without_a_yes(watch):
    server = FieldCRM([person(1)])
    assert watch(server, typed="no") == "" and watch.end == "Nothing was called." and not server.shown


@pytest.mark.parametrize("changes, setting, reason", [
    ({"resolution": "DND"}, {}, "do not call"),
    ({"notes": ["DO NOT CALL THIS PERSON AGAIN. x [ref call-2]"]}, {}, "do not call"),
    ({}, {"call_all_leads": False, "live_allowed_numbers": "9000000009"}, "not in LIVE_ALLOWED_NUMBERS"),
    ({}, {"live_calls_enabled": False}, "LIVE_CALLS_ENABLED"),
    ({}, {"call_window_start": 0, "call_window_end": 0}, "calls are allowed from")])
def test_who_may_not_be_called_does_not_ring_and_the_crm_says_why(watch, monkeypatch, changes, setting, reason):
    for name, value in setting.items():
        monkeypatch.setattr(settings, name, value)
    server = FieldCRM([person(1, **changes)])
    assert watch(server) == "" and server.shown == [("1", "Not called")]
    assert len(server.notes) == 1 and server.notes[0].startswith("AI assistant: not called.") and reason in server.notes[0]


def test_a_number_that_asked_not_to_be_called_does_not_ring(watch):
    caller.block_number("+919000000001")
    server = FieldCRM([person(1)])
    assert watch(server) == "" and server.shown == [("1", "Not called")]


def test_nobody_rings_if_the_crm_does_not_take_the_change(watch):
    """Else the same person would be called every 15 seconds."""
    server = FieldCRM([person(1)])
    server.deaf = True
    assert watch(server) == "" and not server.notes


def test_the_crm_may_be_away_for_a_while(watch, capsys):
    server = FieldCRM([person(1)])
    look = server.__class__.__call__

    class Away(FieldCRM):
        def __call__(self, request):
            return httpx.Response(500, json={"ok": False, "error": "down"}) if watch.rounds < 3 else look(self, request)
    away = Away([person(1)])
    assert watch(away) == "1" and capsys.readouterr().out.count("down") == 1


def test_whoever_changes_their_mind_during_another_call_is_not_called(watch):
    server = FieldCRM([person(1), person(2)])

    def on_call(phone, desk):
        server.leads[1]["custom_data"][FIELD] = ""
    assert watch(server, on_call=on_call) == "1"


def test_ctrl_c_lets_the_call_end_and_leaves_the_others(watch):
    server = FieldCRM([person(1), person(2)])

    def on_call(phone, desk):
        desk.stopping = True
    assert watch(server, on_call=on_call) == "1"
    assert server.shown == [("1", "Calling"), ("1", "Done")] and server.leads[1]["custom_data"][FIELD] == "Call now"


def test_a_call_that_cannot_start_says_so(watch, monkeypatch):
    async def not_ready(speech, plivo, phone, say):
        say("Speech     NOT READY: no credit")
        return False
    monkeypatch.setattr(workflow, "check", not_ready)
    server = FieldCRM([person(1)])
    assert watch(server) == "" and server.shown == [("1", "Calling"), ("1", "Not called")] and "no credit" in server.notes[0]


# ---- a follow-up time that comes, for tests without the field ----

PAST, FUTURE = "2026-12-20T09:00:00.000Z", "2099-01-01T09:00:00.000Z"


def follow_up(number, when=FUTURE, resolution="Call Back"):
    return person(number, "", resolution=resolution, next_follow_up_at=when)


@pytest.fixture
def own(monkeypatch, watch):
    """Only these two phones may ring. set_time: what somebody does in the CRM after the start, by the round it happens in."""
    def start(server, set_time=None, everyone=False, **more):
        monkeypatch.setattr(settings, "call_all_leads", everyone)
        monkeypatch.setattr(settings, "live_allowed_numbers", "9000000001,9000000002")
        handle = FieldCRM.__call__

        def acting(self, request):
            if watch.rounds in (set_time or {}):
                set_time.pop(watch.rounds)(self)
            return handle(self, request)
        monkeypatch.setattr(FieldCRM, "__call__", acting)
        return watch(server, **more)
    return start


def new_time(index, when, **changes):
    return lambda server: server.leads[index].update(next_follow_up_at=when, **changes)


def test_a_follow_up_time_that_comes_rings_once(own):
    server = FieldCRM([follow_up(1), follow_up(2)])
    assert own(server, {2: new_time(0, "2026-12-30T09:00:00.000Z")}, rounds=5) == "1"
    assert not server.shown and server.changes == [{"resolution_name": "Not Interested"}]  # no field, only the result


def test_what_was_due_before_the_start_does_not_ring(own, capsys):
    server = FieldCRM([follow_up(1, PAST)])
    assert own(server) == "" and "was due before the start" in capsys.readouterr().out
    assert own(server, {2: new_time(0, "2026-12-21T09:00:00.000Z")}) == "1"  # until it gets a new time


def test_a_meeting_dnd_or_another_number_does_not_ring(own):
    server = FieldCRM([follow_up(1), follow_up(2), follow_up(3)])
    assert own(server, {2: lambda s: [new_time(0, PAST, resolution="Scheduled")(s), new_time(1, PAST, resolution="DND")(s), new_time(2, PAST)(s)]}) == ""


def test_with_all_leads_open_a_follow_up_time_does_not_ring(own):
    """Then follow-ups belong to the people who set them for themselves."""
    assert own(FieldCRM([follow_up(1)]), {2: new_time(0, PAST)}, everyone=True) == ""


def test_a_follow_up_that_may_not_be_called_is_noted_once(own, monkeypatch):
    monkeypatch.setattr(settings, "live_calls_enabled", False)
    server = FieldCRM([follow_up(1)])
    assert own(server, {2: new_time(0, "2026-12-30T09:00:00.000Z")}, rounds=5) == ""
    assert len(server.notes) == 1 and "LIVE_CALLS_ENABLED" in server.notes[0] and not server.shown
