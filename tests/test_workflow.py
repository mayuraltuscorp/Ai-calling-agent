"""The whole command with fakes: ask, call, save the result, update the CRM."""
import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

import workflow
from phone.caller import blocked_numbers
from crm.fetch import CRM
from test_call import ME, FakeSpeech
from test_crm import FakeCRM, connect, models


class Line:
    def __init__(self):
        self.client = httpx.AsyncClient()

    async def account(self):
        return "test account"


@pytest.fixture
def run(monkeypatch, tmp_path):
    async def ready(*args):
        return True
    monkeypatch.setattr(workflow, "Speech", FakeSpeech)
    monkeypatch.setattr(workflow, "Plivo", Line)
    monkeypatch.setattr(workflow, "check", ready)
    monkeypatch.setattr(workflow, "CALLS", tmp_path / "calls")
    rung = []

    def start(typed, said, crm):
        async def conversation(self, phone, base_url):
            rung.append((phone, base_url))
            self.agent.models = models("Do Not Call")
            self.agent.reply(said)
        monkeypatch.setattr(workflow.PhoneCall, "run", conversation)
        monkeypatch.setattr("builtins.input", lambda prompt: typed)
        code = asyncio.run(workflow.call(ME, crm, {"id": "aa-1", "name": "Rahul"}, False))
        saved = [json.loads(f.read_text(encoding="utf-8")) for f in (tmp_path / "calls").glob("*.json")]
        return code, rung, saved
    return start


def test_nothing_rings_without_a_yes(run):
    code, rung, saved = run("no", "", None)
    assert code == 1 and not rung and not saved


def test_a_stop_request_is_saved_blocked_and_sent_to_the_crm(run):
    server = FakeCRM()
    code, rung, saved = run("yes", "don't call me again", CRM(httpx.MockTransport(server)))
    assert code == 0 and rung == [(ME, "https://test.example")]
    assert saved[0]["outcome"] == "opt_out" and saved[0]["lead_id"] == "aa-1"
    assert blocked_numbers() == {ME} and server.notes[0].startswith("DO NOT CALL")


def test_the_result_is_kept_when_the_crm_fails(run, capsys):
    code, _, saved = run("yes", "don't call me again", CRM(httpx.MockTransport(FakeCRM(error=500))))
    assert code == 0 and saved and "python -m crm.update" in capsys.readouterr().out


@pytest.mark.parametrize("ended_here", [True, False])
def test_only_a_call_that_broke_off_by_itself_gets_a_new_time(monkeypatch, tmp_path, make_agent, ended_here):
    server = FakeCRM()
    monkeypatch.setattr(workflow, "CALLS", tmp_path)
    agent = make_agent(lead={"id": "aa-1", "name": "Rahul"})
    agent.reply("yes")
    agent.models = models("Not Answered")
    result = workflow.finish(ME, connect(server), agent, SimpleNamespace(seconds=20, timings=[], ended_here=ended_here))
    assert result["outcome"] == "incomplete" and bool(result["follow_up_at"]) == ("follow_up_at" in server.changes[0]) == (not ended_here)
    assert ("The call broke off." in server.notes[0]) == (not ended_here)
