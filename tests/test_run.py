"""python main.py --all: who is called, in which order, and when it stops. Nothing real is called."""
import asyncio
import json

import httpx
import pytest

import main
import workflow
from config import settings
from phone import caller
from test_call import FakeSpeech
from test_crm import FakeCRM, connect, lead, models
from test_workflow import Line


def person(number, day, **changes):
    return lead(f"lead {number}", day, phone=f"900000000{number}", **changes)


THREE = [person(1, 1), person(2, 2), person(3, 3)]  # the newest is called first: 3, 2, 1


@pytest.fixture
def go(monkeypatch, tmp_path):
    """Runs through the leads of a CRM. on_call(phone) can change things while somebody is on the phone."""
    async def ready(*args):
        return True
    monkeypatch.setattr(settings, "call_all_leads", True)
    monkeypatch.setattr(settings, "live_allowed_numbers", "")
    monkeypatch.setattr(workflow, "Speech", FakeSpeech)
    monkeypatch.setattr(workflow, "Plivo", Line)
    monkeypatch.setattr(workflow, "check", ready)
    monkeypatch.setattr(workflow, "CALLS", tmp_path / "calls")

    def start(server, typed="yes", most=None, on_call=lambda phone, desk: None):
        rung, desk, asked = [], workflow.Terminal(), []

        async def conversation(self, phone, base_url):
            rung.append(phone[-1])
            on_call(phone, desk)
            self.agent.models = models("Not Interested")
            self.agent.outcome = "not_interested"
            self.agent.transcript.append({"speaker": "caller", "text": "No thank you, I do not want this."})

        def answer(prompt):
            asked.append(prompt)
            return typed
        monkeypatch.setattr(workflow.PhoneCall, "run", conversation)
        monkeypatch.setattr("builtins.input", answer)
        start.end, start.asked, start.desk = asyncio.run(workflow.call_all(connect(server), desk, most)), asked, desk
        return "".join(rung)
    start.calls = tmp_path / "calls"
    return start


def test_every_waiting_lead_is_called_once_and_updated(go):
    server = FakeCRM([*THREE, person(4, 4, resolution="DND"), person(5, 5, resolution="Scheduled")])
    assert go(server) == "321" and go.end == "Done: 3 of 3 called."
    assert [path for path, _ in server.noted] == ["leads/lead 3/notes", "leads/lead 2/notes", "leads/lead 1/notes"]
    assert [change["resolution_name"] for change in server.changes] == ["Not Interested"] * 3
    assert len(go.asked) == 1 and "3 phones" in go.asked[0]  # one question for all of them
    assert go(server) == "" and go.end == "Nobody is waiting for a call."


def test_nobody_is_called_without_a_yes(go):
    assert go(FakeCRM(THREE), typed="no") == "" and go.end == "Nothing was called."


def test_without_the_setting_only_the_named_numbers_ring(go, monkeypatch):
    monkeypatch.setattr(settings, "call_all_leads", False)
    monkeypatch.setattr(settings, "live_allowed_numbers", "9000000002")
    assert go(FakeCRM(THREE)) == "2"


def test_it_can_stop_after_a_few_calls(go):
    assert go(FakeCRM(THREE), most=2) == "32" and go.end == "Done: 2 of 2 called."


def test_stopping_lets_the_running_call_end(go):
    server = FakeCRM(THREE)

    def stop(phone, desk):
        desk.stopping = True
    assert go(server, on_call=stop) == "3" and go.end == "Stopped after 1 of 3 calls: as asked." and len(server.notes) == 1


def test_it_stops_when_calling_hours_end(go, monkeypatch):
    def evening(phone, desk):
        monkeypatch.setattr(settings, "call_window_end", 0)
    assert go(FakeCRM(THREE), on_call=evening) == "3" and "calls are allowed from" in go.end


def test_a_lead_that_becomes_dnd_during_the_run_is_not_called(go):
    server = FakeCRM(THREE)

    def mark(phone, desk):
        server.leads[1] = {**server.leads[1], "resolution": "DND"}
    assert go(server, on_call=mark) == "31" and go.end == "Done: 2 of 3 called."


def test_one_call_that_cannot_start_is_passed_over_but_two_stop_the_run(go):
    def refuse(numbers):
        def on_call(phone, desk):
            if phone[-1] in numbers:
                raise caller.NotCalled("Plivo refused the call: 400")
        return on_call
    server = FakeCRM(THREE)
    assert go(server, on_call=refuse("3")) == "321" and go.end == "Done: 2 of 3 called." and len(server.notes) == 2
    server = FakeCRM(THREE)
    assert go(server, on_call=refuse("32")) == "32" and "two in a row" in go.end and "Plivo refused" in go.end and not server.notes


def test_nobody_is_called_twice_because_the_crm_was_down(go):
    server = FakeCRM(THREE)

    def down(phone, desk):
        server.error = 500
    assert go(server, on_call=down) == "3" and "two in a row" in go.end and not server.notes  # the CRM fails for the others too
    server.error = None
    assert go(server) == "21"  # the result of the first call is sent before anyone is called
    assert [path for path, _ in server.noted] == ["leads/lead 3/notes", "leads/lead 2/notes", "leads/lead 1/notes"]


def test_a_lead_whose_result_the_crm_still_refuses_is_left_alone(go, monkeypatch):
    go.calls.mkdir()
    (go.calls / "x.json").write_text(json.dumps({"lead_id": "lead 3", "in_crm": False}))  # cannot be sent: it is broken
    monkeypatch.setattr(workflow, "send", lambda file, crm, models=None: (_ for _ in ()).throw(workflow.CRMError("404")) if file.name == "x.json"
                        else ({**json.loads(file.read_text(encoding="utf-8")), "resolution": "x"}, []))
    assert go(FakeCRM(THREE)) == "21"


def test_the_weakest_model_is_not_used_for_real_leads(monkeypatch):
    class Few:
        names = ["good", "weak"]

        def ask(self, system, messages, names):
            self.left = "3" if names == ["good"] else "90"

    class Voice(FakeSpeech):
        async def transcribe(self, sound):
            return "Hello"
    monkeypatch.setattr(workflow, "Models", Few)
    for real, ready in ((True, False), (False, True)):
        said = []
        monkeypatch.setattr(settings, "call_all_leads", real)
        assert asyncio.run(workflow.check(Voice(), Line(), "+919000000001", said.append)) is ready
        assert any("weakest model" in line for line in said) is real


@pytest.mark.parametrize("arguments", [["--to", "9111111111"], ["--to", "nonsense"], []])
def test_without_a_lead_only_your_own_phones_ring(monkeypatch, capsys, arguments):
    monkeypatch.setattr(settings, "call_all_leads", True)
    monkeypatch.setattr(settings, "live_allowed_numbers", "9000000001,9000000002")
    monkeypatch.setattr("sys.stdout.reconfigure", lambda **k: None, raising=False)
    monkeypatch.setattr(main, "call", lambda *a: pytest.fail("called"))
    monkeypatch.setattr("sys.argv", ["main.py", *arguments])
    assert main.main() == 1 and "LIVE_ALLOWED_NUMBERS" in capsys.readouterr().out


def test_another_crm_needs_only_other_settings(go, monkeypatch):
    for name, value in (("crm_base_url", "https://real.example/api/v2/"), ("crm_api_key", "real-key"), ("crm_service", ""),
                        ("crm_resolutions", "Hot, Lost")):
        monkeypatch.setattr(settings, name, value)

    class RealCRM(FakeCRM):
        def __call__(self, request):
            assert request.url.host == "real.example" and request.headers["authorization"] == "Bearer real-key"
            assert "service" not in request.url.params
            address = request.url.copy_with(path=request.url.path.replace("/api/v2/", "/api/marketplace/"))
            return super().__call__(httpx.Request(request.method, address, content=request.content))
    server = RealCRM(THREE)
    assert go(server) == "321" and len(server.notes) == 3 and go.end == "Done: 3 of 3 called."
    assert not any("resolution_name" in change for change in server.changes)  # "Not Interested" does not exist there


@pytest.mark.skipif(workflow.sys.platform != "win32", reason="only laptops with Windows")
def test_the_computer_stays_awake_during_calls():
    """A real call was cut off when the laptop went to sleep after 3 minutes."""
    import ctypes
    assert workflow.stay_awake()
    assert ctypes.windll.kernel32.SetThreadExecutionState(0x80000000) & 0xFFFFFFFF == 0x80000003  # what was set before; this also ends it
