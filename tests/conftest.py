"""No test uses the real .env, the internet, a phone or the real CRM."""
import json

import httpx
import pytest

from phone import caller
from crm import resolution
from config import Settings, settings

SAFE = {**{name: field.default for name, field in Settings.model_fields.items()},
        "plivo_auth_id": "ID", "plivo_auth_token": "TOKEN", "plivo_from_number": "+910000000000",
        "live_calls_enabled": True, "live_calls_approved_by": "Tester", "live_allowed_numbers": "9000000001",
        "call_window_start": 0, "call_window_end": 24, "llm_model": "first,second", "crm_api_key": "k",
        "crm_service": "qualified_leads", "crm_resolutions": "Interested, Call Back, Not Interested, Do Not Call, Not Answered", "public_base_url": "https://test.example"}


@pytest.fixture(autouse=True)
def safe_settings(monkeypatch, tmp_path):
    for name, value in SAFE.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(resolution, "WAIT", 0)
    monkeypatch.setattr(caller, "DO_NOT_CALL", tmp_path / "do_not_call.txt")

    async def answers(address):
        return True
    monkeypatch.setattr(caller, "_answers", answers)


def plan(**changes) -> dict:
    return {"meaning": "", "language": "en", "say": "I see.", "ask": "", "facts": [], "action": "continue", "when": None,
            "unanswered": "", "interest": "warm", "notes": {}, **changes}


class FakeModel:
    """Answers with the given plans, or with an HTTP status when a number is given."""

    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []

    def __call__(self, request):
        self.seen.append(json.loads(request.content))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, int):
            return httpx.Response(answer, headers={"retry-after": "30"}, json={})
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})


@pytest.fixture
def make_agent():
    from brain.agent import Agent, Models

    def make(*answers, lead=None):
        fake = FakeModel(*(answers or (plan(),)))
        agent = Agent(lead, Models(httpx.MockTransport(fake)))
        agent.fake = fake
        return agent
    return make
