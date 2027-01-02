"""Reminder calls before an orientation: the talk, who is called, and what the CRM gets. Nothing real is called."""
import asyncio
import time
from datetime import datetime, timedelta

import httpx
import pytest

import main
import workflow
from brain import agent as brain
from brain.agent import IST, LINES, Agent, Models, reminder_of
from config import settings
from conftest import FakeModel, plan
from test_call import FakeSpeech
from test_crm import FakeCRM, connect, lead, models
from test_service import button, crm  # noqa: F401 (fixtures)
from test_workflow import Line

LEAD = {"id": "r-1", "name": "Rahul Sharma", "introducer": "Asha Mehta"}


@pytest.fixture(autouse=True)
def tomorrow(monkeypatch):
    """The BSSO is tomorrow at 4:30, the date of the PSO is not known."""
    when = (datetime.now(IST) + timedelta(days=1)).replace(hour=16, minute=30, second=0, microsecond=0)
    for module in (brain, workflow, main):
        monkeypatch.setattr(module, "NEXT", {"bss_": when})
    return when


def talk(*answers, lead=LEAD):
    fake = FakeModel(*(answers or (plan(),)))
    agent = Agent(lead, Models(httpx.MockTransport(fake)), remind="bss_")
    agent.fake = fake
    return agent


# ---- the talk ----

def test_a_reminder_from_start_to_end(tomorrow):
    agent = talk()
    assert agent.opening.endswith("Am I speaking with Rahul Sharma?") and "transcribed" in agent.opening
    said = agent.reply("yes speaking")
    assert said.startswith("This is a short reminder: the Business Scale-Up Shastra orientation, BSSO, is on") and "at 4:30 PM. Will you be able to join?" in said
    assert f"{tomorrow.day} {tomorrow:%B}" in said and "Asha" not in said
    assert agent.reply("yes, I will be there") == LINES["remind_yes"][0]
    assert agent.reply("no, that's all") == LINES["goodbye"][0] and agent.ended and not agent.fake.seen
    result = agent.result()
    assert (result["outcome"], result["reminder"], result["summary"], result["follow_up_at"]) == ("attending", reminder_of("bss_"), "", None)


def test_a_reminder_in_hindi():
    agent = talk()
    said = agent.reply("हाँ जी मैं बोल रहा हूँ")
    assert said.startswith("एक छोटा सा reminder है: Business Scale-Up Shastra orientation, यानी BSSO,") and "4:30 बजे" in said
    assert agent.reply("नहीं मैं नहीं आ पाऊंगा") == LINES["remind_no"][1] and agent.outcome == "not_attending"


@pytest.mark.parametrize("text, comes", [("yes", True), ("sure", True), ("of course", True), ("हाँ ज़रूर आऊँगा", True), ("I'll definitely join", True), ("no", False), ("I can't come", False),
                                         ("sorry I won't be able to", False), ("मुश्किल है", False), ("not interested", False), ("is it online?", None), ("let me see", None)])
def test_whether_they_come(text, comes):
    from brain import rules
    assert rules.will_come(text) is comes


@pytest.mark.parametrize("text", ["I am busy", "yes, what is this about?", "not interested"])
def test_everybody_hears_the_one_sentence_first(text):
    agent = talk()
    assert agent.reply(text).startswith("This is a short reminder") and not agent.fake.seen


def test_without_a_name_the_reminder_comes_at_once():
    agent = talk(lead=None)
    assert "Am I speaking" not in agent.opening and agent.opening.endswith("Will you be able to join?") and "2 minutes" not in agent.opening


def test_questions_are_answered_and_nothing_is_sold():
    agent = talk(plan(say="It is a live session of 3 hours.", ask="What does your business do?", facts=["bss_orientation"]),
                 plan(say="It suits companies that need systems.", action="offer"), plan(action="overview", say="It is free to attend.", facts=["bss_orientation"]))
    agent.reply("yes")
    assert agent.reply("how long will it take?") == "It is a live session of 3 hours. Will you be able to join?"
    for question in ("who should come?", "tell me more about it?"):
        said = agent.reply(question)
        assert "Mitul" not in said and "challenge" not in said and "business do" not in said and said.endswith("Will you be able to join?")
    system = agent.fake.seen[0]["messages"][0]["content"]
    assert "only a reminder of the BSSO on" in system and "Sell nothing" in system and "15 minutes were offered" not in system and "Rahul" not in str(agent.fake.seen)


def test_a_question_that_was_heard_badly_never_ends_the_call():
    """The first real reminder, 31 Dec 2026: the model said goodbye, twice."""
    agent = talk(plan(action="goodbye"), plan(action="goodbye"), plan(say="The joining link comes by email.", facts=["bss_orientation"]))
    agent.reply("[unclear] yes"), agent.reply("हाँ")
    agent.interrupted()
    assert agent.reply("[unclear] क्या नाम है? yes") in LINES["repeat"] and not agent.ended
    assert agent.reply("yes could you please tell me how it reaches me?") == "The joining link comes by email."
    assert not agent.ended and agent.outcome == "attending" and not agent.unanswered
    agent.reply("no, that's all")
    assert agent.ended and agent.outcome == "attending"  # "joining link" is not the question whether they join


def test_who_is_reminded_has_registered_already():
    """The second real reminder, 31 Dec 2026: "You will receive the Google Meet link by email shortly after you register"."""
    agent = talk()
    agent.reply("yes")
    said = agent.reply("और yes where is the location? जी")
    assert said == f"It is online, and the joining link comes to you by email. {LINES['remind_yes'][0]}" and agent.outcome == "attending"
    said = agent.reply("when will I get the Google Meet link?")
    assert said == "It is online, and the joining link comes to you by email. If you do not have the link yet, I will ask the team to send it."
    assert not agent.fake.seen and agent.result()["summary"] == "Colleague to answer: (please check that they have the joining link)."
    agent.reply("[unclear] हाँ")
    assert agent.ended and agent.outcome == "attending"


def test_where_it_is_does_not_say_that_they_come():
    agent = talk()
    agent.reply("yes")
    assert agent.reply("where is it?") == "It is online, and the joining link comes to you by email. Will you be able to join?" and agent.outcome == "incomplete"
    assert agent.reply("link कब मिलेगा और कैसे मिलेगा?").startswith("यह online है")


@pytest.mark.parametrize("wrong", ["You will get the link by email shortly after you register.", "Please register on the website first.", "It is on Google Meet.",
                                   "Once you are registered, the team sends the link.", "The link comes after registration."])
def test_a_model_cannot_send_them_to_the_registration(wrong):
    agent = talk(plan(say=f"It is a live session of 3 hours. {wrong}", facts=["bss_orientation", "team"], notes={"problem": "link request", "timeline": "soon"}))
    agent.reply("yes")
    said = agent.reply("what happens in it?")
    assert said.startswith("It is a live session of 3 hours.") and wrong not in said and "egist" not in said and agent.result()["notes"] == {}
    prompt = agent.fake.seen[0]["messages"][0]["content"]
    assert "registered for it already" in prompt
    assert "after registration" not in prompt and "15 minute Google Meet" not in prompt and "Joining BSS is by application" not in prompt


@pytest.mark.parametrize("text, asks", [("where is the location?", "place"), ("location क्या है", "place"), ("कहाँ पर है?", "place"), ("is it online or offline?", "place"), ("how do I join?", "link"),
                                        ("I have not received the link", "link"), ("link भेज दीजिए", "link"), ("I have received the link", ""), ("link मिल गया है", ""),
                                        ("where are you calling from?", ""), ("आप कहाँ से बोल रहे हैं?", ""), ("where did you get my number?", ""), ("yes I will come", "")])
def test_whether_they_ask_where(text, asks):
    from brain import rules
    assert rules.asks_where(text) == asks


def test_google_meet_is_not_claimed_for_an_orientation_in_a_sales_call():
    agent = Agent(LEAD, Models(httpx.MockTransport(FakeModel(plan()))))
    assert agent._joining("The orientation is a live session on Google Meet.") and not agent._joining("Mitul explains the orientation in a 15 minute Google Meet call.")
    assert not agent._joining("The joining link comes by email after registration.")  # who has not registered yet may hear it


@pytest.mark.parametrize("text, ends", [("what was that, okay thank you bye", True), ("क्या नाम है?", False)])
def test_a_farewell_still_ends_it(text, ends):
    agent = talk(plan(action="goodbye"), plan(action="goodbye"), plan(action="goodbye"), plan(action="goodbye"))
    agent.reply("yes"), agent.reply("yes")
    agent.reply(text)
    assert agent.ended == ends
    agent.ended or agent.reply(text)  # asked to repeat once only, so it is no endless loop
    assert agent.ended


def test_yes_to_anything_else_asks_what():
    agent = talk()
    agent.reply("yes"), agent.reply("yes")
    assert agent.reply("yes") in LINES["email_go"] and not agent.ended


def test_the_answer_can_come_with_a_question():
    agent = talk(plan(action="meeting", say="It is a live session of 3 hours.", facts=["bss_orientation"]))
    agent.reply("yes")
    assert agent.reply("yes I will come, how long is it?") == f"It is a live session of 3 hours. {LINES['remind_yes'][0]}" and agent.outcome == "attending"
    assert agent.reply("where is the link?").strip() and agent.outcome == "attending"  # said once, not twice


@pytest.mark.parametrize("question, model, outcome", [
    ("who will take the session?", "meeting", "incomplete"), ("will you be there?", "meeting", "incomplete"), ("what will I learn when I join?", "meeting", "incomplete"),
    ("can I bring my partner?", "not_interested", "incomplete"), ("session कौन लेगा?", "meeting", "incomplete"),
    ("yes, how long is it?", "meeting", "attending"), ("I will come, how long is it?", "continue", "incomplete"), ("हाँ आऊँगा, कितनी देर का है?", "meeting", "attending"),
    ("I can't come, is there another date?", "not_interested", "not_attending"), ("मैं नहीं आ पाऊँगा, अगली date कब है?", "not_interested", "not_attending")])
def test_a_question_is_not_taken_for_a_yes(question, model, outcome):
    """A model with the real AI, 2 Jan 2027: "who will take the session?" became "Will attend"."""
    agent = talk(plan(action=model, say="It is a live session of 3 hours.", facts=["bss_orientation"]))
    agent.reply("yes")
    said = agent.reply(question)
    assert agent.outcome == outcome and (LINES["remind_ask"][agent.hindi] in said) == (outcome == "incomplete")


@pytest.mark.parametrize("question, invented", [
    ("can I bring my business partner?", "Yes, your business partner can join the orientation as well."), ("can my wife come too?", "Of course, she is welcome."),
    ("क्या मैं अपने partner को ला सकता हूँ?", "हाँ, आप partner को भी ला सकते हैं।"), ("who will take the session?", "CA Manan Vasa and his team will lead the session live.")])
def test_what_no_fact_says_is_left_to_a_colleague(question, invented):
    """Said by the real AI on 2 Jan 2027."""
    agent = talk(plan(say=invented, facts=["bss_orientation"]))
    agent.reply("yes")
    said = agent.reply(question)
    assert invented not in said and said == f"{LINES['colleague'][agent.hindi]} {LINES['remind_ask'][agent.hindi]}" and question in agent.result()["summary"]


@pytest.mark.parametrize("right", ["It is a live session with CA Manan Vasa's team.", "You can join online with the link from the email.", "The session takes 3 hours."])
def test_what_the_facts_say_is_still_said(right):
    agent = talk(plan(say=right, facts=["bss_orientation"]))
    agent.reply("yes")
    assert agent.reply("what is it about?").startswith(right)


def test_a_stop_request_and_a_wrong_person_count_here_too():
    agent = talk()
    agent.reply("don't call me again")
    assert agent.ended and agent.outcome == "opt_out"
    agent = talk()
    assert "good time to reach Rahul Sharma" in agent.reply("no, he is out") and "BSSO" not in agent.transcript[-1]["text"]


# ---- who is called, and what the CRM gets ----

def registered(number, stage="Pre BSSO", **changes):
    return lead(f"lead {number}", number, phone=f"900000000{number}", **{"stage": {"name": stage}, "resolution": "Scheduled", "next_follow_up_at": "2099-01-01T10:00:00Z", **changes})


@pytest.fixture
def go(monkeypatch, tmp_path):
    async def ready(*args):
        return True
    for name, value in (("Speech", FakeSpeech), ("Plivo", Line), ("check", ready), ("CALLS", tmp_path / "calls")):
        monkeypatch.setattr(workflow, name, value)
    monkeypatch.setattr(settings, "call_all_leads", True)

    def start(server, typed="1-9", said="yes I will come", outcome=None):
        rung = []

        async def conversation(self, phone, base_url):
            rung.append(phone[-1])
            self.agent.models = models("Do Not Call")
            if outcome:
                self.agent.outcome = outcome
            else:
                self.agent.reply("yes"), self.agent.reply(said)
        monkeypatch.setattr(workflow.PhoneCall, "run", conversation)
        monkeypatch.setattr("builtins.input", lambda prompt: typed)
        start.end = asyncio.run(workflow.remind(connect(server), workflow.Terminal()))
        return "".join(rung)
    return start


def test_only_those_that_were_picked_are_reminded_and_only_the_note_is_added(go, capsys):
    server = FakeCRM([registered(1), registered(2), registered(3), registered(4, "Pre PSO"), registered(5, "BSSO Attended"), registered(6, resolution="DND"),
                      registered(7, resolution="Not Interested"), registered(8, notes=[f"AI reminder call for {reminder_of('bss_')}: Will attend. [ref reminder-1]"])])
    assert sorted(go(server, "1,3")) == ["1", "3"] and "2 of 2 called" in go.end
    shown = capsys.readouterr().out
    assert "1 do not call" in shown and "1 not interested" in shown and "1 reminded already" in shown
    assert len(server.notes) == 2 and server.notes[0].startswith(f"AI reminder call for {reminder_of('bss_')}: Will attend. [ref reminder-") and not server.changes
    crm = connect(server)
    assert crm.current("lead 1")["standing"] == "meeting" and crm.remember(crm.lead("lead 1"))["tries"] == 0  # no sales call
    assert go(server, "1-9") == "2"  # the others were reminded already


def test_their_numbers_can_be_a_range(go):
    assert sorted(go(FakeCRM([registered(n) for n in (1, 2, 3, 4)]), "1, 3-4")) == ["1", "3", "4"]


@pytest.mark.parametrize("typed", ["", "yes", "no", "9", "1 and 2", "all", "-1"])
def test_nobody_is_reminded_without_a_clear_answer(go, typed):
    assert go(FakeCRM([registered(1), registered(2)]), typed) == ""


def test_who_did_not_answer_can_be_reminded_again(go):
    server = FakeCRM([registered(1)])
    assert go(server, outcome="no_answer") == "1" and ": Not answered." in server.notes[0] and not server.changes  # no follow-up is set
    assert go(server) == "1"


def test_a_stop_request_is_written_to_the_lead(go):
    server = FakeCRM([registered(1)])
    assert go(server, said="don't call me again") == "1"
    assert server.changes == [{"resolution_name": "Do Not Call"}] and server.notes[0].startswith("DO NOT CALL THIS PERSON AGAIN. AI reminder call for")


def test_the_fields_get_the_day_and_a_remark_only(go):
    server = FakeCRM([registered(1, custom_data={"last_called_on_3a80a5": "", "calling_remarks_e2f68e": "", "lead_temperature_765573": ""})])
    server.fields = ("last_called_on_3a80a5", "calling_remarks_e2f68e", "lead_temperature_765573")
    go(server)
    assert set(server.custom) == {"last_called_on_3a80a5", "calling_remarks_e2f68e"} and "AI call: Reminder for BSSO on" in server.custom["calling_remarks_e2f68e"]


@pytest.mark.parametrize("days, rings", [(0, True), (1, True), (2, False)])
def test_reminders_go_out_the_day_before_or_on_the_day(go, monkeypatch, days, rings):
    when = datetime.now(IST).replace(hour=23, minute=59, second=59) + timedelta(days=days)
    for module in (brain, workflow):
        monkeypatch.setattr(module, "NEXT", {"bss_": when})
    assert bool(go(FakeCRM([registered(1)]))) == rings
    assert rings or "Coming up: BSSO on" in go.end


def test_without_any_date_it_says_so(go, monkeypatch):
    monkeypatch.setattr(workflow, "NEXT", {})
    assert go(FakeCRM([registered(1)])) == "" and "no date is in facts.yaml" in go.end


# ---- the commands and the API ----

def test_the_commands(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdout.reconfigure", lambda **k: None, raising=False)
    monkeypatch.setattr("builtins.input", lambda *a: "")
    monkeypatch.setattr("sys.argv", ["main.py", "--chat", "--remind"])
    assert main.main() == 0 and "This is a short reminder" in capsys.readouterr().out
    for wrong in (["--remind", "--all"], ["--remind", "--lead", "x", "--chat"], ["--remind", "--crm"], ["--lead", "x"]):
        monkeypatch.setattr("sys.argv", ["main.py", *wrong])
        with pytest.raises(SystemExit):
            main.main()


@pytest.mark.parametrize("typed, product, rings", [("yes", "Business Scaleup Shashtra Orientation", True), ("no", "Business Scaleup Shashtra Orientation", False),
                                                   ("yes", "Productivity Shastra Orientation", False), ("yes", None, False)])
def test_one_lead_can_be_reminded_on_any_day(go, monkeypatch, capsys, typed, product, rings):
    later = (datetime.now(IST) + timedelta(days=8)).replace(hour=16, minute=30)
    for module in (brain, workflow, main):
        monkeypatch.setattr(module, "NEXT", {"bss_": later})
    server = FakeCRM([registered(1, product=product and {"name": product}, notes=[f"AI reminder call for {reminder_of('bss_')}: Will attend. [ref reminder-1]"]), registered(2)])
    go(FakeCRM([]))  # puts the stand-in for the phone call in place
    asked = []
    monkeypatch.setattr("builtins.input", lambda question: (asked.append(question), typed)[1])
    monkeypatch.setattr(main, "CRM", lambda: connect(server))
    monkeypatch.setattr("sys.stdout.reconfigure", lambda **k: None, raising=False)
    monkeypatch.setattr("sys.argv", ["main.py", "--remind", "--lead", "lead 1"])
    assert main.main() == (0 if rings else 1) and len(server.notes) == rings and not server.changes
    shown = capsys.readouterr().out
    assert not asked or f"Did this person register for the {reminder_of('bss_')}, or agree to come?" in asked[0]
    assert (f"is reminded of the {reminder_of('bss_')}" in shown) == (product or "").startswith("Business")


def test_one_lead_that_asked_for_no_calls_is_not_reminded(monkeypatch, capsys):
    monkeypatch.setattr(main, "CRM", lambda: connect(FakeCRM([registered(1, resolution="DND")])))
    monkeypatch.setattr("sys.stdout.reconfigure", lambda **k: None, raising=False)
    monkeypatch.setattr("sys.argv", ["main.py", "--remind", "--lead", "lead 1"])
    assert main.main() == 1 and "asked not to be called again" in capsys.readouterr().out


def test_the_crm_can_start_reminders(button, crm, monkeypatch):  # noqa: F811
    crm.leads[:] = [registered(1, assigned_to="u-1"), registered(2, assigned_to="u-2")]
    monkeypatch.setattr(settings, "call_all_leads", True)
    button.said = "yes"
    assert button.post("/api/remind", json={"lead_ids": ["lead 1"]}).status_code == 400  # not agreed
    assert button.post("/api/remind", json={"agreed": True, "user": "u-1"}).status_code == 422  # nobody chosen
    assert button.post("/api/remind", json={"agreed": True, "user": "u-1", "lead_ids": ["lead 1", "lead 2"]}).status_code == 200
    for _ in range(300):
        state = button.get("/api/state?user=u-1").json()
        if state["run"]["ended"]:
            break
        time.sleep(0.01)
    assert "1 of 1 called" in state["run"]["ended"] and state["run"]["left_out"] == {"assigned to somebody else": 1} and len(button.rung) == 1
    assert button.post("/api/remind", json={"agreed": True, "lead_ids": ["x"]}, headers={"Authorization": "Bearer wrong"}).status_code == 401
