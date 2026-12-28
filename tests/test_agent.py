"""Reasoning: what the agent does with the model's answer, and what it refuses to say."""
from datetime import date, datetime, timedelta

import pytest

import rules
from agent import FACTS, IST
from conftest import plan

STOP = ["Don't call me again", "you people never call me again", "tell your staff do not call me", "please stop calling", "remove my number", "take me off your list", "no more calls",
        "mujhe call mat karo", "मुझे दोबारा call मत करना", "कॉल मत कीजिए", "फोन करना बंद करो", "नंबर हटा दो",
        "अभी नहीं और मुझे दोबारा कॉल मत करना"]
NOT_STOP = ["Should I stop calling my customers?", "Don't call now, call me tomorrow", "अभी call मत करो, कल call करना",
            "yes tell me", "My staff never message on time", "How much does it cost?"]


@pytest.mark.parametrize("text", STOP)
def test_stop_requests_never_reach_the_model(make_agent, text):
    agent = make_agent()
    agent.reply(text)
    assert agent.ended and agent.outcome == "opt_out" and not agent.fake.seen


@pytest.mark.parametrize("text", NOT_STOP)
def test_other_sentences_do_not_stop_the_call(text):
    assert rules.stop_request(text) is None


def test_wrong_number(make_agent):
    agent = make_agent()
    agent.reply("sorry, wrong number")
    assert agent.ended and agent.outcome == "wrong_number"


def test_the_model_can_also_notice_a_stop_request(make_agent):
    agent = make_agent(plan(action="opt_out"))
    assert "not call you again" in agent.reply("I would rather you people left me in peace for good")
    assert agent.outcome == "opt_out"


@pytest.mark.parametrize("line, fact", [
    ("The fee is 2 lakh 97 thousand rupees plus GST.", "bss_fees"), ("It is ₹2,97,000, or 12 of ₹27,000.", "bss_fees"),
    ("फीस 2 लाख 97 हज़ार रुपये plus GST है।", "bss_fees"), ("It takes six months with 25 founders.", "bss_overview"),
    ("There is no refund, but there is a free repeat.", "bss_refund"), ("I cannot offer a discount.", "bss_fees"),
    ("You run 5 shops.", "company")])
def test_facts_may_be_said(line, fact):
    assert rules.unsupported(line, FACTS[fact], "I run five shops") is None


@pytest.mark.parametrize("line, fact", [
    ("Yes, you can have it for 2 lakh.", "bss_fees"), ("The fee is 1 lakh 50 thousand.", "bss_fees"),
    ("You will get a 10 percent discount.", "bss_fees"), ("We can give you a discount.", "bss_fees"),
    ("Your sales will double.", "bss_overview"), ("आपकी sales दोगुनी होगी।", "bss_overview"),
    ("It is a 30 minute session.", "bss_overview"), ("We guarantee it.", "bss_overview"), ("It costs 97 thousand.", "ps_overview")])
def test_invented_claims_are_caught(line, fact):
    assert rules.unsupported(line, FACTS[fact], "can you do it for 2 lakh?")


def test_an_invented_price_is_not_spoken(make_agent):
    agent = make_agent(plan(say="Sure, 2 lakh is fine.", ask="Shall we start?", facts=["bss_fees"]))
    answer = agent.reply("Do it for 2 lakh and I pay today")
    assert "2 lakh" not in answer and "colleague will confirm" in answer
    assert agent.unanswered == ["Do it for 2 lakh and I pay today"]


def test_the_true_part_of_an_answer_is_kept(make_agent):
    agent = make_agent(plan(say="The BSS fee is 2 lakh 97 thousand plus GST. Your sales will double.", facts=[]))
    answer = agent.reply("What does it cost and what do I get?")
    assert "2 lakh 97 thousand" in answer and "double" not in answer and "colleague will confirm" in answer


def test_the_fee_of_one_program_is_not_said_about_the_other(make_agent):
    agent = make_agent(plan(say="The PS fee is 2 lakh 97 thousand plus GST.", facts=["bss_fees"]))
    assert "97" not in agent.reply("What does PS cost?")


@pytest.mark.parametrize("text, asked, named", [
    ("I run a chain of 5 bakeries", False, False), ("we work 10 hours", False, False), ("If I pay today", False, False), ("day after around 4", False, True),
    ("कल शाम को पाँच बजे", False, True), ("4 is fine", True, True), ("4 is fine", False, False), ("call me in 2 hours", False, True)])
def test_what_counts_as_a_time(text, asked, named):
    assert rules.names_a_time(text, asked) is named


@pytest.mark.parametrize("text, day, right", [
    ("day after around 4", 30, True), ("tomorrow I travel, day after at 4", 30, True), ("day after around 4", 31, False),
    ("कल शाम को पाँच बजे", 29, True), ("कल शाम को पाँच बजे", 30, False), ("Wednesday at 4", 30, True),
    ("बुधवार को", 31, False), ("in the evening", 28, True), ("परसों", 30, True)])
def test_the_day_must_match_the_words(text, day, right):
    monday = date(2026, 12, 28)
    assert rules.right_day(text, date(2026, 12, day), monday) is right
    assert not rules.right_day(text, date(2027, 1, 30), monday)


def test_yes_only_answers_do_not_repeat_the_question(make_agent):
    """The first real call: the caller said yes three times and heard the same question three times."""
    first = plan(say="", ask="What does your business do?")
    agent = make_agent(first, first, plan(say="", ask="Is it a shop, a factory or a service?"), plan(say="", ask="Is it a team?"))
    assert agent.reply("haan") == "What does your business do?"
    assert agent.reply("yes") == "Is it a shop, a factory or a service?"
    assert "already asked: What does your business do?" in agent.fake.seen[2]["messages"][0]["content"]
    agent.reply("yes yes")
    assert "only yes" in agent.fake.seen[3]["messages"][0]["content"]


def test_a_single_haan_does_not_change_the_language(make_agent):
    agent = make_agent(plan(language="hi"))
    agent.reply("हाँ")
    assert not agent.hindi
    agent.reply("मेरी दुकान है")
    assert agent.hindi


def test_a_meeting_is_noted_and_the_call_can_go_on(make_agent):
    day = datetime.now(IST) + timedelta(days=2)
    agent = make_agent(plan(action="meeting", when=f"{day:%Y-%m-%d}T16:00"))
    answer = agent.reply("day after tomorrow at 4")
    assert "at 4 PM" in answer and not agent.ended
    assert agent.reply("no, that is all") == "Thank you for your time. Goodbye."
    result = agent.result()
    assert result["outcome"] == "meeting" and result["follow_up_at"].endswith("16:00:00+05:30")


def test_a_time_the_caller_never_named_is_not_saved(make_agent):
    day = datetime.now(IST) + timedelta(days=1)
    agent = make_agent(plan(action="meeting", when=f"{day:%Y-%m-%d}T10:00"))
    assert "What day and time" in agent.reply("yes I would like to talk to someone")
    assert agent.when is None


def test_stop_said_over_the_goodbye_counts(make_agent):
    agent = make_agent(plan(action="goodbye"))
    agent.reply("bye")
    agent.late_words("and don't call me again")
    assert agent.outcome == "opt_out"


def test_the_next_model_answers_when_one_is_out_of_quota(make_agent):
    agent = make_agent(429, plan(say="Tell me more."))
    assert agent.reply("I run a bakery") == "Tell me more."
    agent.reply("with five shops")
    assert [request["model"] for request in agent.fake.seen] == ["first", "second", "second"]


def test_when_no_model_works_a_colleague_calls_back(make_agent):
    agent = make_agent(500)
    assert "say it again" in agent.reply("I run a bakery")
    assert "colleague will call you back" in agent.reply("I run a bakery")
    assert agent.ended and agent.unanswered


def test_numbers_and_emails_are_not_sent_to_the_model(make_agent):
    agent = make_agent()
    agent.reply("write to me at a@b.com or 98765 43210")
    sent = str(agent.fake.seen[0]["messages"][1])
    assert "a@b.com" not in sent and "98765" not in sent


def test_unknown_notes_are_not_kept(make_agent):
    agent = make_agent(plan(notes={"business": "bakery", "budget": "unknown", "invented": "x"}))
    agent.reply("I run a bakery")
    assert agent.notes == {"business": "bakery"}
