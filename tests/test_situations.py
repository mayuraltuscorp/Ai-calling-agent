"""Knowing the person, and what real calls run into."""
from datetime import datetime, timedelta

import pytest

from brain import rules
from brain.agent import IST, LINES
from conftest import plan

DEV = {"id": "1", "name": "Dev Kumar", "company": "Sharma Textiles", "product": "BSSO"}
SPOKE = {**DEV, "last_call": {"date": "29 December", "business": "Pharmaceuticals", "problem": "Moving goods takes his whole day"}}


# ---- the person ----

@pytest.mark.parametrize("raw, name", [("Dev", "Dev"), ("RAHUL SHARMA", "Rahul"), ("mr. amit", "Amit"), ("CA Neha Shah", "Neha"), ("राहुल", "राहुल"),
                                       ("zzz zzz", ""), ("Test Lead", ""), ("9876543210", ""), ("a@b.com", ""), ("", ""), (None, ""), ("K", "")])
def test_only_real_names_are_said(raw, name):
    assert rules.first_name(raw) == name


@pytest.mark.parametrize("raw, name", [("Sharma  Textiles", "Sharma Textiles"), ("NA", ""), ("zzzz", ""), ("-", ""), (None, ""), ("test", ""), ("3M India", "3M India")])
def test_only_real_companies_are_said(raw, name):
    assert rules.company_name(raw) == name


def test_without_a_lead_nothing_changes(make_agent):
    assert make_agent().opening == LINES["opening"][0]
    assert make_agent(lead={"name": "zzz zzz"}).opening == LINES["opening"][0]


def test_the_name_is_spoken_but_never_sent(make_agent):
    agent = make_agent(lead=DEV)
    assert agent.opening.startswith("Hello Dev, I am an AI assistant") and "transcribed" in agent.opening
    answer = agent.reply("yes go ahead please")
    assert "What does Sharma Textiles do?" in answer
    assert "Dev" not in str(agent.fake.seen).replace("Devanagari", "") and "Sharma Textiles" in str(agent.fake.seen)
    agent.outcome, agent.when = "meeting", datetime.now(IST)
    assert agent.reply("no thank you bye") == "Thank you for your time, Dev. Goodbye."


def test_the_last_call_is_picked_up(make_agent):
    agent = make_agent(plan(say="Last time moving goods took your whole day.", ask="Is that still so?"), lead=SPOKE)
    assert "Is that still so?" in agent.reply("yes tell me")
    asked = agent.fake.seen[0]["messages"][0]["content"]
    assert "You spoke before." in asked and "spoke before, on" not in asked and "Moving goods" in asked
    agent.reply("yes it is still the same problem")
    assert "You spoke before" not in agent.fake.seen[1]["messages"][0]["content"]
    assert agent.result()["notes"]["business"] == "Pharmaceuticals"


# ---- a bad moment ----

@pytest.mark.parametrize("text, busy", [
    ("I'm driving right now", True), ("sorry I am in a meeting", True), ("call me later", True), ("मैं गाड़ी चला रहा हूँ", True),
    ("अभी मैं busy हूँ", True), ("मैं meeting में हूँ", True), ("बाद में call करना", True),
    ("I am busy with orders all day because my staff calls me", False), ("the staff is busy and I do everything", False),
    ("I'm busy but tell me quickly", False), ("we are driving sales with ads", False), ("my drivers are always late", False),
    ("मेरा staff busy रहता है", False), ("जल्दी बताइए अभी busy हूँ", False), ("my meetings take the whole day", False)])
def test_who_cannot_talk_now(text, busy):
    assert rules.is_busy(text, first=False) is busy


def test_busy_is_an_excuse_only_at_the_start(make_agent):
    assert "When should we call you back" in make_agent().reply("I am busy")
    agent = make_agent()
    agent.reply("I run a bakery with three shops")
    assert "call you back" not in agent.reply("I am very busy")


def test_a_driver_is_let_go_quickly(make_agent):
    day = datetime.now(IST) + timedelta(days=1)
    agent = make_agent(plan(action="continue", when=f"{day:%Y-%m-%d}T17:00", say="Sure.", ask="What does your business do?"))
    assert agent.reply("I'm driving") == "No problem. When should we call you back?" and not agent.fake.seen
    answer = agent.reply("tomorrow at 5 pm")
    assert "at 5 PM. Goodbye." in answer and "?" not in answer and agent.ended and agent.outcome == "callback" and agent.when.hour == 17


def test_a_driver_who_names_no_time_is_let_go_too(make_agent):
    agent = make_agent()
    agent.reply("मैं गाड़ी चला रहा हूँ")
    assert "बाद में call" in agent.reply("कभी भी") and agent.ended and agent.outcome == "callback" and not agent.fake.seen


def test_busy_but_curious_goes_on(make_agent):
    agent = make_agent(plan(say="We build systems.", ask="What does your business do?"))
    agent.reply("I am in a meeting")
    assert "What does your business do?" in agent.reply("okay tell me quickly") and not agent.busy and agent.outcome == "incomplete"


def test_somebody_else_answers(make_agent):
    agent = make_agent(plan(say="This is the AI assistant of Altus Corp.", action="continue"), lead=DEV)
    assert "good time to call again" in agent.reply("sir is not here")
    answer = agent.reply("who is calling?")
    assert "AI assistant" in answer and "day and time" in answer and "Somebody else answered" in agent.fake.seen[0]["messages"][0]["content"]
    assert rules.not_here("Dev is out", "Dev") and rules.not_here("सर अभी नहीं हैं") and not rules.not_here("my manager is not good")


# ---- waiting, machines, anger ----

@pytest.mark.parametrize("text, wait", [("one minute please", True), ("hold on", True), ("एक मिनट रुकिए", True), ("just a second", True),
                                        ("yes you have one minute", False), ("one minute only", False), ("it takes a minute", False),
                                        ("I waste one hour per order", False), ("2 मिनट बाद", False), ("we had a moment of growth in sales last year with it", False)])
def test_who_asks_to_wait(text, wait):
    assert rules.asks_to_wait(text) is wait


def test_it_waits_and_takes_up_the_question_again(make_agent):
    agent = make_agent(plan(say="", ask="What does your business do?"))
    agent.reply("yes please go on")
    assert agent.reply("one minute") == "Sure, take your time." and agent.holding
    assert agent.reply("put that box over there") == ""
    assert agent.reply("yes sorry I am back") == "What does your business do?" and not agent.holding and len(agent.fake.seen) == 1


def test_waiting_keeps_the_email_question(make_agent):
    agent = make_agent()
    agent.when, agent.asking = datetime.now(IST), "email"
    agent.line("email_please")
    agent.reply("one second")
    assert "email address" in agent.reply("yes") and agent.asking == "email" and not agent.misses


def test_words_for_somebody_else_are_left_alone_once(make_agent):
    agent = make_agent(plan(action="wait"), plan(action="wait"))
    assert agent.reply("[unclear] did you lock the door") == ""
    assert agent.reply("[unclear] and the lights") != ""  # never silent twice
    assert make_agent(plan(action="wait")).reply("my business is textiles") != ""


@pytest.mark.parametrize("text", ["Please leave a message after the tone", "The person you are calling is currently switched off", "जिस व्यक्ति को आप call कर रहे हैं"])
def test_a_machine_gets_no_sales_talk(make_agent, text):
    agent = make_agent()
    assert agent.reply(text) == "" and agent.ended and agent.outcome == "no_answer" and not agent.fake.seen


def test_an_angry_person_gets_an_apology_and_no_pitch(make_agent):
    agent = make_agent(plan(action="not_interested"))
    assert "sorry for the disturbance" in agent.reply("why do you people keep calling me")
    agent.reply("just not interested")
    assert agent.ended and agent.outcome == "not_interested" and not agent.persuaded
    agent = make_agent()
    agent.reply("you are wasting my time")
    agent.reply("yes")
    assert agent.outcome == "opt_out"


@pytest.mark.parametrize("text", ["मैं staff से परेशान हूँ", "my team is wasting material", "customers irritate me", "I am fed up of managing everything"])
def test_trouble_in_the_business_is_not_anger_at_us(text):
    assert not rules.is_annoyed(text)


def test_an_unanswered_call_does_not_repeat_the_old_notes(make_agent):
    agent = make_agent(lead=SPOKE)
    agent.reply("please leave a message after the beep")
    assert "business" not in agent.result()["notes"]
    agent = make_agent(lead=SPOKE)
    agent.reply("I'm driving")
    agent.reply("okay")
    assert agent.outcome == "callback" and not agent.result()["notes"]


def test_a_new_person_on_the_phone_hears_who_is_calling(make_agent):
    agent = make_agent(lead=DEV)
    agent.reply("sir is not here")
    assert agent.reply("one minute, I will call him") == "Sure, take your time."
    assert agent.reply("hello") == agent.opening and not agent.busy and agent.outcome == "incomplete"


def test_noise_does_not_end_the_call(make_agent):
    agent = make_agent()
    agent.reply("I'm driving")
    assert agent.reply("[unclear]") and not agent.ended


def test_sorry_means_say_it_again(make_agent):
    agent = make_agent(plan(say="I see.", ask="How many hours does it take?"))
    agent.reply("my staff asks me everything")
    assert agent.reply("Sorry?") == "How many hours does it take?" and len(agent.fake.seen) == 1
    assert not rules.did_not_hear("sorry I am not interested")


def agreed(make_agent, *plans):
    agent = make_agent(*plans)
    agent.overviewed = agent.offered = agent.hindi = True
    agent.when, agent.email, agent.outcome = datetime.now(IST) + timedelta(days=1), "a@b.com", "meeting"
    agent._agent_says(agent._line("email_done").format(when="कल 3 बजे"))
    return agent


@pytest.mark.parametrize("text", ["ठीक है धन्यवाद", "OK thank you", "[unclear] thanks", "शुक्रिया"])
def test_thank_you_ends_an_agreed_call(make_agent, text):
    agent = agreed(make_agent)
    agent.reply(text)
    assert agent.ended and agent.outcome == "meeting" and agent.when and not agent.fake.seen


def test_okay_after_the_last_words_ends_the_call(make_agent):
    agent = agreed(make_agent, plan(say="हम कल 3 बजे मिलेंगे।", ask=""))
    assert agent.reply("[unclear] अच्छा yes") == "जी, बोलिए।"
    agent.reply("[unclear] OK")
    assert agent.ended


def test_the_same_sentence_is_not_said_again_after_all_is_agreed(make_agent):
    same = plan(say="हम बुधवार को 3 बजे Google Meet पर मिलेंगे।", ask="")
    agent = agreed(make_agent, same, same)
    agent.reply("मैं office में रहूँगा उस दिन")
    assert not agent.ended
    assert agent.reply("मेरे partner भी वहाँ रहेंगे") == "आपके समय के लिए धन्यवाद। नमस्ते।" and agent.ended


def test_a_question_after_everything_is_agreed_is_still_answered(make_agent):
    agent = agreed(make_agent, plan(say="वो 15 minutes की बात होगी।", ask=""))
    agent.reply("धन्यवाद, लेकिन कितना time लगेगा?")
    assert not agent.ended and len(agent.fake.seen) == 1


def test_it_does_not_claim_to_have_booked_or_sent_anything(make_agent):
    agent = make_agent(plan(action="offer", say="मैं आपका slot book कर देती हूँ।", ask=""), plan(say="मैं आपको link भेज दूँगी।", ask=""))
    agent.overviewed = agent.hindi = True
    assert "book" not in agent.reply("BSS वाला ठीक लगता है मुझे")
    agent.when, agent.offered, agent.asking = datetime.now(IST) + timedelta(days=1), True, "email"
    assert "भेज दूँगी" not in agent.reply("ठीक है तो अभी क्या है?")
