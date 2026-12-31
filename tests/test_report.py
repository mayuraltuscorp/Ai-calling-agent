"""python report.py: the figures of one day."""
import json
from datetime import date

from report import calls_of, report

DAY = date(2026, 12, 30)


def call(outcome, interest="cold", seconds=100, **more):
    return {"outcome": outcome, "interest": interest, "seconds": seconds, "timings": [], "unanswered": [], **more}


def test_the_figures():
    turns = [{"hear": 0.5, "think": 0.5, "voice": 0.0}, {"hear": 1.0, "think": 1.5, "voice": 0.5}]
    text = report(DAY, [call("meeting", "hot", 200, timings=turns), call("callback", "warm", 40), call("opt_out", "warm", 60), call("no_answer", seconds=0)])
    assert text.splitlines() == ["AI assistant, 30 Dec 2026", "Calls: 4", "Answered: 3", "Interested: 2", "Agreed to a talk with the team: 1",
                                 "Asked to be called later: 1", "Asked us not to call again: 1", "Average talk: 1 min 40 s",
                                 "Time until it replies: 2.0 s on average, 3.0 s at most"]


def test_open_questions_once_and_results_that_the_crm_lacks():
    text = report(DAY, [call("completed", unanswered=["What is GST?", "(they prefer WhatsApp)"], in_crm=False), call("completed", unanswered=["What is GST?"], in_crm=True)])
    assert text.count("- What is GST?") == 1 and "- they prefer WhatsApp" in text and "Not in the CRM yet: 1." in text


def test_a_day_without_calls_or_answers():
    assert report(DAY, []) == "AI assistant, 30 Dec 2026\nNo calls."
    assert report(DAY, [call("no_answer", seconds=0)]).splitlines()[1:] == ["Calls: 1", "Answered: 0", "Interested: 0"]


def test_only_real_calls_of_that_day(tmp_path):
    for name, more in {"2026-12-30-101010": {}, "2026-12-30-111111": {"practice": True}, "2026-12-29-101010": {}}.items():
        (tmp_path / f"{name}.json").write_text(json.dumps(call("meeting", **more)), encoding="utf-8")
    assert len(calls_of(DAY, tmp_path)) == 1


def test_reminders_have_their_own_line():
    calls = [call("meeting", "hot"), *(call(outcome, reminder="BSSO on 08 Jan 2027 at 16:30", unanswered=["Is there parking?"]) for outcome in ("attending", "not_attending", "no_answer"))]
    text = report(DAY, calls)
    assert "Calls: 1\nAnswered: 1" in text and "Reminders of an orientation: 3, will attend: 1, cannot: 1" in text and "- Is there parking?" in text
