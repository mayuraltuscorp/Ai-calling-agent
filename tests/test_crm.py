"""Reading and updating leads, against a fake server built from the CRM's API reference."""
import json

import httpx
import pytest

from crm import fetch, resolution
from brain.agent import Models
from config import settings
from conftest import FakeModel
from crm.fetch import CRM, CRMError
from crm.update import Refused, save_call as save

LEAD = {"id": "aa-1", "first_name": "Rahul", "last_name": "Sharma", "phone": "9000000001", "custom_data": {"city": "Mumbai"},
        "product": {"code": "BSSO", "name": "Business Scaleup Shastra Orientation"}, "stage": {"name": "Post BSSO"}}
RESULT = {"call_id": "call-7", "lead_id": "aa-1", "outcome": "meeting", "interest": "hot", "summary": "Wants systems.",
          "transcript": [{"speaker": "caller", "text": "call me on 98765 43210"}],
          "follow_up_at": "2026-12-30T16:00:00+05:30", "notes": {"budget": "3 lakh", "problem": "no systems"}}


def models(resolution="Interested"):
    return Models(httpx.MockTransport(FakeModel({"resolution": resolution, "reason": "Wants a meeting."})))


def save_call(crm, result, resolution="Interested"):
    return save(crm, {**result}, models(resolution))


class FakeCRM:
    def __init__(self, leads=(LEAD,), custom=None, error=None, refuse_resolution=False):
        self.leads, self.custom, self.error = list(leads), custom or {}, error
        self.refuse_resolution = refuse_resolution
        self.fields = ()  # the custom fields that can be changed
        self.notes, self.changes, self.seen = [], [], []
        self.noted = []  # (path, note)

    def __call__(self, request):
        self.seen.append(request)
        path = request.url.path.removeprefix("/api/marketplace/")
        if self.error:
            return httpx.Response(self.error, json={"ok": False, "error": "Invalid or paused API key."})
        if path == "leads":
            page, limit = int(request.url.params["page"]), int(request.url.params["limit"])
            return httpx.Response(200, json={"ok": True, "leads": self.leads[(page - 1) * limit:page * limit]})
        if path.endswith("/notes") and request.method == "GET":
            return httpx.Response(200, json={"ok": True, "activities": [
                {"note": n, "created_at": "2026-12-28T10:00:00Z"} for n in self.notes_of(path)] + [{"note": None}]})
        if path.endswith("/notes"):
            self.notes.append(json.loads(request.content)["note"])
            self.noted.append((path, self.notes[-1]))
            return httpx.Response(201, json={"ok": True})
        if request.method == "PATCH":
            if self.refuse_resolution and "resolution_name" in json.loads(request.content):
                return httpx.Response(400, json={"ok": False, "error": "Unknown resolution."})
            for name in json.loads(request.content).get("custom_data", {}):
                if name not in self.fields:  # as the real one answers
                    return httpx.Response(400, json={"ok": False, "error": f'"{name}" is not a configured lead field.'})
            self.custom.update(json.loads(request.content).get("custom_data", {}))
            self.changes.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(200, json={"ok": True, "lead": {
            **next((x for x in self.leads if path == f"leads/{x['id']}"), LEAD), "stage": "Post BSSO", "custom_data": self.custom}})

    def notes_of(self, path):
        return [note for noted, note in self.noted if noted == path] + next((x.get("notes", []) for x in self.leads if path == f"leads/{x['id']}/notes"), [])


def connect(server) -> CRM:
    return CRM(httpx.MockTransport(server))


def test_all_pages_are_read():
    server = FakeCRM([{**LEAD, "id": f"aa-{i}"} for i in range(230)])
    leads = connect(server).leads()
    assert len(leads) == 230 and len(server.seen) == 3
    assert server.seen[0].headers["authorization"] == "Bearer k" and server.seen[0].url.params["service"] == "qualified_leads"
    assert (leads[0]["name"], leads[0]["stage"]) == ("Rahul Sharma", "Post BSSO")


def lead(name, day, **changes):
    return {**LEAD, "id": name, "created_at": f"2026-12-{day:02d}T10:00:00.000Z", **changes}


DUE = lead("due", 5, phone="9000000005", resolution="Call Back", next_follow_up_at="2026-12-20T09:00:00.000Z")
NOT_NOW = [lead("handled", 27, phone="9000000027", resolution="Not Interested"),
           lead("later", 26, phone="9000000026", resolution="Call Back", next_follow_up_at="2099-01-01T09:00:00.000Z"),
           lead("already called", 25, phone="9000000025", notes=["AI voice agent call. [ref call-1]"]),
           lead("stopped", 24, phone="9000000024", notes=["DO NOT CALL THIS PERSON AGAIN. x [ref call-2]"]),
           lead("due but called since", 23, phone="9000000023", next_follow_up_at="2026-12-20T09:00:00Z", notes=["x [ref call-3]"])]


def test_fresh_leads_come_first_and_the_newest_of_them():
    crm = connect(FakeCRM([DUE, *NOT_NOW, lead("old fresh", 1), lead("new fresh", 10)]))
    chosen = crm.next_lead(None)
    assert (chosen["id"], chosen["standing"]) == ("new fresh", "fresh")


def test_then_the_follow_up_that_waits_longest():
    earlier = {**DUE, "id": "earlier", "phone": "9000000006", "next_follow_up_at": "2026-12-10T09:00:00.000Z"}
    assert connect(FakeCRM([DUE, *NOT_NOW, earlier])).next_lead(None)["id"] == "earlier"


def test_nobody_else_is_called():
    with pytest.raises(CRMError, match="no lead"):
        connect(FakeCRM(NOT_NOW)).next_lead(None)


def test_only_allowed_numbers_are_chosen():
    crm = connect(FakeCRM([lead("other", 20, phone="9111111111"), lead("mine", 2)]))
    assert crm.next_lead(["+919000000001"])["id"] == "mine"
    with pytest.raises(CRMError):
        crm.next_lead(["+919222222222"])


def test_the_result_is_written_once():
    server = FakeCRM()
    crm = connect(server)
    assert save_call(crm, RESULT) == ["follow_up_at", "resolution Interested", "note"]
    save_call(crm, RESULT)
    assert len(server.notes) == 1 and "Wants systems." in server.notes[0] and server.notes[0].endswith("[ref call-7]")
    assert "Resolution Interested: Wants a meeting." in server.notes[0]
    assert server.changes[0] == {"follow_up_at": RESULT["follow_up_at"], "resolution_name": "Interested"}


def test_a_value_the_crm_ignores_is_not_reported_as_saved():
    class Ignores(FakeCRM):  # it answers "ok" and lists what it changed
        def __call__(self, request):
            response = super().__call__(request)
            return httpx.Response(200, json={"ok": True, "changed": self.listed}) if request.method == "PATCH" else response
    server = Ignores([{**LEAD, "resolution": "Interested", "next_follow_up_at": "2026-01-01T09:00:00.000Z"}])
    server.listed = ["resolution_updated"]
    with pytest.raises(Refused, match="follow_up_at .*ignored it. Saved: resolution Interested, note"):
        save_call(connect(server), dict(RESULT))
    # Nothing is changed when the same values stand there already: that is no fault.
    server = Ignores([{**LEAD, "resolution": "Interested", "next_follow_up_at": RESULT["follow_up_at"]}])
    server.listed = []
    assert save_call(connect(server), dict(RESULT)) == ["follow_up_at", "resolution Interested", "note"]


@pytest.mark.parametrize("answer", ["Very Interested", "", 7])
def test_a_resolution_the_crm_does_not_have_is_never_set(answer):
    server = FakeCRM()
    save_call(connect(server), {**RESULT, "outcome": "completed"}, answer)
    assert "resolution_name" not in server.changes[0] and server.notes
    server = FakeCRM()
    save_call(connect(server), RESULT, answer)  # an agreed meeting is clear without the model
    assert server.changes[0].get("resolution_name") in (None, "Interested")


def test_silence_is_never_a_refusal():
    result = {**RESULT, "outcome": "no_answer", "transcript": [{"speaker": "agent", "text": "Hello"}]}
    assert resolution.choose(result, models("Not Interested"))[0] == "Not Answered"
    assert resolution.choose(result, models("Not Answered"))[0] == "Not Answered"
    hello = {**RESULT, "outcome": "incomplete", "transcript": [{"speaker": "caller", "text": "hello?"}]}
    assert resolution.choose(hello, models("Not Interested"))[0] is None


def test_do_not_call_needs_a_real_request():
    assert resolution.choose(RESULT, models("Do Not Call"))[0] == "Interested"
    assert resolution.choose({**RESULT, "outcome": "completed"}, models("Do Not Call"))[0] is None
    assert resolution.choose({**RESULT, "outcome": "opt_out"}, models("Do Not Call"))[0] == "Do Not Call"


def test_scheduled_needs_an_agreed_day(monkeypatch):
    monkeypatch.setattr(settings, "crm_resolutions", "Scheduled, Call Back")
    assert resolution.choose(RESULT, models("Scheduled"))[0] == "Scheduled"
    assert resolution.choose({**RESULT, "follow_up_at": None}, models("Scheduled"))[0] is None


def test_a_busy_person_who_names_a_time_has_no_meeting(monkeypatch):
    """A real call: "not interested", then "busy, call me tomorrow at 4:30" was set to Scheduled, as if it were a meeting."""
    monkeypatch.setattr(settings, "crm_resolutions", "Scheduled, Call Back")
    busy = {**RESULT, "outcome": "callback", "interest": "cold"}
    assert resolution.choose(busy, models("Call Back"))[0] == "Call Back"
    assert resolution.choose(busy, models("Scheduled"))[0] == "Call Back"
    assert resolution.choose({**busy, "interest": "hot"}, models("Scheduled"))[0] == "Scheduled"


def test_the_weak_model_never_decides():
    fake = FakeModel(429)
    assert resolution.choose({**RESULT, "outcome": "completed"}, Models(httpx.MockTransport(fake)))[0] is None
    assert {request["model"] for request in fake.seen} == {"first"}


def test_no_resolution_without_the_list(monkeypatch):
    monkeypatch.setattr(settings, "crm_resolutions", "")
    assert resolution.choose(RESULT, models()) == (None, "CRM_RESOLUTIONS is empty in .env")


def test_the_resolution_request_hides_phone_numbers():
    fake = FakeModel({"resolution": "call back", "reason": "x"})
    assert resolution.choose(RESULT, Models(httpx.MockTransport(fake)))[0] == "Call Back"
    assert "98765" not in str(fake.seen) and "Not Answered" in str(fake.seen)


def test_a_refused_resolution_does_not_lose_the_follow_up():
    server = FakeCRM(refuse_resolution=True)
    with pytest.raises(CRMError, match="Unknown resolution"):
        save_call(connect(server), RESULT)
    assert server.changes == [{"follow_up_at": RESULT["follow_up_at"]}]
    assert len(server.notes) == 1 and "Resolution Interested" not in server.notes[0]


def test_the_email_is_noted_and_fills_an_empty_field_only():
    result = {**RESULT, "email": "r@gmail.com", "email_confirmed": True}
    server = FakeCRM()
    assert "email" in save_call(connect(server), result)
    assert server.changes[0]["email"] == "r@gmail.com" and "r@gmail.com" in server.notes[0] and "Google Meet" in server.notes[0]
    for lead, changed in (({**LEAD, "email": "old@x.in"}, {}), (LEAD, {"email_confirmed": False})):
        server = FakeCRM([lead])
        save_call(connect(server), {**result, **changed})
        assert "email" not in server.changes[0] and "r@gmail.com" in server.notes[0]


def test_a_lead_marked_dnd_is_not_called():
    crm = connect(FakeCRM([lead("dnd", 9, resolution="DND", next_follow_up_at="2026-12-20T09:00:00Z")]))
    with pytest.raises(CRMError, match="no lead"):
        crm.next_lead(None)
    with pytest.raises(CRMError, match="not to be called"):
        crm.chosen_lead("dnd")
    assert crm.chosen_lead("dnd", practice=True)["id"] == "dnd"


def test_someone_who_said_stop_is_not_called_from_the_crm_again():
    server = FakeCRM()
    crm = connect(server)
    save_call(crm, {**RESULT, "outcome": "opt_out", "follow_up_at": None, "notes": {}, "summary": "x" * 5000}, "")
    assert server.notes[0].startswith("DO NOT CALL") and len(server.notes[0]) == 2000 and not server.changes
    with pytest.raises(CRMError, match="not to be called"):
        crm.chosen_lead("aa-1")


def test_errors_never_show_the_key(monkeypatch):
    monkeypatch.setattr(settings, "crm_api_key", "secret-key")
    with pytest.raises(CRMError) as error:
        connect(FakeCRM(error=401)).leads()
    assert "401: Invalid or paused" in str(error.value) and "secret" not in str(error.value)


@pytest.mark.parametrize("outcome, name", [("meeting", "Scheduled"), ("callback", "Call Back"), ("no_answer", "Ringing"),
                                           ("opt_out", "DND"), ("wrong_number", "Junk Lead"), ("not_interested", None)])
def test_clear_outcomes_need_no_model(monkeypatch, outcome, name):
    monkeypatch.setattr(settings, "crm_resolutions", "Scheduled, Call Back, Ringing, DND, Junk Lead")
    busy = Models(httpx.MockTransport(FakeModel(429)))
    assert resolution.choose({**RESULT, "outcome": outcome}, busy)[0] == name


def test_the_crm_flow_by_typing(monkeypatch, tmp_path, capsys):
    """Fetch, talk and update without a phone."""
    import main
    import workflow
    from conftest import plan
    server = FakeCRM([lead("fresh one", 27)])

    def model(request):
        answer = {"resolution": "Call Back", "reason": "Busy."} if b"CRM activity resolution" in request.content else plan(action="goodbye")
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})
    typed = iter(["I am busy, bye", "yes"])
    monkeypatch.setattr("builtins.input", lambda *a: next(typed))
    monkeypatch.setattr(main, "CRM", lambda: connect(server))
    monkeypatch.setattr(workflow, "CALLS", tmp_path)
    monkeypatch.setattr("brain.agent.Models", lambda: Models(httpx.MockTransport(model)))
    monkeypatch.setattr(settings, "crm_is_test", True)
    monkeypatch.setattr("sys.stdout.reconfigure", lambda **k: None, raising=False)
    monkeypatch.setattr("sys.argv", ["main.py", "--crm", "--chat"])
    assert main.main() == 0
    assert server.changes == [{"resolution_name": "Call Back"}] and len(server.notes) == 1
    assert "CRM updated" in capsys.readouterr().out


def test_a_broken_off_call_never_makes_a_junk_lead(monkeypatch):
    monkeypatch.setattr(settings, "crm_resolutions", "Scheduled, Call Back, Ringing, DND, Junk Lead")
    talk = {**RESULT, "outcome": "incomplete", "follow_up_at": None,
            "transcript": [{"speaker": "caller", "text": "my business is a medical store"}]}
    assert resolution.choose(talk, models("Junk Lead"))[0] is None
    assert resolution.choose(talk, models("Call Back"))[0] == "Call Back"


def test_nobody_answered_is_tried_again_three_times():
    from datetime import datetime
    from brain.agent import IST
    from workflow import try_again
    missed = "AI voice agent call: Not answered. Interest: cold. [ref call-3]"
    crm = connect(FakeCRM([lead("a", 1, notes=[missed, missed])]))
    assert crm.remember(crm.lead("a"))["tries"] == 2
    settings.call_window_start, settings.call_window_end = 10, 19
    noon, evening = datetime(2026, 12, 29, 12, 0, tzinfo=IST), datetime(2026, 12, 29, 18, 0, tzinfo=IST)
    for now, tries, expected in ((noon, 0, "2026-12-29T15:00"), (evening, 1, "2026-12-30T11:00"), (noon, 2, "None")):
        result = {"outcome": "no_answer", "follow_up_at": None}
        try_again(result, {"tries": tries, "next_follow_up_at": "2026-12-28T10:00:00+05:30"}, now)
        assert str(result["follow_up_at"]).startswith(expected) and result["retry"]
    agreed = {"outcome": "meeting", "follow_up_at": "x"}
    try_again(agreed, {}, noon)
    missed_one = {"outcome": "no_answer", "follow_up_at": None}
    try_again(missed_one, {"next_follow_up_at": "2026-12-30T16:00:00+05:30"}, noon)
    assert missed_one["follow_up_at"] is None  # the agreed time is not overwritten
    assert agreed == {"outcome": "meeting", "follow_up_at": "x"}


def test_a_call_that_broke_off_is_tried_again_once():
    from datetime import datetime
    from brain.agent import IST
    from workflow import try_again
    settings.call_window_start, settings.call_window_end = 10, 19
    noon, evening = datetime(2026, 12, 29, 12, 0, tzinfo=IST), datetime(2026, 12, 29, 18, 30, tzinfo=IST)
    for outcome in ("incomplete", "meeting"):  # "meeting" without a time: they agreed to the talk, then the line broke
        for now, expected in ((noon, "2026-12-29T13:00"), (evening, "2026-12-30T11:00")):
            result = {**RESULT, "outcome": outcome, "follow_up_at": None}
            try_again(result, {}, now)
            assert result["follow_up_at"].startswith(expected) and result["retry"].startswith("The call broke off. Try again on")
    server = FakeCRM()
    crm = connect(server)
    save_call(crm, result, "Not Answered")
    assert "The call broke off. Try again on 30 Dec at 11:00." in server.notes[0] and "Google Meet" not in server.notes[0] and "To do" not in server.notes[0]
    lead = crm.remember(crm.lead("aa-1"))
    assert lead["broke_off"] and lead["tries"] == 0
    again = {**RESULT, "outcome": "incomplete", "follow_up_at": None}
    try_again(again, lead, noon)
    assert again["follow_up_at"] is None and "a colleague should call" in again["retry"]
    kept = {**RESULT, "outcome": "incomplete", "follow_up_at": None}
    try_again(kept, {"next_follow_up_at": "2026-12-30T16:00:00+05:30"}, noon)
    assert kept["follow_up_at"] is None and not kept.get("retry")  # the time that is agreed already stays


def test_a_second_try_is_not_an_agreed_meeting(monkeypatch):
    monkeypatch.setattr(settings, "crm_resolutions", "Scheduled, Call Back, Ringing, DND, Junk Lead")
    missed = {**RESULT, "outcome": "no_answer", "transcript": [], "retry": "Try again on 30 Dec at 11:00."}
    assert resolution.choose(missed, models("Scheduled"))[0] == "Ringing"


def test_everyone_who_waits_and_why_the_others_do_not():
    leads = [DUE, *NOT_NOW, lead("fresh", 1), lead("no mobile", 2, phone="022 1234"),
             lead("meeting", 3, phone="9000000003", resolution="Scheduled", next_follow_up_at="2026-12-20T09:00:00Z")]
    everyone, left_out = connect(FakeCRM(leads)).waiting(None)
    assert [x["id"] for x in everyone] == ["fresh", "due"]
    assert left_out == {"no Indian mobile number": 1, "handled already": 3, "follow-up is later": 1, "do not call": 1,
                        "has a meeting with a colleague": 1}
    assert len(everyone) + sum(left_out.values()) == len(leads)


def test_do_not_call_on_one_lead_counts_for_every_lead_of_that_person():
    dnd = lead("dnd", 1, resolution="DND")
    assert connect(FakeCRM([lead("fresh", 9, phone="+91 90000 00001"), dnd])).waiting(None) == ([], {"do not call": 2})
    assert connect(FakeCRM([lead("fresh", 9)])).waiting(None, {"+919000000001"}) == ([], {"do not call": 1})


def test_a_person_with_two_leads_is_called_once():
    everyone, left_out = connect(FakeCRM([lead("older", 1), lead("newer", 9, phone="09000000001")])).waiting(None)
    assert [x["id"] for x in everyone] == ["newer"] and left_out == {"same phone as another lead": 1}


def test_a_result_is_marked_once_the_crm_has_it(tmp_path):
    from crm.update import send, unsent
    file = tmp_path / "a.json"
    (tmp_path / "old.json").write_text(json.dumps(RESULT))  # from before this mark existed
    file.write_text(json.dumps({**RESULT, "in_crm": False}))
    with pytest.raises(CRMError):
        send(file, connect(FakeCRM(error=500)), models())
    assert unsent(tmp_path) == [file]
    with pytest.raises(Refused):  # one value is refused for good, but the note is there
        send(file, connect(FakeCRM(refuse_resolution=True)), models())
    assert unsent(tmp_path) == [] and json.loads(file.read_text(encoding="utf-8"))["in_crm"] is True


def test_what_the_crm_knows_about_a_reference():
    lead = fetch.to_lead({**LEAD, "custom_data": {"introducer_name_f9cd6d": " Asha Mehta ", "nature_of_business_91d03a": "Consulting", "company_name_d8": "", "company_name": "Sharma Steel"}})
    assert (lead["introducer"], lead["business"], lead["company"]) == ("Asha Mehta", "Consulting", "Sharma Steel")
    for empty in ("", "Na", "N/A", "-", None):
        assert fetch.to_lead({**LEAD, "custom_data": {"introducer_name_f9cd6d": empty}})["introducer"] is None
    assert fetch.to_lead({**LEAD, "custom_data": None})["introducer"] is None


def test_the_referrer_can_be_in_another_field(monkeypatch):
    def referrer(**fields):
        return fetch.to_lead({**LEAD, "custom_data": fields})["introducer"]
    assert referrer(referred_by_1a2b="Asha Mehta") == referrer(ambassador_name="Asha Mehta") == referrer(introducer_name_f9="", reference_name="Asha Mehta") == "Asha Mehta"
    assert referrer(introducer_name_f9="Asha Mehta", referred_by="Somebody") == "Asha Mehta"  # the first one of the setting counts
    assert referrer(altuscorp_ambassador={"status": "pending"}, referred_by={"id": 1}) is None  # an ambassador's own contract
    monkeypatch.setattr(fetch.settings, "crm_referrer_fields", "partner")
    assert referrer(partner_9="Asha Mehta") == "Asha Mehta" and referrer(introducer_name_f9="Asha Mehta") is None
