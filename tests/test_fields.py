"""What is filled in on a lead after a call, and that nothing a person entered is lost."""
import json

import httpx
import pytest

from config import settings
from crm.fields import heard
from test_crm import LEAD, RESULT, FakeCRM, connect, save_call

NAMES = ("lead_temperature_765573", "last_called_on_3a80a5", "bant_b", "bant_a", "bant_n", "bant_t", "calling_remarks_e2f68e")
CALL = {**RESULT, "called_at": "2026-12-31T11:38:06+05:30", "notes": {"problem": "no systems", "budget": "3 lakh"}}


def crm_with(names=NAMES, notes=(), **custom):
    """Another lead shows the full names of the fields, as in the real CRM."""
    server = FakeCRM([{**LEAD, "notes": list(notes)}, {**LEAD, "id": "other", "custom_data": dict.fromkeys(names, "")}], custom=custom)
    server.fields = names
    return server


def test_the_fields_are_filled_in_and_the_note_still_has_everything():
    server = crm_with()
    done = save_call(connect(server), CALL)
    assert server.custom == {"lead_temperature_765573": "Hot", "last_called_on_3a80a5": "2026-12-31", "bant_b": "Assumed", "bant_n": "Assumed",
                             "calling_remarks_e2f68e": "31 Dec 2026, 11:38, AI call: Wants to talk to the team. Wants systems."}
    assert len(server.notes) == 1 and "Wants systems." in server.notes[0] and "Filled in: Lead temperature Hot, Budget Assumed, Need Assumed." in server.notes[0]
    assert done[-1] == "note" and "Lead temperature Hot" in done[-2] and "calling remarks" in done[-2]


def test_nothing_a_person_entered_is_changed():
    entered = {"lead_temperature_765573": "Warm", "bant_b": "Confirmed", "bant_n": "Not Known", "calling_remarks_e2f68e": "Met at the expo.\nLikes tea.",
               "last_called_on_3a80a5": "2027-01-05", "city": "Pune"}
    server = crm_with(**entered)
    save_call(connect(server), CALL)
    remarks = server.custom.pop("calling_remarks_e2f68e")
    assert remarks == "31 Dec 2026, 11:38, AI call: Wants to talk to the team. Wants systems.\nMet at the expo.\nLikes tea."
    assert server.custom == {**{k: v for k, v in entered.items() if k != "calling_remarks_e2f68e"}, "bant_n": "Assumed"}


def test_the_next_call_adds_to_the_remarks_and_may_change_only_our_own_temperature():
    server = crm_with()
    crm = connect(server)
    save_call(crm, CALL)
    later = {**CALL, "call_id": "call-8", "called_at": "2027-01-02T12:00:00+05:30", "outcome": "not_interested", "follow_up_at": None, "summary": "Too busy."}
    server.leads[0]["notes"] = []
    save_call(crm, later)
    assert server.custom["lead_temperature_765573"] == "Cold" and server.custom["last_called_on_3a80a5"] == "2027-01-02"
    assert server.custom["calling_remarks_e2f68e"].splitlines() == ["02 Jan 2027, 12:00, AI call: Not interested. Too busy.",
                                                                    "31 Dec 2026, 11:38, AI call: Wants to talk to the team. Wants systems."]
    assert len(server.notes) == 2  # both notes are there


def test_a_result_that_is_sent_twice_leaves_one_remark():
    server = crm_with()
    crm = connect(server)
    save_call(crm, CALL)
    before = dict(server.custom)
    save_call(crm, CALL)
    assert server.custom == before
    server.notes.clear(), server.noted.clear()  # the note was lost on the way, so everything is sent again
    save_call(crm, CALL)
    assert server.custom == before and len(server.notes) == 1


@pytest.mark.parametrize("names", [(), NAMES[2:3], ("lead_temperature_765573",)])
def test_a_crm_without_these_fields_still_gets_the_note(names):
    server = crm_with(names)
    save_call(connect(server), CALL)
    assert set(server.custom) == set(names) and len(server.notes) == 1


def test_trouble_with_the_fields_never_costs_the_note():
    class Broken(FakeCRM):
        def __call__(self, request):
            if request.method == "PATCH" and b"custom_data" in request.content:
                return httpx.Response(500, json={"ok": False, "error": "down"})
            return super().__call__(request)
    server = Broken()
    assert save_call(connect(server), CALL)[-1] == "note" and len(server.notes) == 1 and "Filled in" not in server.notes[0]


def test_a_field_that_the_crm_ignores_is_not_claimed():
    class Ignores(FakeCRM):
        def __call__(self, request):
            answer = super().__call__(request)
            self.custom.clear()
            return answer
    server = Ignores([LEAD])
    server.fields = NAMES
    save_call(connect(server), CALL)
    assert "Filled in" not in server.notes[0]


def test_it_can_be_switched_off(monkeypatch):
    monkeypatch.setattr(settings, "crm_fill_fields", "none")
    server = crm_with()
    save_call(connect(server), CALL)
    assert not server.custom and len(server.notes) == 1


@pytest.mark.parametrize("changes, expected", [
    ({"outcome": "callback", "interest": "cold", "notes": {}}, {}),
    ({"outcome": "no_answer", "notes": {}}, {}),
    ({"outcome": "opt_out"}, {}),
    ({"outcome": "not_interested", "interest": "warm", "notes": {}}, {"lead_temperature": "Cold"}),
    ({"interest": "warm", "notes": {"budget": "asks about charges", "timeline": "Saturday, 2nd January at 12 PM", "decision_maker": "not the main founder"}}, {"lead_temperature": "Warm"}),
    ({"interest": "warm", "notes": {"timeline": "within 3 months", "decision_maker": "the caller, who is the owner"}}, {"lead_temperature": "Warm", "bant_t": "Assumed", "bant_a": "Assumed"}),
    ({"interest": "warm", "notes": {"decision_maker": "the owner and his brother", "timeline": "today"}}, {"lead_temperature": "Warm"})])
def test_only_what_is_clear_is_filled_in(changes, expected):
    assert heard({**CALL, **changes}) == expected


def test_no_answer_only_leaves_the_day_and_a_remark():
    server = crm_with()
    save_call(connect(server), {**CALL, "outcome": "no_answer", "follow_up_at": None, "transcript": [], "summary": "Nothing was learned about the business."}, "")
    assert server.custom == {"last_called_on_3a80a5": "2026-12-31", "calling_remarks_e2f68e": "31 Dec 2026, 11:38, AI call: Not answered."}
