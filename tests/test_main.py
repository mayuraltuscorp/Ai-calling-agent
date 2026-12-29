"""The whole command with fakes: ask, call, save the result, update the CRM."""
import asyncio
import json

import httpx
import pytest

import main
from phone.caller import blocked_numbers
from crm.fetch import CRM
from test_call import ME, FakeSpeech
from test_crm import FakeCRM, models


class Line:
    def __init__(self):
        self.client = httpx.AsyncClient()

    async def account(self):
        return "test account"


@pytest.fixture
def run(monkeypatch, tmp_path):
    async def ready(*args):
        return True
    monkeypatch.setattr(main, "Speech", FakeSpeech)
    monkeypatch.setattr(main, "Plivo", Line)
    monkeypatch.setattr(main, "check", ready)
    monkeypatch.setattr(main, "CALLS", tmp_path / "calls")
    rung = []

    def start(typed, said, crm, stand_in=False):
        async def conversation(self, phone, base_url):
            rung.append((phone, base_url))
            self.agent.models = models("Do Not Call")
            self.agent.reply(said)
        monkeypatch.setattr(main.PhoneCall, "run", conversation)
        monkeypatch.setattr("builtins.input", lambda prompt: typed)
        code = asyncio.run(main.call(ME, crm, {"id": "aa-1", "name": "Rahul"}, False, stand_in))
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


def test_practice_blocks_the_lead_but_not_your_own_phone(run):
    server = FakeCRM()
    run("yes", "don't call me again", CRM(httpx.MockTransport(server)), stand_in=True)
    assert not blocked_numbers() and server.notes[0].startswith("DO NOT CALL")
    assert server.changes[0]["resolution_name"] == "Do Not Call"


def test_stand_in_needs_the_dummy_crm(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["main.py", "--crm", "--stand-in"])
    assert main.main() == 1 and "CRM_IS_TEST" in capsys.readouterr().out


def test_the_result_is_kept_when_the_crm_fails(run, capsys):
    code, _, saved = run("yes", "don't call me again", CRM(httpx.MockTransport(FakeCRM(error=500))))
    assert code == 0 and saved and "python -m crm.update" in capsys.readouterr().out
