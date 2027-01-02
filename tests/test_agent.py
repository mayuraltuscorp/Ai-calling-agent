"""Reasoning: what the agent does with the model's answer, and what it refuses to say."""
import json
import re
from datetime import date, datetime, timedelta

import httpx
import pytest

from brain import rules
from brain.agent import FACTS, IST, LINES, Models
from conftest import plan

STOP = ["Don't call me again", "you people never call me again", "tell your staff do not call me", "please stop calling", "remove my number", "take me off your list", "no more calls",
        "mujhe call mat karo", "मुझे दोबारा call मत करना", "कॉल मत कीजिए", "फोन करना बंद करो", "नंबर हटा दो",
        "अभी नहीं और मुझे दोबारा कॉल मत करना",
        "मला call करू नका", "मला पुन्हा phone करू नका", "माझा number काढून टाका",  # Marathi
        "मने फरी call ना करता", "मने phone ना करो", "मारो number काढी नाखो"]  # Gujarati
NOT_STOP = ["Should I stop calling my customers?", "Don't call now, call me tomorrow", "अभी call मत करो, कल call करना",
            "yes tell me", "My staff never message on time", "How much does it cost?",
            "आता call करू नका, उद्या करा", "मला नंतर कधीतरी phone करा", "मला mail करू नका", "हमणा call ना करो, काले करजो", "पछी phone करजो",
            "मेरा staff phone नहीं करता"]


@pytest.mark.parametrize("text", STOP)
def test_stop_requests_never_reach_the_model(make_agent, text):
    agent = make_agent()
    agent.reply(text)
    assert agent.ended and agent.outcome == "opt_out" and not agent.fake.seen


@pytest.mark.parametrize("text", NOT_STOP)
def test_other_sentences_do_not_stop_the_call(text):
    assert rules.stop_request(text) is None


@pytest.mark.parametrize("text", ["sorry, wrong number", "चुकीचा number आहे", "खोटो number छे"])
def test_wrong_number(make_agent, text):
    agent = make_agent()
    agent.reply(text)
    assert agent.ended and agent.outcome == "wrong_number"


def test_the_model_can_also_notice_a_stop_request(make_agent):
    agent = make_agent(plan(action="opt_out"))
    assert "not call you again" in agent.reply("I would rather you people left me in peace for good")
    assert agent.outcome == "opt_out"


@pytest.mark.parametrize("line, fact", [
    ("The fee is 2 lakh 97 thousand rupees plus GST.", "bss_fees"), ("It is ₹2,97,000, or 12 of ₹27,000.", "bss_fees"),
    ("फीस 2 लाख 97 हज़ार रुपये plus GST है।", "bss_fees"), ("It takes six months with 25 founders.", "bss_overview"),
    ("There is no refund, but there is a free repeat.", "bss_refund"), ("It can free up your evenings.", "bss_overview"), ("I cannot offer a discount.", "bss_fees"),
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
    ("I run a chain of 5 bakeries", False, False), ("we work 10 hours", False, False), ("If I pay today", False, False), ("I would prefer it now today", True, True), ("आज ही", True, True), ("day after around 4", False, True),
    ("कल शाम को पाँच बजे", False, True), ("4 is fine", True, True), ("4 is fine", False, False), ("call me in 2 hours", False, True)])
def test_what_counts_as_a_time(text, asked, named):
    assert rules.names_a_time(text, asked) is named


@pytest.mark.parametrize("text, day, right", [
    ("day after around 4", 30, True), ("tomorrow I travel, day after at 4", 30, True), ("day after around 4", 31, False),
    ("कल शाम को पाँच बजे", 29, True), ("कल शाम को पाँच बजे", 30, False), ("Wednesday at 4", 30, True), ("today at 5", 28, True), ("आज शाम को", 28, True), ("Monday at 5", 28, True), ("Tuesday at 5", 28, False),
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


def test_a_whole_english_sentence_ends_the_hindi(make_agent):
    agent = make_agent(plan(say="That is a lot to run."))
    agent.hindi = True  # after a misheard word
    agent.reply("I own a manufacturing unit")
    assert not agent.hindi and "Reply in English" in str(agent.fake.seen[0])
    agent.hindi = True
    for text in ("OK send it", "factory का काम", "mera factory hai bhai yahan"):
        assert agent._language(text) != "en"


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
    assert "call you on this number" in agent.reply("no, I do not use email")
    assert agent.reply("no, that is all") == "Thank you for your time. Goodbye."
    result = agent.result()
    assert result["outcome"] == "meeting" and result["follow_up_at"].endswith("16:00:00+05:30")


def test_a_time_the_caller_never_named_is_not_saved(make_agent):
    day = datetime.now(IST) + timedelta(days=1)
    agent = make_agent(plan(action="meeting", when=f"{day:%Y-%m-%d}T10:00"))
    assert "15 minutes" in agent.reply("yes I would like to talk to someone")
    assert "What day and time" in agent.reply("yes")
    assert agent.when is None


def test_stop_said_over_the_goodbye_counts(make_agent):
    agent = make_agent(plan(action="goodbye"))
    agent.reply("bye")
    agent.late_words("and don't call me again")
    assert agent.outcome == "opt_out"


def test_the_next_model_answers_when_one_is_out_of_quota(make_agent):
    agent = make_agent(429, plan(say="Tell me more."))
    assert agent.reply("I run a bakery").startswith("Tell me more.")
    agent.reply("with five shops")
    assert [request["model"] for request in agent.fake.seen] == ["first", "second", "second"]


def test_when_no_model_works_a_colleague_calls_back(make_agent):
    agent = make_agent(500)
    assert "say it again" in agent.reply("I run a bakery")
    assert "two orientations" in agent.reply("I run a bakery")  # goes on without a model once
    assert "colleague will call you back" in agent.reply("the second one")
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


@pytest.mark.parametrize("line, spoken", [
    ("Great. What do you make?", "What do you make?"), ("हाँ, समझ गई। Stock कौन देखता है?", "Stock कौन देखता है?"),
    ("Haan ji, samajh gayi. Stock kaun dekhta hai?", "Stock kaun dekhta hai?"), ("Okay, got it.", ""), ("बहुत बढ़िया। बताइए, आप क्या बनाते हैं?", "बताइए, आप क्या बनाते हैं?"),
    ("That's great to hear. Who decides?", "Who decides?"), ("Good managers need rules.", "Good managers need rules."),
    ("So your managers wait for you.", "So your managers wait for you."), ("Right now it all sits with you.", "Right now it all sits with you.")])
def test_filler_is_not_spoken(line, spoken):
    assert rules.without_filler(line) == spoken


@pytest.mark.parametrize("said, address", [
    ("My email is rahul dot sharma at the rate gmail dot com.", "rahul.sharma@gmail.com"),
    ("it's Rahul.Sharma22@gmail.com, thank you", "rahul.sharma22@gmail.com"),
    ("are a एच you एल at Gmail dot com", "rahul@gmail.com"), ("आर ए एच यू एल ऐट द रेट जीमेल डॉट कॉम", "rahul@gmail.com"),
    ("sales at altus corp dot co dot in", "sales@altuscorp.co.in"), ("rahul twenty two at gmail", "rahul22@gmail.com"),
    ("it is राहुल dot शर्मा at Gmail dot com", "rahul.sharma@gmail.com"), ("अमित at gmail dot com", "amit@gmail.com"), ("rahul dot sharma", None), ("look at it tomorrow at 4", None)])
def test_spoken_email_addresses(said, address):
    assert rules.spoken_email(said) == address


def until_the_email(make_agent, *later):
    day = datetime.now(IST) + timedelta(days=1)
    agent = make_agent(plan(say="BSS fits, because your managers need rules.", action="offer"),
                       plan(action="meeting", when=f"{day:%Y-%m-%d}T16:00"), *later, plan())
    agent.overviewed = True
    answer = agent.reply("so what should I do?")
    assert "Mitul or Rohan" in answer and "15 minutes" in answer and "tomorrow or the day after" in answer
    assert "What day and time" in agent.reply("yes sure")
    assert "Google Meet" in agent.reply("tomorrow at 4 pm") and agent.asking == "email"
    return agent


def test_the_end_of_a_good_call(make_agent):
    agent = until_the_email(make_agent)
    assert "R, A, H, U, L, at gmail dot com" in agent.reply("rahul at gmail dot com")
    assert "Mitul or Rohan will talk to you" in agent.reply("yes that is correct")
    assert "Goodbye" in agent.reply("no that's all") and agent.ended
    result = agent.result()
    assert (result["outcome"], result["email"], result["email_confirmed"]) == ("meeting", "rahul@gmail.com", True)
    assert len(agent.fake.seen) == 2  # the address was understood here


def test_a_wrong_address_is_corrected_and_never_sent_to_the_model(make_agent):
    agent = until_the_email(make_agent, plan(say="It is on Google Meet."))
    agent.reply("rahul at gmail dot com")
    assert "spell it" in agent.reply("no, that is wrong")
    assert "R, O, H, A, N" in agent.reply("rohan at gmail dot com")
    assert "It is on Google Meet." in agent.reply("yes, but is the call on phone or video?") and agent.asking == "confirm"
    assert "gmail" not in str(agent.fake.seen[-1]["messages"][1]) and "R, O, H" not in str(agent.fake.seen[-1]["messages"][1])
    agent.reply("yes")
    assert agent.result()["email"] == "rohan@gmail.com"


@pytest.mark.parametrize("rest", ["U L at the rate gmail dot com", "R A H U L at the rate gmail dot com"])
def test_an_address_that_is_corrected_in_two_parts_is_put_together(make_agent, rest):
    """In a real call only the second part was kept, and the caller said yes to it."""
    agent = until_the_email(make_agent)
    assert "R, A, H, O, O, L" in agent.reply("it's rahool at the rate gmail dot com")
    assert agent.reply("no it's R A H") == "Go ahead, I'm listening."
    assert "That's R, A, H, U, L, at gmail" in agent.reply(rest)
    agent.reply("yes")
    assert agent.result()["email"] == "rahul@gmail.com"
    assert "R A H" not in str([turn for turn in agent.transcript if not turn.get("private")])


def test_an_address_spelled_in_two_parts_is_put_together(make_agent):
    agent = until_the_email(make_agent)
    assert "after the at sign" in agent.reply("R A H")
    assert "That's R, A, H, U, L, at gmail" in agent.reply("U L at gmail dot com")


def test_whoever_chose_one_program_and_asks_about_the_other_hears_both_dates(make_agent, monkeypatch):
    from brain import agent as module
    monkeypatch.setattr(module, "NEXT", {"bss_": datetime(2027, 1, 8, 16, 30, tzinfo=IST)})
    agent = make_agent(plan(say="Good choice."), plan(say="Good choice."))
    agent.overviewed = agent.offered = True
    agent.reply("I would prefer the second one")
    assert "249" in agent.reply("and what does the productivity shastra orientation cost?")
    said = agent.reply("and when is the next orientation?")
    assert "The next BSSO is on Friday 8 January" in said and "next date of the PSO" in said
    assert "BSS" not in agent.reply("when is the next productivity shastra orientation?")


def test_an_address_that_is_never_understood_does_not_trap_the_caller(make_agent):
    agent = until_the_email(make_agent)
    assert "after the at sign" in agent.reply("rahul dot sharma")
    for _ in range(2):
        assert "spell it" in agent.reply("rahul dot sharma dot")
        agent.partial = "x"
    assert "call you on this number" in agent.reply("rahul dot sharma")
    assert agent.asking is None and not agent.result()["email"] and "ask for it" in agent.unanswered[-1]


def test_the_offer_is_made_before_the_goodbye_but_not_after_a_refusal(make_agent):
    agent = make_agent(plan(action="goodbye"), plan(action="not_interested"))
    agent.overviewed = True
    assert "15 minutes" in agent.reply("okay then, thanks") and not agent.ended
    assert "what holds you back" in agent.reply("no, not needed")
    assert agent.reply("I said no") == "No problem at all. Thank you for your time." and agent.ended
    agent = make_agent(plan(action="not_interested"))
    assert "15 minutes" not in agent.reply("I am not interested")


@pytest.mark.parametrize("text, language", [
    ("हम्म so what is the next step?", "en"), ("yes I can do that", "en"), ("मेरी 3 कपड़ों की दुकानें हैं stock का हिसाब नहीं रहता", "hi"),
    ("PS की fees", None), ("mujhe batao", None),
    ("माझं medical store आहे", "hi"), ("मला interest नाही", "hi"), ("मारो medical store छे", "hi"), ("મારો medical store છે અહીં", "hi")])
def test_language_that_leaves_no_doubt(text, language):
    assert rules.script_language(text) == language


def test_the_agent_may_propose_a_time_but_not_a_price(make_agent):
    agent = make_agent(plan(action="offer"), plan(say="Shall we say 11 AM tomorrow?", action="meeting"), plan(say="It is 11 thousand."))
    agent.overviewed = True
    agent.reply("so what next?")
    assert "11 AM" in agent.reply("you decide the time")
    assert "11 thousand" not in agent.reply("and the price?")


def test_the_offer_is_heard_once(make_agent):
    agent = make_agent(plan(say="PS helps you with that.", ask="Shall I plan a 15 minute call with Mitul or Rohan?"))
    agent.overviewed = True
    answer = agent.reply("everything depends on me")
    assert answer.startswith("PS helps you with that. Mitul or Rohan can connect") and answer.count("?") == 1 and agent.offered


def test_an_english_caller_is_never_answered_in_hindi(make_agent):
    hindi = plan(language="hi", say="अगला कदम है एक छोटी सी बातचीत।")
    agent = make_agent(hindi, plan(language="hi", say="The next step is a short talk."), plan(language="hi", say="Fine."))
    assert agent.reply("हम्म so what is the next step?").startswith("The next step is a short talk.")
    agent.reply("tomorrow at 4 PM")
    assert not agent.hindi


def test_the_email_is_asked_for_once(make_agent):
    agent = until_the_email(make_agent, plan(say="It is on Google Meet. Please give me your email.", ask="What is your email?"))
    assert agent.reply("where is this call going to happen") == "It is on Google Meet. And which email address should the details go to?"
    agent.reply("rahul at gmail dot com")
    assert agent.is_leftover("at Gmail dot com") and not agent.is_leftover("rohan at gmail dot com")


def test_a_model_that_is_busy_for_a_moment_is_waited_for(monkeypatch):
    waited, answers = [], [httpx.Response(429, headers={"retry-after": "2"}, json={}),
                           httpx.Response(429, headers={"retry-after": "30"}, json={}),
                           httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(plan(say="Hello."))}}]})]
    models = Models(httpx.MockTransport(lambda request: answers.pop(0)))

    def sleep(seconds):
        waited.append(seconds)
        models.resting["first"] = 0
    monkeypatch.setattr("brain.agent.time.sleep", sleep)
    assert models.ask("", [])["say"] == "Hello." and 1 < waited[0] <= 2


def test_the_order_of_a_call(make_agent):
    """A real call: Mitul and Rohan came up after three answers, and the programs were never presented."""
    early = plan(say="Then you need systems. Mitul or Rohan can explain it.", action="offer")
    agent = make_agent({**early, "notes": {"business": "logistics"}}, {**early, "notes": {"problem": "all depends on founder"}},
                       plan(say="PS fits, because it all depends on you.", action="offer", interest="hot"))
    first = agent.reply("I have a logistics business")
    assert "biggest challenge" in first and "Mitul" not in first
    second = agent.reply("everything takes my time")
    assert "Productivity Shastra orientation" in second and "Business Scale-Up Shastra orientation" in second and "Mitul" not in second
    assert "Mitul or Rohan" in agent.reply("the first one sounds right")


def test_no_offer_without_interest(make_agent):
    agent = make_agent(plan(action="offer", say="It takes 6 weeks.", facts=["ps_overview"], interest="cold"), plan(action="goodbye", interest="cold"))
    agent.overviewed = True
    assert "Mitul" not in agent.reply("hmm I doubt it")
    assert "Goodbye" in agent.reply("bye") and agent.ended


def test_the_overview_comes_even_if_the_model_forgets_it(make_agent):
    agent = make_agent(plan(ask="Since when?", notes={"business": "bakery", "problem": "delays"}), plan(ask="How often?"), plan(ask="Who decides?"))
    agent.reply("my bakery has delays")
    agent.reply("for two years")
    assert "two orientations" in agent.reply("every day")


def test_a_caller_who_asks_for_a_person_does_not_wait(make_agent):
    assert "Mitul or Rohan" in make_agent(plan(action="continue")).reply("can I talk to someone from your team")


def test_facts_of_the_other_program_are_not_told(make_agent):
    agent = make_agent(plan(say="The orientation is a 3.5 hour session.", facts=["ps_orientation"]),
                       plan(say="First you attend a free live orientation, then a 45 minute talk.", facts=[]))
    agent.overviewed = True
    assert "3.5" not in agent.reply("The second one. What happens in the orientation?")
    assert "45 minute talk" in agent.reply("and the next step?")


@pytest.mark.parametrize("question, answer, spoken", [
    ("tell me about the PS orientation", "Yes, the PS orientation is free.", False), ("tell me about the PS orientation", "Yes, it is free of cost.", False),
    ("tell me about the PS orientation", "A seat in the PS orientation costs 249 rupees.", True), ("मुझे PS orientation के बारे में बताइए", "PS orientation की seat 249 रुपये की है।", True),
    ("tell me about the BSS orientation", "The BSS orientation costs 249 rupees.", False),
    ("tell me about the BSS orientation", "Yes, the BSS orientation is free to attend.", True), ("tell me about both orientations", "Both orientations are free.", False),
    ("tell me about both", "The BSS orientation is completely free to attend, while the PS orientation costs 249 rupees.", True),
    ("tell me about both", "The PS orientation is free to attend, while the BSS orientation costs money.", False),
    ("What if PS does not work for me?", "You can repeat the PS program free of cost.", True)])
def test_only_what_is_free_is_called_free(make_agent, question, answer, spoken):
    agent = make_agent(plan(say=answer, facts=["ps_orientation", "bss_orientation", "ps_refund"]))
    agent.overviewed = agent.offered = True
    assert (answer in agent.reply(question)) is spoken


@pytest.mark.parametrize("question, program, told", [
    ("What exactly is the cost for the orientation?", "", ("costs 249 rupees", "Scale-Up Shastra orientation is free")),
    ("is the orientation free", "ps_", ("costs 249 rupees",)), ("is the orientation free", "bss_", ("orientation is free",)),
    ("how much is the Productivity Shastra orientation", "bss_", ("costs 249 rupees",)), ("orientation की fees कितनी है?", "ps_", ("249 रुपये",)),
    ("क्या ये orientation free है?", "", ("249 रुपये", "orientation free है"))])
def test_the_price_of_the_orientation_is_not_left_to_a_model(make_agent, question, program, told):
    agent = make_agent(plan(say="A colleague will confirm it."))
    agent.overviewed, agent.program = True, program
    said = agent.reply(question)
    assert all(part in said for part in told) and "colleague" not in said and not agent.fake.seen and not agent.faults
    assert len(told) == 2 or not ("249" in said and "is free" in said)


@pytest.mark.parametrize("text", ["I am free after the orientation", "what is the program fee after the orientation?", "what does it cost?", "what is covered in the orientation?"])
def test_other_questions_are_not_the_price_of_the_orientation(text):
    assert not rules.asks_the_orientation_price(text)


def with_a_meeting(make_agent, *plans):
    agent = make_agent(*plans)
    agent.overviewed = agent.offered = True
    agent.when, agent.outcome, agent.email = datetime.now(IST).replace(hour=14, minute=30) + timedelta(days=1), "meeting", "xyz@gmail.com"
    return agent


def test_a_no_to_a_course_does_not_delete_the_agreed_talk(make_agent):
    no = plan(action="not_interested", interest="cold", language="hi")
    agent = with_a_meeting(make_agent, no, plan(say="Altus Corp does one to one business transformation work.", facts=["consulting"]))
    said = agent.reply("देखिए मुझे किसी भी तरह का course या ऐसा कुछ नहीं चाहिए")
    assert "फिर भी" in said and "2:30" in said and not agent.ended and agent.when
    agent.reply("मुझे चाहिए कि आपकी team मेरी direct मदद करे मेरी company में")
    assert not agent.ended and agent.result()["outcome"] == "meeting" and agent.result()["follow_up_at"]
    for answer, kept in (("yes please", True), ("no", False)):
        agent = with_a_meeting(make_agent, plan(action="not_interested"))
        assert "still talk to you" in agent.reply("I do not want any course from your side")
        agent.reply(answer)
        assert bool(agent.when) is kept and agent.ended is not kept and agent.outcome == ("meeting" if kept else "not_interested")
        assert len(agent.fake.seen) == 1


def test_please_do_not_call_again_still_ends_the_call_at_once(make_agent):
    agent = with_a_meeting(make_agent)
    agent.reply("please do not call me again")
    assert agent.ended and agent.outcome == "opt_out" and agent.when is None


def test_the_talk_is_never_offered_in_person(make_agent):
    agent = make_agent(plan(say="We can meet offline.", ask="When would you like to come?", action="meeting"))
    agent.overviewed = agent.offered = True
    said = agent.reply("I would prefer to attend it offline in person")
    assert "offline" not in said and "come" not in said and "What day and time" in said
    agent = make_agent(plan(say="You can attend the PS orientation in person in Goregaon East.", facts=["ps_orientation"]))
    agent.overviewed = agent.offered = True
    assert "in person" in agent.reply("can I attend the orientation offline?")


def test_the_areas_come_from_the_facts(make_agent):
    for question, word in (("और और कौन से domains में आप help करते हैं?", "बनाते हैं"), ("which areas do you help in?", "We build systems for strategy")):
        agent = with_a_meeting(make_agent)
        assert word in agent.reply(question) and not agent.fake.seen
    assert not rules.asks_our_areas("we work in the area of logistics")


def test_yes_i_am_here_does_not_confirm_an_address(make_agent):
    agent = until_the_email(make_agent)
    agent.reply("x y z at gmail dot com")
    agent.line("still_there")
    assert "X, Y, Z" in agent.reply("yes") and not agent.email
    agent.reply("yes")
    assert agent.email == "xyz@gmail.com"


def test_an_english_time_does_not_change_the_language(make_agent):
    agent = make_agent(plan(language="hi", action="meeting"))
    agent.overviewed = agent.offered = True
    agent.reply("around two two three PM")
    assert not agent.hindi


def test_what_is_said_over_the_goodbye_reaches_the_colleague(make_agent):
    agent = make_agent()
    agent.late_words("मुझे चाहिए कि आपकी team मेरी direct मदद करे")
    agent.late_words("okay thank you so much")
    assert len(agent.unanswered) == 1 and "direct मदद" in agent.result()["summary"]


def test_nothing_is_called_booked(make_agent):
    agent = make_agent(plan(action="meeting", say="I’ve booked a Google Meet with Mitul or Rohan for today."))
    agent.overviewed = agent.offered = True
    agent.when, agent.asking, agent.outcome = datetime.now(IST) + timedelta(days=1), "email", "meeting"
    assert "booked" not in agent.reply("I said post 4 PM please note that properly")


def test_the_repeated_end_of_an_address_does_no_harm(make_agent):
    agent = until_the_email(make_agent)
    agent.reply("rahul at gmail dot com")
    assert "R, A, H, U, L" in agent.reply("at Gmail dot com")
    agent.reply("yes")
    assert agent.result()["email"] == "rahul@gmail.com"


def test_two_exchanges_come_before_the_overview(make_agent):
    both = {"business": "bakeries", "problem": "missed orders"}
    agent = make_agent(plan(say="Orders wait for you.", action="overview", notes=both), plan(action="overview"))
    assert agent.reply("I run bakeries and orders get missed") == "Orders wait for you. What does that cost you, in time or in money?"
    assert "two orientations" in agent.reply("five hours a day")


@pytest.mark.parametrize("text, finished", [("that is correct no that is all bye", True), ("no", True), ("no, what is the fee", False),
                                            ("no I also want to tell you about my second factory in Pune", False)])
def test_the_end_is_recognised(text, finished):
    assert rules.is_finished(text) is finished


def test_a_no_gets_one_honest_try_before_and_one_after_the_overview(make_agent):
    no = plan(action="not_interested", interest="cold")
    agent = make_agent(no)
    pitch = agent.reply("I am not interested")
    assert "live orientation" in pitch and "free" not in pitch  # only the BSS orientation is free
    assert "two orientations" in agent.reply("okay tell me")
    assert "what holds you back" in agent.reply("I don't think I need it")
    assert "No problem at all" in agent.reply("not for me") and agent.outcome == "not_interested"


def test_a_second_no_and_a_stop_request_end_the_call(make_agent):
    agent = make_agent(plan(action="not_interested"))
    agent.reply("I am not interested")
    assert "No problem at all" in agent.reply("no") and agent.ended
    agent = make_agent(plan(action="not_interested"))
    agent.reply("I am not interested")
    assert "not call you again" in agent.reply("no, and don't call me again") and agent.outcome == "opt_out"


# ---- a call to a friend on 29 December: what went wrong ----

@pytest.mark.parametrize("line, spoken", [
    ("मैं confirm करके बताता हूँ", "मैं confirm करके बताती हूँ"), ("मैं विवरण भेज दूँगा।", "मैं विवरण भेज दूँगी।"),
    ("आपको BSS की ज़रूरत लगती है क्या आप रुचि रखते हैं?", "आपको BSS की ज़रूरत लगती है। क्या आप रुचि रखते हैं?"),
    ("क्या आप ठीक हैं?", "क्या आप ठीक हैं?")])
def test_she_speaks_as_a_woman_in_separate_sentences(line, spoken):
    assert rules.polish(line) == spoken


@pytest.mark.parametrize("text, only", [("तो", True), ("so um", True), ("या", True), ("तो pricing", False), ("yes", False)])
def test_a_hesitation_is_not_an_answer(text, only):
    assert rules.only_hesitation(text) is only


def test_one_hindi_word_does_not_change_the_language(make_agent):
    agent = make_agent(plan(language="hi", say="Fine."))
    agent.reply("तो so so the biggest")
    assert not agent.hindi and "Reply in English" in agent.fake.seen[0]["messages"][0]["content"]


def test_a_question_about_ps_is_not_answered_with_bss(make_agent):
    agent = make_agent(plan(say="PS is a 6 week program.", facts=["ps_overview"]), plan(say="BSS needs 6 hours a week.", facts=["bss_time"]))
    agent.overviewed = True
    agent.reply("नहीं मैं PH वाला जानना चाहता हूँ कि उसमें क्या है")
    answer = agent.reply("how many hours a day is it?")
    assert agent.program == "ps_" and "BSS" not in answer and "colleague" in answer


def test_both_fees_and_the_next_orientation_may_be_told(make_agent):
    assert rules.unsupported("The PS fee is 35 thousand rupees plus GST.", FACTS["ps_fees"], "") is None
    assert "ps_fees" in FACTS and "8 January at 4:30 PM" in FACTS.get("bss_next_orientation", "8 January at 4:30 PM")


def test_it_never_offers_to_send_mail_but_offers_the_talk(make_agent):
    agent = make_agent(plan(say="It is a free live session. I can email you the date.", ask="What is your email address?", facts=["bss_orientation"]))
    agent.overviewed = True
    answer = agent.reply("when is the orientation?")
    assert "email" not in answer and "Mitul or Rohan" in answer and answer.count("?") == 1


def test_two_questions_show_interest(make_agent):
    more = plan(say="It has live workshops.", ask="Would you like to know more about PS?", facts=["ps_overview"])
    agent = make_agent(more)
    agent.overviewed = True
    assert agent.reply("what is in PS?") == "It has live workshops. Does that sound useful for your business?"
    assert "15 minutes" in agent.reply("and who is it for?")


def test_a_time_for_the_orientation_is_not_asked(make_agent):
    agent = make_agent(plan(action="meeting", say="Which day and time suits you for the orientation?"))
    agent.overviewed = True
    assert "Mitul or Rohan" in agent.reply("yes okay") and agent.offered


def test_an_address_given_in_two_halves(make_agent):
    agent = until_the_email(make_agent)
    assert "after the at sign" in agent.reply("[unclear] XYZ")
    assert "X, Y, Z, at gmail dot com" in agent.reply("at at the rate Gmail dot com")
    assert "spell it" in agent.reply("no")
    assert "listening" in agent.reply("yes") and agent.misses == 1


@pytest.mark.parametrize("question, program, told, not_told", [
    ("दोनों program का pricing क्या है?", "", ["35 हज़ार", "2 लाख 97 हज़ार"], []), ("हाँ तो उस program का pricing आपने कितना बताया", "ps_", ["35 हज़ार"], ["97"]),
    ("what is the fee of BSS?", "", ["2 lakh 97 thousand"], ["35"])])
def test_the_price_needs_no_model(make_agent, question, program, told, not_told):
    agent = make_agent()
    agent.overviewed, agent.program = True, program
    answer = agent.reply(question)
    assert all(t in answer for t in told) and not any(t in answer for t in not_told)
    assert not agent.fake.seen and not agent.unanswered


def test_the_orientation_is_sold_first_and_the_program_is_not_mentioned():
    """Told by the user on 31 Dec 2026: the orientation is the first step, and the program is sold only after it."""
    for line in LINES["overview"]:
        assert "PSO" in line and "BSSO" in line and not re.search(r"program|week|month|हफ्ते|महीने|Implementer", line)


@pytest.mark.parametrize("program, first, again", [("ps_", "costs 249 rupees", "35 thousand"), ("bss_", "orientation is free", "2 lakh 97 thousand")])
def test_the_cost_is_that_of_the_orientation_and_then_that_of_the_program(make_agent, program, first, again):
    agent = make_agent()
    agent.overviewed, agent.program = True, program
    said = agent.reply("okay and what does it cost?")
    assert first in said and "has its own fee" in said and again not in said
    assert again in agent.reply("and what is that fee?") and not agent.fake.seen


@pytest.mark.parametrize("text, program", [("I would prefer the BSSO", "bss_"), ("the PSO sounds good", "ps_"), ("B S S O please", "bss_"), ("P S O", "ps_"), ("बीएसएसओ", "bss_"), ("पीएसओ", "ps_")])
def test_the_short_names_of_the_orientations_are_understood(text, program):
    assert rules.program_named(text) == program


def test_price_and_date_by_the_short_name():
    assert rules.asks_the_orientation_price("what does the BSSO cost?") and rules.asks_the_orientation_date("when is the next PSO?")
    assert not rules.asks_the_orientation_price("what does the PS program cost?")


def test_a_discount_is_not_answered_with_the_price():
    assert not rules.asks_the_price("can you give a discount on the fee?") and not rules.asks_the_price("is the orientation fee extra?")


def test_yes_to_the_offer_after_another_answer_needs_no_model(make_agent):
    agent = make_agent()
    agent.overviewed = agent.offered = True
    agent.transcript.append({"speaker": "agent", "text": "A colleague will confirm it."})
    assert "What day and time" in agent.reply("yes okay") and not agent.fake.seen


def test_letters_do_not_change_the_language_and_a_late_address_is_taken(make_agent):
    agent = until_the_email(make_agent)
    agent.hindi = True
    assert "at the rate के बाद" in agent.reply("x [unclear] y z")
    assert agent.reply("नहीं").startswith("कोई बात नहीं")
    assert "बोलिए" in agent.reply("जी हाँ")
    assert "X, Y, Z, 5, at gmail" in agent.reply("XY Z 5 at Gmail dot com") and agent.asking == "confirm"
    agent.reply("हाँ सही है")
    assert agent.result()["email_confirmed"] and agent.hindi


def test_a_missing_full_stop_before_an_english_question():
    assert rules.polish("trophies for events\nWhat is the biggest one?") == "trophies for events. What is the biggest one?"


def test_the_orientation_date_comes_from_the_facts(make_agent, monkeypatch):
    from brain import agent as module
    monkeypatch.setattr(module, "NEXT", {"bss_": datetime(2027, 1, 8, 16, 30, tzinfo=IST)})
    agent = make_agent()
    agent.overviewed, agent.program, agent.hindi = True, "ps_", True
    answer = agent.reply("कब है orientation?")
    assert "PSO की अगली तारीख अभी मेरे पास नहीं" in answer and "15 मिनट" in answer and "BSS" not in answer
    answer = agent.reply("and when is the BSS orientation?")
    assert "8 January" in answer and "4:30" in answer and "15 minutes" not in answer and not agent.fake.seen


def test_letters_said_together_are_part_of_an_address(make_agent):
    agent = until_the_email(make_agent)
    assert "after the at sign" in agent.reply("x [unclear] XYZ 5")


def test_a_model_without_quota_is_not_asked_again():
    seen = []

    def answer(request):
        body = json.loads(request.content)
        seen.append((body["model"], request.url.host))
        if body["model"] == "first":
            return httpx.Response(429, headers={"retry-after": "60"}, json={})
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(plan(say="Hello."))}}]})
    models = Models(httpx.MockTransport(answer))
    assert models.names == ["first", "second"] and models.ask("", [])["say"] == "Hello." and models.last == "second"
    models.ask("", [])
    assert seen == [("first", "api.groq.com"), ("second", "api.groq.com"), ("second", "api.groq.com")]


def test_nobody_is_promised_an_email_before_the_offer(make_agent):
    agent = make_agent(plan(say="A colleague will email you the link shortly."))
    agent.overviewed = True
    answer = agent.reply("yes sure")
    assert "email you" not in answer and "Mitul or Rohan" in answer


def test_repeating_the_callers_money_is_dropped_without_a_strange_answer(make_agent):
    agent = make_agent(plan(say="2 करोड़ की asset है। Documents न हों तो काम रुकता है।", ask="ये कितनी बार होता है?", language="hi"))
    answer = agent.reply("मेरे पास documents नहीं बने हैं और 20000000 की asset है")
    assert answer == "Documents न हों तो काम रुकता है। ये कितनी बार होता है?" and not agent.unanswered


def test_only_the_facts_of_the_moment_are_sent(make_agent):
    agent = make_agent()
    agent.reply("I run a chain of bakeries")
    first = agent.fake.seen[0]["messages"][0]["content"]
    assert "bss_refund" not in first and len(first) < 5200
    agent.overviewed, agent.program = True, "ps_"
    agent.transcript.append({"speaker": "agent", "text": agent._line("overview")})
    agent.reply("is there a refund?")
    request = str(agent.fake.seen[-1]["messages"])
    assert "ps_refund" in request and "bss_refund" not in request and "presented both orientations" in request
    agent.reply("what is the difference to the other one?")
    assert "bss_difference" in str(agent.fake.seen[-1]["messages"])


def test_hindi_in_english_letters_is_written_again(make_agent):
    agent = make_agent(plan(language="hi", say="Aapka sabse bada challenge kya hai"), plan(language="hi", say="आपका challenge क्या है"))
    assert "challenge क्या है" in agent.reply("मेरा एक logistics का business है")
    assert "Devanagari" in agent.fake.seen[1]["messages"][0]["content"]


def test_repeating_the_time_does_not_end_the_call(make_agent):
    agent = until_the_email(make_agent, plan(action="goodbye", say="Thank you."))
    answer = agent.reply("day after tomorrow 4 o'clock")
    assert not agent.ended and "email" in answer
    agent = until_the_email(make_agent, plan(action="goodbye", say="Thank you."))
    agent.reply("bye")
    assert agent.ended or agent.asking is None


def test_okay_to_when_asks_for_the_day_at_once(make_agent):
    agent = make_agent()
    agent.overviewed = agent.offered = agent.hindi = True
    agent.transcript.append({"speaker": "agent", "text": agent._line("when")})
    agent.asking = None
    assert agent.think("चलेगा")["action"] == "which_day"
    assert agent.reply("ठीक है") == "कल या परसों, और कितने बजे?" and not agent.fake.seen
    agent.asking = "email"
    assert not agent.wants_more("परसों 4 बजे") and agent.wants_more("x y z")


def test_today_is_an_answer_to_which_day(make_agent, monkeypatch):
    now = datetime(2026, 12, 30, 14, 20, tzinfo=IST)  # a Wednesday
    monkeypatch.setattr("brain.agent.datetime", type("Now", (datetime,), {"now": classmethod(lambda cls, zone=None: now)}))
    for words in ("I would prefer it now today", "the day would be Wednesday"):
        agent = make_agent(plan(action="meeting", say="5 o'clock works.", ask="Which day would you like?"),
                           plan(action="meeting", say="5 pm today works.", when="2026-12-30T17:00"))
        agent.overviewed = agent.offered = True
        agent.reply("at 5 o'clock")
        said = agent.reply(words)
        assert agent.when == datetime(2026, 12, 30, 17, tzinfo=IST) and "Wednesday 30 December at 5 PM" in said


def test_an_agreed_time_can_be_moved_to_today(make_agent, monkeypatch):
    now = datetime(2026, 12, 30, 14, 20, tzinfo=IST)
    monkeypatch.setattr("brain.agent.datetime", type("Now", (datetime,), {"now": classmethod(lambda cls, zone=None: now)}))
    agent = make_agent(plan(action="meeting", when="2026-12-31T17:00"), plan(say="A call today instead.", action="meeting", when="2026-12-30T17:00"))
    agent.overviewed = agent.offered = True
    agent.reply("tomorrow at 5 o'clock")  # "Is that for tomorrow?" may also be the question before
    assert agent.when.day == 31 and "Wednesday 30 December at 5 PM" in agent.reply("I would prefer it now today")
    assert agent.when.day == 30


def test_a_time_that_was_not_accepted_does_not_sound_noted(make_agent):
    day = datetime.now(IST) + timedelta(days=30)
    agent = make_agent(plan(action="meeting", say="5 pm on that day is noted.", when=f"{day:%Y-%m-%d}T17:00"))
    agent.overviewed = agent.offered = True
    said = agent.reply("tomorrow at 5 pm")
    assert agent.when is None and "noted" not in said and said.count("?") == 1


def test_a_last_question_is_answered_before_the_goodbye(make_agent):
    agent = make_agent(plan(action="goodbye", say="Goodbye."), plan(say="It covers how the founder can delegate."))
    agent.overviewed = agent.offered = True
    agent.when, agent.outcome = datetime.now(IST) + timedelta(days=1), "meeting"
    assert "delegate" in agent.reply("What exactly would be covered in the orientation?") and not agent.ended
    agent = make_agent(plan(action="goodbye"))
    agent.reply("That is what I wanted to know, thank you, bye")
    assert agent.ended and len(agent.fake.seen) == 1


def test_a_day_without_an_hour_is_asked_about(make_agent):
    """A real call: "Wednesday" was booked as Wednesday at 10 AM."""
    day = datetime.now(IST) + timedelta(days=2)
    name = f"{day:%A}"
    agent = make_agent(plan(action="meeting", when=f"{day:%Y-%m-%d}T10:00"), plan(action="meeting", when=f"{day:%Y-%m-%d}T16:00"))
    agent.overviewed = agent.offered = True
    agent.transcript.append({"speaker": "agent", "text": agent._line("offer")})
    answer = agent.reply(name)
    assert answer.startswith(f"What time on {name} would suit you") and agent.when is None
    assert "at 4 PM" in agent.reply("4 o'clock") and agent.when.hour == 16


@pytest.mark.parametrize("text, hour, said", [
    ("Wednesday", 10, False), ("बुधवार को", 10, False), ("tomorrow, I have 15 minutes", 15, False), ("कल शाम", 18, False),
    ("परसों 4 बजे", 16, True), ("कल साढ़े चार बजे", 16, True), ("Wednesday at eleven", 11, True), ("11:30 tomorrow", 11, True),
    ("in two hours", 13, True), ("quarter to five tomorrow", 16, True), ("tomorrow noon", 12, True)])
def test_the_hour_must_have_been_said(text, hour, said):
    assert rules.names_the_hour(text, hour) is said


# ---- the end, once everything is agreed ----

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


def test_the_word_for_most_does_not_end_the_call():
    assert rules.is_finished("बस") and rules.is_finished("जी बस, धन्यवाद") and not rules.is_finished("सबसे बड़े")


@pytest.mark.parametrize("text", ["I would prefer if you will share me the details on WhatsApp [unclear] हाँ", "व्हाट्सएप पर भेज दीजिए", "I don't have an email",
                                  "I I I don't want any calls or messages through my mail [unclear] नहीं"])
def test_who_wants_no_email_keeps_the_meeting(make_agent, text):
    agent = agreed(make_agent)
    agent.email, agent.asking, agent.hindi = "", "email", False
    assert agent.reply(text).startswith("No problem. Mitul or Rohan will call you on this number")
    assert agent.outcome == "meeting" and agent.when and not agent.asking and not agent.ended and not agent.fake.seen
    assert "do not want the details by email" in agent.unanswered[0] and ("WhatsApp" in agent.unanswered[0]) == ("hats" in text or "व्हा" in text)


@pytest.mark.parametrize("text", ["don't call me or mail me", "I don't want any calls", "no more calls and no more mails", "do not call me, mail me instead"])
def test_no_calls_still_means_no_calls(text):
    assert rules.stop_request(text) == "opt_out"


def test_a_corrected_address_is_not_a_refusal():
    assert not rules.not_by_email("no, my mail is d e v") and not rules.not_by_email("dev at the rate gmail dot com")


def test_a_wrong_number_that_only_the_model_heard_is_asked_again(make_agent):
    agent = make_agent(plan(action="wrong_number"), plan(action="wrong_number"))
    assert agent.reply("तो वो correction का दोबारा देगा") in LINES["repeat"] and not agent.ended  # a colleague in the room
    agent.reply("there is nobody of that name here")
    assert agent.ended and agent.outcome == "wrong_number"


def test_the_time_is_not_asked_again_when_they_will_say_it_later(make_agent):
    """A real call: they said three times that they would tell the time tomorrow, and were asked for it each time."""
    agent = make_agent(plan(action="meeting", say="Mitul has worked with many founders.", ask="What time suits you tomorrow?"))
    agent.overviewed = agent.offered = True
    said = agent.reply("I'll have to tell you the timing tomorrow only because I have not checked my calendar")
    assert said == LINES["later"][0] and agent.outcome == "callback" and not agent.fake.seen and "say later" in agent.unanswered[0]
    assert "What time" not in agent.reply("who is Mitul?") and agent.outcome == "callback" and not agent.ended
    agent.reply("no, that's all")
    assert agent.ended and agent.outcome == "callback" and not agent.when


def test_a_question_next_to_it_is_answered_first(make_agent):
    agent = make_agent(plan(say="Yes, I can speak with them in Hindi.", ask="When would be a good time tomorrow?"))
    agent.overviewed = agent.offered = True
    said = agent.reply("I'll have to tell you the timing tomorrow only. In the meantime, can you also speak with one of my members who speaks in Hindi?")
    assert said == "Yes, I can speak with them in Hindi. " + LINES["later"][0].replace("No problem. ", "") and agent.later


def test_a_wish_for_another_language_is_not_the_end(make_agent):
    agent = make_agent(plan(action="goodbye"), plan(action="callback", say="", ask="कल कब बात करें?"))
    agent.overviewed = agent.offered = agent.later = True
    assert agent.reply("just speak in Hindi you will speak in Hindi now hello")== f"{LINES['about'][1]} {LINES['more'][1]}" and not agent.ended
    assert agent.reply("मुझे english समझ में नहीं आती मेरे से हिंदी में बात करिए") == LINES["more"][1] and not agent.ended


@pytest.mark.parametrize("text, expected", [("हाँ किस बारे में बात कर रहे हैं मेरे hello", True), ("who is this?", True), ("what is this call about?", True), ("आप कौन बोल रहे हैं", True),
                                            ("who is Mitul?", False), ("what are the fees?", False), ("PS के बारे में बताइए", False), ("what is BSS about?", False)])
def test_who_calls_and_why(make_agent, text, expected):
    agent = make_agent()
    agent.overviewed = agent.offered = True
    assert (LINES["about"][rules.script_language(text) == "hi"] in agent.reply(text)) == expected == rules.asks_who_calls(text)


def test_without_a_model_the_time_is_not_asked_either(make_agent):
    agent = make_agent(500)
    agent.overviewed = agent.offered = agent.hindi = True
    assert agent.reply("मैं calendar देखकर बाद में बताता हूँ") == LINES["later"][1]
    assert agent.reply("Mitul कौन हैं?") == LINES["repeat"][1] and agent.outcome == "callback"


@pytest.mark.parametrize("text", ["tomorrow at 11, I will confirm it later", "can you tell me the fees?", "कल 11 बजे बताइए", "yes, tomorrow", "please tell me about the time it takes",
                                  "let me check my calendar, one second"])
def test_other_answers_are_no_wish_to_decide_later(text):
    assert not rules.decides_later(text)


@pytest.mark.parametrize("text, language", [
    ("just speak in Hindi you will speak in Hindi now hello", "hi"), ("मुझे english समझ में नहीं आती मेरे से हिंदी में बात करिए", "hi"),
    ("can you please talk in English?", "en"), ("I don't understand Hindi", "en"), ("I can't speak English", "hi"), ("please don't speak in Hindi", "en"),
    ("my staff speaks Hindi", None), ("I teach English in five schools", None), ("हाँ बताइए", None)])
def test_the_language_they_ask_for(text, language):
    assert rules.asks_for_language(text) == language


def test_the_lines_without_a_model_follow_the_language(make_agent):
    agent = make_agent(500)
    assert agent.reply("just speak in Hindi") == LINES["repeat"][1]


def test_details_are_sent_by_the_team(make_agent):
    agent = make_agent()
    agent.overviewed = True
    said = agent.reply("can you like share me a full detail on my email")
    assert said.startswith(LINES["details"][0]) and said.endswith("?") and not agent.fake.seen
    assert "(wants the details sent)" in agent.unanswered
    agent.offered = True
    assert agent.reply("details मुझे email पर भेज दीजिए") == f"{LINES['details'][1]} {LINES['when'][1]}"


@pytest.mark.parametrize("line", ["So, are you free tomorrow or the day after for that 15 minutes?", "Would 10:00 AM work for you?"])
def test_a_question_about_the_time_is_no_claim(line):
    assert rules.unsupported(line, FACTS["team"], "tomorrow at 10") is None


def test_free_is_still_checked_as_a_price():
    assert rules.unsupported("The program is free for you.", FACTS["ps_fees"], "")
    assert rules.unsupported("You get a free session.", FACTS["ps_fees"], "")


def test_the_charges_for_these_sessions(make_agent):
    """A real call: the orientations had just been presented, and the fees of the programs were given twice."""
    from brain.agent import KNOWLEDGE
    agent = make_agent()
    agent.overviewed = True
    program, orientation = (" ".join(line[0] for line in KNOWLEDGE[table].values()) for table in ("spoken_fees", "spoken_orientation_fees"))
    assert orientation in agent.reply("I am not sure, but what are the charges for these sessions?")
    assert program in agent.reply("and what are the fees of the programs?")
    assert orientation in agent.reply("I am asking you what are the 4 Charges for these")
    assert not agent.fake.seen


def test_the_price_of_one_program_asked_again_stays_that_price(make_agent):
    agent = make_agent()
    agent.overviewed = True
    agent.reply("what are the fees?")
    assert "2 lakh 97 thousand" in agent.reply("sorry, what is the fee of BSS?")


def test_no_time_is_called_booked_before_there_is_one(make_agent):
    agent = make_agent(plan(action="meeting", language="hi", say="मैं आपके लिए 15 मिनट का समय बुक कर लेती हूँ।", ask="आप किस दिन और किस समय उपलब्ध हैं?"))
    agent.overviewed = agent.offered = True
    assert agent.reply("[unclear] चलिए बात करते हैं") == "आप किस दिन और किस समय उपलब्ध हैं?" and agent.outcome == "meeting"


@pytest.mark.parametrize("text, language", [("आप मुझे एक चीज बताइए आपको मेरा number कहाँ से मिला?", 1), ("how did you get my number?", 0), ("where have you got my contact details from", 0), ("मेरा नंबर किसने दिया?", 1),
                                            ("माझा contact कुठून मिलाला तुम्हाला?", 1), ("तुम्हाला माझा number कोणी दिला?", 1)])
def test_where_the_number_is_from_is_never_made_up(make_agent, text, language):
    """A real call: "from our business network", which nobody had told the agent."""
    agent = make_agent()
    agent.overviewed = agent.offered = True
    assert LINES["number_from"][language] in agent.reply(text)
    assert not agent.fake.seen and "where we got their number" in agent.unanswered


@pytest.mark.parametrize("text", ["what is your number?", "how many people do you have?", "how do I get the details?", "मेरा number लिख लीजिए", "my number of staff is ten",
                                  "माझा number लिहून घ्या", "तुम्ही कुठून बोलताय?"])
def test_other_numbers_are_another_matter(text):
    assert not rules.asks_where_the_number_is_from(text)


@pytest.mark.parametrize("text", ["आप मुझे call कर लो", "just call me", "मुझे फोन कर दीजिए"])
def test_who_wants_a_call_is_not_asked_for_the_address_again(make_agent, text):
    agent = agreed(make_agent)
    agent.email, agent.asking = "", "email"
    assert "email address" not in agent.reply(text) and not agent.asking and agent.when and agent.outcome == "meeting" and not agent.fake.seen


def test_a_call_and_an_address_together_keep_the_address():
    assert not rules.rather_a_call("mail me the details and call me") and not rules.rather_a_call("will you call me on Saturday?")


def test_a_yes_heard_as_a_name():
    assert rules.says_yes("[unclear] यश") and rules.only_yes("[unclear] यश") and not rules.says_yes("मेरा नाम यश शर्मा")


def test_a_question_they_said_yes_to_is_not_asked_again(make_agent):
    question = "Would you like to know how the implementation works with your current staff?"
    agent = make_agent(plan(say="PS gives you systems.", ask=question), plan(say="Yes, we can go through that.", ask=question))
    agent.overviewed = True
    assert question in agent.reply("team management")
    assert question not in agent.reply("[unclear] यश") and "They said yes to it" in agent.fake.seen[2]["messages"][0]["content"]


def test_a_second_challenge_does_not_replace_the_first(make_agent):
    agent = make_agent(plan(notes={"problem": "Not enough leads, short of sales team"}), plan(notes={"problem": "Team management is the bigger issue"}),
                       plan(notes={"problem": "Not enough leads, small sales team, team management"}))
    agent.reply("I am not able to generate more leads, I am short of my sales team")
    agent.reply("team management")
    assert agent.notes["problem"] == "Not enough leads, short of sales team; Team management is the bigger issue"
    agent.reply("yes, both")
    assert agent.notes["problem"] == "Not enough leads, small sales team, team management"


# ---- how the VP Sales approaches a client, told on 2026-12-30 ----

@pytest.mark.parametrize("text", ["I don't want to share that", "why should I tell you about my business?", "I am not comfortable to share this", "मैं ये नहीं बताना चाहता", "मैं आपको क्यों बताऊँ?"])
def test_who_will_not_talk_about_the_business_hears_the_two_programs(make_agent, text):
    agent = make_agent()
    agent.transcript.append({"speaker": "agent", "text": "What does your business do?"})
    hindi = rules.script_language(text) == "hi"
    assert agent.reply(text) == f"{'कोई बात नहीं।' if hindi else 'No problem.'} {LINES['overview'][hindi]}" and agent.overviewed and not agent.fake.seen


@pytest.mark.parametrize("text", ["my staff does not share information", "I am not able to share work with my team", "I don't know", "I did not tell you the name", "मेरी team मुझे कुछ नहीं बताती"])
def test_a_challenge_is_no_refusal_to_talk(text):
    assert not rules.will_not_tell(text)


def test_a_company_for_bss_is_asked_once_about_its_software(make_agent):
    agent = make_agent(plan(say="An Implementer works with your team.", interest="warm"), plan(say="That can be connected.", interest="warm", notes={"software": "Tally"}))
    agent.overviewed = True
    assert agent.reply("the scale up one sounds closer").endswith(LINES["software"][0])
    assert agent.reply("we use Tally for the accounts").endswith(LINES["offer"][0])
    assert agent.offered and "Software: Tally." in agent.summary()


def test_no_software_is_no_refusal(make_agent):
    agent = make_agent(plan(action="not_interested", interest="warm", say="Then it can be built for you."), plan(action="not_interested"))
    agent.overviewed, agent.program = True, "bss_"
    agent.transcript.append({"speaker": "agent", "text": LINES["software"][0]})
    assert agent.reply("no, nothing").endswith(LINES["offer"][0]) and not agent.ended
    agent = make_agent(plan(action="not_interested"))
    agent.overviewed, agent.program = True, "bss_"
    agent.transcript.append({"speaker": "agent", "text": LINES["software"][0]})
    assert agent.reply("no, I am not interested") == LINES["objection"][0]


def test_a_founder_who_chose_ps_is_not_asked_about_software(make_agent):
    agent = make_agent(plan(say="You build your own systems.", interest="warm"))
    agent.overviewed = True
    assert agent.reply("Productivity Shastra sounds closer").endswith(LINES["useful"][0])
    assert "software or automation they already use" not in agent.fake.seen[0]["messages"][0]["content"]


REFERRED = {"id": "r-1", "name": "Rahul Sharma", "introducer": "Asha Mehta", "company": "Sharma Steel", "business": "steel trading"}


@pytest.mark.parametrize("text, wanted", [("English में बात कीजिए", "en"), ("हिंदी में बोलिए", "hi"), ("क्या आप हिंदी में बात कर सकते हैं?", "hi"), ("हिंदी में काम होता है", None)])
def test_a_wish_for_a_language_in_hindi_letters(text, wanted):
    assert rules.asks_for_language(text) == wanted


COLD = {"id": "c-1", "name": "Rahul Sharma", "company": "Sharma Steel", "business": "steel trading"}
INTRO = LINES["intro"]
ASKED = "Am I speaking with Rahul Sharma?"


def test_a_lead_without_a_usable_name_hears_the_old_opening(make_agent):
    for lead in (None, {"id": "x"}, *({"id": "x", "name": name} for name in ("", None, "-", "NA", "Unknown", "9876543210", "x"))):
        agent = make_agent(lead=lead)
        assert agent.opening == LINES["opening"][0] and not agent.person


@pytest.mark.parametrize("raw, said", [("RAHUL K. SHARMA (expo)", "Rahul K Sharma"), ("CA ANIL SHAH", "CA Anil Shah"), ("Dr. Asha O'Neil", "Dr Asha O'Neil"),
                                       ("  dev ", "dev"), ("राहुल शर्मा", "राहुल शर्मा"), ("Meena-Kumari", "Meena-Kumari"), ("asha@x.com 12", ""), ("{name}", "name")])
def test_a_name_is_cleaned_before_it_is_spoken(raw, said):
    assert rules.spoken_name(raw) == said


def test_a_cold_lead_is_asked_for_by_name_and_then_hears_the_usual_opening(make_agent):
    agent = make_agent(plan(say="", ask="What does your business do?"), lead=COLD)
    assert agent.opening.endswith(ASKED) and "AI assistant" in agent.opening and "transcribed" in agent.opening
    assert agent.reply("yes, speaking") == INTRO[0] and not agent.fake.seen
    whole = f"{agent.opening.removesuffix(ASKED)}{INTRO[0]}"
    assert whole == LINES["opening"][0]  # only the question for the name was put in between
    assert agent.reply("yes please go on") == "What does your business do?" and agent._answers() == 1
    sent = json.dumps(agent.fake.seen[0], ensure_ascii=False)
    assert "Rahul" not in sent and "Am I speaking with [name]?" in sent and "referred" not in sent and "do not ask what it does" not in sent


@pytest.mark.parametrize("text, hindi", [("yes", 0), ("[unclear] yeah sure", 0), ("hello hello yes", 0), ("speaking", 0), ("yes speaking, who is this?", 0),
                                         ("हाँ बोलिए", 0), ("हाँ बोलिए हाँ बोलिए", 1), ("[unclear] जी बोल रहा हूँ", 1)])
def test_the_right_person_goes_on_to_the_usual_opening(make_agent, text, hindi):
    agent = make_agent(lead=COLD)
    assert agent.reply(text) == INTRO[hindi] and agent.person == "right" and not agent.fake.seen


@pytest.mark.parametrize("text, hindi", [("Yes, who is this?", 0), ("कौन बोलता है?", 1), ("hello?", 0), ("[unclear]", 0), ("yeah I forgot your name what was your name?", 0),
                                         ("क्या आप हिंदी में बात कर सकते हैं?", 1)])
@pytest.mark.parametrize("lead", [COLD, REFERRED])
def test_who_did_not_answer_the_question_is_asked_once_more(make_agent, text, hindi, lead):
    agent = make_agent(lead=lead)
    assert agent.reply(text) == LINES["who_again"][hindi].format(name="Rahul Sharma") and agent.person == "again"
    told = LINES["reference"][hindi].format(who="Asha Mehta") if lead is REFERRED else INTRO[hindi]
    assert agent.reply(text if text != "[unclear]" else "yes") in (told, INTRO[hindi]) and not agent.fake.seen  # not a third time


def test_after_a_silence_a_yes_is_not_taken_for_the_name(make_agent):
    agent = make_agent(lead=COLD)
    agent.line("still_there")
    assert agent.reply("yes") == LINES["who_again"][0].format(name="Rahul Sharma") and agent.reply("yes") == INTRO[0]


def test_a_cold_lead_who_asks_something_first_gets_an_answer(make_agent):
    agent = make_agent(lead=COLD)
    assert agent.reply("where did you get my number?").startswith(LINES["number_from"][0]) and agent.person == "right"
    assert make_agent(lead=COLD).reply("what is this about?") == INTRO[0]


@pytest.mark.parametrize("text", ["not interested", "no, I am not interested", "मुझे नहीं चाहिए", "interested नहीं हूँ"])
def test_a_refusal_is_not_taken_for_the_wrong_person(make_agent, text):
    agent = make_agent(plan(action="not_interested", interest="cold"), lead=COLD)
    assert agent.reply(text) in LINES["pitch"] and agent.person == "right"


@pytest.mark.parametrize("text", ["no, I am in a meeting", "I am not free now", "yes but I can't talk now", "no, call me later"])
def test_a_busy_lead_is_not_taken_for_the_wrong_person(make_agent, text):
    agent = make_agent(plan(action="callback"), lead=COLD)
    assert agent.reply(text) == LINES["when"][0] and agent.person == "right" and agent.outcome == "callback"


@pytest.mark.parametrize("text", ["no", "no, this is Vikram", "नहीं, वो बाहर हैं", "मैं उनका भाई बोल रहा हूँ", "he is in a meeting"])
def test_somebody_else_is_asked_when_the_lead_can_be_reached(make_agent, text):
    tomorrow = datetime.now(IST).replace(hour=16, minute=0) + timedelta(days=1)
    agent = make_agent(plan(action="callback", when=f"{tomorrow:%Y-%m-%dT%H:%M}"), lead=COLD)
    assert agent.reply(text) in [line.format(name="Rahul Sharma") for line in LINES["not_them"]]
    agent.reply("tomorrow at 4 pm")
    assert agent.outcome == "callback" and agent.when.hour == 16
    assert agent.summary().startswith("Somebody else answered the phone, not this lead.") and "Rahul" not in agent.summary()


def test_a_time_that_somebody_else_names_at_once_is_kept(make_agent):
    tomorrow = datetime.now(IST).replace(hour=17, minute=0) + timedelta(days=1)
    agent = make_agent(plan(action="callback", when=f"{tomorrow:%Y-%m-%dT%H:%M}"), lead=COLD)
    agent.reply("no, he is out, call him tomorrow at 5 pm")
    assert agent.person == "away" and agent.outcome == "callback" and agent.when.hour == 17
    assert "somebody else has the phone" in agent.fake.seen[0]["messages"][0]["content"]


def test_somebody_else_who_wants_to_talk_hears_the_cold_opening_but_never_the_reference(make_agent):
    agent = make_agent(lead=COLD)
    agent.reply("no, he is not here")
    assert agent.reply("you can tell me, I am his partner") == INTRO[0] and agent.person == "other"
    assert make_agent(lead=COLD).reply("No, I am the owner, tell me") == INTRO[0]
    agent = make_agent(plan(say="We help business owners."), lead=REFERRED)
    assert "Asha" not in agent.reply("no, he is not here") + agent.reply("you can tell me, I am his partner")


@pytest.mark.parametrize("text", ["there is no such person here", "nobody by that name here", "I don't know him", "इस नाम का यहाँ कोई नहीं है", "wrong number"])
def test_a_number_where_nobody_knows_the_lead_is_not_called_again(make_agent, text):
    for before in ([], ["no"]):
        agent = make_agent(lead=COLD)
        for words in before:
            agent.reply(words)
        assert agent.reply(text) in LINES["wrong_number"] and agent.ended and agent.outcome == "wrong_number"


def test_names_never_reach_the_ai_provider(make_agent):
    from brain.agent import readable
    agent = make_agent(plan(say="Thank you, [name].", ask="What does your business do?"), lead={**REFERRED, "name": "Dev", "business": None})
    agent.interrupted()
    assert readable(agent.transcript[0]).endswith("Am I speaking with [name]? [caller interrupted]")
    agent.reply("yes")
    assert agent.reply("yes, go ahead") == "What does your business do?"
    agent.fake.answers = [plan(say="That is common, [name].", ask="What does it cost you?")]
    assert agent.reply("we make steel parts") == "That is common, Dev. What does it cost you?"  # the model only knows the placeholder
    seen = " ".join(readable(turn) for turn in agent.result()["transcript"])  # crm/resolution.py sends this
    assert not re.search(r"\bDev\b|Asha", seen) and "[name]" in seen and "[a contact] gave us your reference" in seen
    assert any("Asha Mehta" in turn["text"] for turn in agent.transcript)  # our own record keeps them


def test_a_reference_is_told_to_the_right_person_and_the_known_business_is_not_asked(make_agent):
    agent = make_agent(plan(say="Then the numbers live in 2 places.", ask="How does an order run through your day?", notes={"software": "Tally and Excel"}), lead=REFERRED)
    assert agent.opening.endswith("Am I speaking with Rahul Sharma?") and "AI assistant" in agent.opening and "transcribed" in agent.opening and "Asha" not in agent.opening
    assert agent.reply("yes, speaking") == LINES["reference"][0].format(who="Asha Mehta")
    assert agent.reply("yes, go ahead") == "As I understand, Sharma Steel is in steel trading. Which software or tools do you use for the daily work?"
    assert not agent.fake.seen
    agent.reply("Tally and Excel")
    sent = json.dumps(agent.fake.seen[0], ensure_ascii=False)
    assert "do not ask what it does" in sent and "steel trading" in sent and "Asha" not in sent and "Rahul" not in sent
    assert agent.reply("where did you get my number?").startswith("Asha Mehta gave us your reference.") and not agent.unanswered


def test_a_reference_in_hindi_and_without_a_known_business(make_agent):
    agent = make_agent(plan(language="hi", say="", ask="आपका business क्या करता है?"), lead={**REFERRED, "business": None})
    assert agent.reply("हाँ जी बोल रहा हूँ") == LINES["reference"][1].format(who="Asha Mehta")
    assert agent.reply("हाँ बोलिए") == "आपका business क्या करता है?"
    assert "do not ask what it does" not in agent.fake.seen[0]["messages"][0]["content"]


@pytest.mark.parametrize("name", ["Manan Vasa", "CA Manan sir", "manan"])
def test_the_direct_reference_of_the_founder(make_agent, name):
    assert make_agent(lead={**REFERRED, "introducer": name}).reply("yes").startswith("CA Manan Vasa, who leads Altus Corp, gave us your reference.")
    assert make_agent(lead={**REFERRED, "introducer": name}).reply("हाँ जी मैं बोल रहा हूँ").startswith("Altus Corp को lead करने वाले CA Manan Vasa ने हमें आपका reference दिया है।")


@pytest.mark.parametrize("text", ["no, he is out of the office", "नहीं, वो बाहर हैं", "this is his brother", "she is not here"])
def test_somebody_else_does_not_hear_about_the_reference(make_agent, text):
    tomorrow = datetime.now(IST).replace(hour=16, minute=0) + timedelta(days=1)
    agent = make_agent(plan(action="continue", say="We help business owners.", ask="Which program sounds closer?"),
                       plan(action="callback", when=f"{tomorrow:%Y-%m-%dT%H:%M}"), lead=REFERRED)
    said = agent.reply(text) + agent.reply("what is it about?") + agent.reply("tomorrow at 4 pm")
    assert "Asha" not in said and "program" not in said and "business" not in agent.notes
    assert agent.outcome == "callback" and agent.when.hour == 16


def test_the_right_person_comes_to_the_phone_after_all(make_agent):
    agent = make_agent(lead=REFERRED)
    agent.reply("no, one second, I will give him the phone")
    assert agent.reply("hello") == LINES["reference"][0].format(who="Asha Mehta")


def test_a_referred_person_who_is_busy_is_asked_for_a_better_time(make_agent):
    agent = make_agent(plan(action="callback"), lead=REFERRED)
    assert agent.reply("yes, but I am in a meeting") == LINES["when"][0] and agent.outcome == "callback"


def test_no_more_calls_comes_before_everything(make_agent):
    agent = make_agent(lead=REFERRED)
    agent.reply("don't call me again")
    assert agent.ended and agent.outcome == "opt_out"
    agent = make_agent(lead=REFERRED)
    agent.reply("wrong number")
    assert agent.ended and agent.outcome == "wrong_number"


def test_a_referred_person_hears_how_we_support_them_before_the_offer(make_agent):
    from brain.agent import KNOWLEDGE
    for lead, told in ((REFERRED, True), (None, False)):
        agent = make_agent(plan(action="offer", interest="hot", say=""), lead=lead)
        agent.overviewed, agent.program, agent.person = True, "bss_", "right" if lead else ""
        said = agent.reply("yes, I like it")
        assert (KNOWLEDGE["spoken_support"]["bss_"][0] in said) == told and said.endswith(LINES["offer"][0])


def test_our_software_is_named_and_its_price_is_left_to_a_colleague(make_agent):
    agent = make_agent()
    agent.overviewed = agent.offered = True
    assert "ERP, WMS, CRM and HRMS" in agent.reply("what software do you provide?")
    said = agent.reply("what does the software cost?")
    assert said.startswith(LINES["colleague"][0]) and "rupees" not in said and "what does the software cost?" in agent.unanswered and not agent.fake.seen


@pytest.mark.parametrize("text", ["which software do you mean?", "we use a CRM", "my staff does not use the software", "what are the fees?", "do you have an orientation?"])
def test_other_words_about_software_are_no_question_about_ours(text):
    assert not rules.asks_our_software(text) and not rules.asks_the_software_price(text)


@pytest.mark.parametrize("question, about", [
    ("अभी business में सबसे बड़ी दिक्कत क्या आती है?", "challenge"), ("अभी उसमें आपका सबसे बड़ा challenge क्या है?", "challenge"), ("What is the main problem there?", "challenge"),
    ("What is the biggest challenge in it for you right now?", "challenge"), ("आपका बिज़नेस क्या है?", "business"), ("What kind of business do you run?", "business"),
    ("What does your business do?", "business"), ("आपके लिए कौन सा दिन और समय ठीक रहेगा?", "time"), ("What day and time would suit you?", "time"), ("कब call करें?", "time"),
    ("The biggest challenge is time.", None), ("इनमें से कौन सा आपकी ज़रूरत के ज़्यादा करीब लगता है?", None), ("What does that cost you, in time or in money?", None),
    ("Can I tell you about it in half a minute?", None), (LINES["offer"][0], None), (LINES["offer"][1], None), (LINES["overview"][0], None), (LINES["overview"][1], None)])
def test_what_a_question_is_about(question, about):
    assert rules.topic(question) == about


def test_nothing_is_asked_a_third_time(make_agent):
    """A real call: a busy shop owner was asked 4 times for the biggest problem and 3 times for a time."""
    asks = ["अभी business में सबसे बड़ी दिक्कत क्या आती है?", "अभी उसमें आपका सबसे बड़ा challenge क्या है?", "अब बताइए, medical store में सबसे बड़ी दिक्कत क्या है?"]
    shop = {"business": "medical store"}
    agent = make_agent(*(plan(language="hi", say="", ask=ask, notes=shop) for ask in asks))
    said = [agent.reply(text) for text in ("हाँ जी मैं एक medical store चलाता हूँ", "वो तो अभी पता नहीं", "लेकिन अः वो सब छोड़ो")]
    assert said[:2] == asks[:2] and said[2] == LINES["overview"][1] and agent.overviewed

    agent = make_agent(*(plan(language="hi", say="", ask=ask, notes=shop) for ask in asks[:2]), plan(language="hi", say="मैं Altus Corp से हूँ।", ask=asks[2], notes=shop),
                       plan(language="hi", say="", ask=asks[2]))
    said = [agent.reply(text) for text in ("हाँ जी मैं एक medical store चलाता हूँ", "वो तो अभी पता नहीं", "आप ये सब किसके लिए पूछ रहे हैं?", "हाँ ठीक है")]
    assert said[2] == f"मैं Altus Corp से हूँ। {LINES['more'][1]}" and said[3] == LINES["overview"][1]  # their question gets its answer first


@pytest.mark.parametrize("hindi", [0, 1])
def test_a_busy_person_who_names_no_time_is_let_go(make_agent, hindi):
    words = (("I am busy, call me later", "not now, later", "I can't say now, just call me sometime later"), ("मैं busy हूँ बाद में call करो", "अभी नहीं बाद में", "अभी नहीं बता सकता बाद में कभी call करो"))[hindi]
    agent = make_agent(plan(action="callback", language=("en", "hi")[hindi], say="", ask=LINES["when"][hindi]))
    said = [agent.reply(text) for text in words]
    assert said[0] == said[1] == LINES["when"][hindi] and said[2] == LINES["call_later"][hindi]
    assert agent.ended and agent.outcome == "callback" and not agent.when


def test_a_day_without_an_hour_is_still_completed(make_agent):
    tomorrow = datetime.now(IST).replace(hour=16, minute=0) + timedelta(days=1)
    agent = make_agent(plan(action="callback", say=""), plan(action="callback", say=""), plan(action="callback", say="", when=f"{tomorrow:%Y-%m-%dT%H:%M}"))
    agent.reply("I am busy, call me later"), agent.reply("not now, later")
    assert "What time on" in agent.reply("tomorrow maybe") and not agent.ended
    agent.reply("at 4 pm")
    assert agent.when.hour == 16 and agent.outcome == "callback"


def test_an_agreed_talk_without_a_time_is_left_to_a_colleague(make_agent):
    agent = make_agent(plan(action="meeting", interest="hot", say=""))
    agent.overviewed = agent.offered = True
    said = [agent.reply(text) for text in ("yes that would be nice for me", "hmm I am not sure about it", "hard for me at the moment", "I really do not know")]
    assert said[:3] == [LINES["when"][0]] * 3 and said[3] == LINES["later"][0] and not agent.ended
    assert agent.outcome == "callback" and "please call to fix it" in agent.summary()
    agent = make_agent(plan(action="meeting", interest="hot", say=""))
    agent.overviewed = agent.offered = True
    said = [agent.reply(text) for text in ("yes that would be nice for me", "ok", "okay fine", "ok")]
    assert said == [LINES["when"][0], LINES["which_day"][0], LINES["when"][0], LINES["later"][0]]


def test_who_names_the_time_step_by_step_is_asked_until_it_is_complete(make_agent):
    """A real call: "in the evening", "5 o'clock", "today", "Wednesday" came one after another, and it became a meeting."""
    agent = make_agent(plan(action="meeting", interest="hot", say=""))
    agent.overviewed = agent.offered = True
    words = ("yes sure we can do that", "questions to ask to you", "I would be available in the evening time", "5 o clock I would prefer it", "well let me think", "the day would be Wednesday")
    assert all("?" in agent.reply(text) for text in words) and not agent.later and agent.outcome == "meeting"


def test_the_price_and_a_call_on_this_number_are_understood_in_hindi(make_agent):
    for text in ("कितने पैसे लगेंगे?", "इसमें कितना खर्चा आएगा", "kitne paise lagenge"):
        assert rules.asks_the_price(text)
    assert not rules.asks_the_price("हर महीने कितने पैसे डूब जाते हैं") and not rules.asks_the_price("how much time will it take?")
    assert rules.rather_a_call("आप मुझे इसी number पर call कर लीजिए") and not rules.rather_a_call("मुझे details mail कर दीजिए, फिर call कीजिए")
    agent = make_agent(plan(action="callback", say="मैं इसी number पर कल call कर दूँगी।"))
    agent.overviewed = agent.offered = agent.hindi = True
    agent.when, agent.outcome, agent.asking = datetime.now(IST) + timedelta(days=2), "meeting", "email"
    said = agent.reply("आप मुझे इसी number पर call कर लीजिए")
    assert "इसी number पर call करेंगे" in said and agent.outcome == "meeting"


def test_the_software_is_asked_twice_at_most(make_agent):
    asks = ["Which software or tools do you use every day?", "What tools do you use for the daily work?", "Which software or automation do you use right now?"]
    agent = make_agent(*(plan(say="That takes a lot of time.", ask=ask) for ask in asks), plan(say="It is a live session of 3 hours.", ask="Which apps do you use?", facts=["bss_orientation"]))
    agent.reply("yes, tell me"), agent.reply("we make garments"), agent.reply("the staff waits for me"), agent.reply("what happens in it?")
    asked = [t["text"] for t in agent.transcript if t["speaker"] == "agent" and rules.topic(t["text"]) == "software"]
    assert len(asked) <= 2
