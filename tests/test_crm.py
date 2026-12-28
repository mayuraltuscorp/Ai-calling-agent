"""Reading and updating leads, against a fake server built from the CRM's API reference."""
import json

import httpx
import pytest

from config import settings
from crm_fetch import CRM, CRMError
from crm_update import save_call

LEAD = {"id": "aa-1", "first_name": "Rahul", "last_name": "Sharma", "phone": "9000000001", "custom_data": {"city": "Mumbai"},
        "product": {"code": "BSSO", "name": "Business Scaleup Shastra Orientation"}, "stage": {"name": "Post BSSO"}}
RESULT = {"call_id": "call-7", "lead_id": "aa-1", "outcome": "meeting", "interest": "hot", "summary": "Wants systems.",
          "follow_up_at": "2026-12-30T16:00:00+05:30", "notes": {"budget": "3 lakh", "problem": "no systems"}}


class FakeCRM:
    def __init__(self, leads=(LEAD,), custom=None, error=None):
        self.leads, self.custom, self.error = list(leads), custom or {}, error
        self.notes, self.changes, self.seen = [], [], []

    def __call__(self, request):
        self.seen.append(request)
        path = request.url.path.removeprefix("/api/marketplace/")
        if self.error:
            return httpx.Response(self.error, json={"ok": False, "error": "Invalid or paused API key."})
        if path == "leads":
            page, limit = int(request.url.params["page"]), int(request.url.params["limit"])
            return httpx.Response(200, json={"ok": True, "leads": self.leads[(page - 1) * limit:page * limit]})
        if path.endswith("/notes") and request.method == "GET":
            return httpx.Response(200, json={"ok": True, "activities": [{"note": n} for n in self.notes] + [{"note": None}]})
        if path.endswith("/notes"):
            self.notes.append(json.loads(request.content)["note"])
            return httpx.Response(201, json={"ok": True})
        if request.method == "PATCH":
            self.changes.append(json.loads(request.content))
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(200, json={"ok": True, "lead": {**LEAD, "stage": "Post BSSO", "custom_data": self.custom}})


def connect(server) -> CRM:
    return CRM(httpx.MockTransport(server))


def test_all_pages_are_read():
    server = FakeCRM([{**LEAD, "id": f"aa-{i}"} for i in range(230)])
    leads = connect(server).leads()
    assert len(leads) == 230 and len(server.seen) == 3
    assert server.seen[0].headers["authorization"] == "Bearer k" and server.seen[0].url.params["service"] == "qualified_leads"
    assert (leads[0]["name"], leads[0]["stage"]) == ("Rahul Sharma", "Post BSSO")


def test_only_the_lead_with_the_called_number_is_used():
    crm = connect(FakeCRM([LEAD, {**LEAD, "id": "bb-2", "phone": "9111111111"}]))
    assert crm.lead_for("+919000000001")["id"] == "aa-1"
    with pytest.raises(CRMError, match="0 CRM leads"):
        crm.lead_for("+919222222222")
    with pytest.raises(CRMError, match="2 CRM leads"):
        connect(FakeCRM([LEAD, {**LEAD, "id": "cc-3"}])).lead_for("+919000000001")


def test_the_result_is_written_once():
    server = FakeCRM()
    crm = connect(server)
    assert save_call(crm, RESULT) == ["note", "follow_up_at", "custom_data"]
    save_call(crm, RESULT)
    assert len(server.notes) == 1 and "Wants systems." in server.notes[0] and server.notes[0].endswith("[ref call-7]")
    assert server.changes[0] == {"follow_up_at": RESULT["follow_up_at"],
                                 "custom_data": {"bant_b": "3 lakh", "bant_n": "no systems"}}


def test_bant_filled_in_by_a_person_is_kept():
    server = FakeCRM(custom={"bant_b": "5 lakh"})
    save_call(connect(server), RESULT)
    assert server.changes[0]["custom_data"] == {"bant_n": "no systems"}


def test_a_resolution_is_set_only_when_configured(monkeypatch):
    monkeypatch.setattr(settings, "crm_resolutions", '{"meeting": "Interested"}')
    server = FakeCRM()
    save_call(connect(server), RESULT)
    assert server.changes[0]["resolution_name"] == "Interested"


def test_someone_who_said_stop_is_not_called_from_the_crm_again():
    server = FakeCRM()
    crm = connect(server)
    save_call(crm, {**RESULT, "outcome": "opt_out", "follow_up_at": None, "notes": {}, "summary": "x" * 5000})
    assert server.notes[0].startswith("DO NOT CALL") and len(server.notes[0]) == 2000 and not server.changes
    with pytest.raises(CRMError, match="not to be called"):
        crm.lead_for("+919000000001")


def test_errors_never_show_the_key(monkeypatch):
    monkeypatch.setattr(settings, "crm_api_key", "secret-key")
    with pytest.raises(CRMError) as error:
        connect(FakeCRM(error=401)).leads()
    assert "401: Invalid or paused" in str(error.value) and "secret" not in str(error.value)
