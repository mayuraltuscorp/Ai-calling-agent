"""A short report of one day's calls, ready to send. It has no names and no phone numbers.

    python report.py                  today
    python report.py 2026-12-30       another day

It reads the calls that are saved on this computer, in calls/. Test calls count too.
"""
import json
import sys
from collections import Counter
from datetime import date, datetime
from pathlib import Path

from config import CALLS

REFUSED = ("not_interested", "opt_out", "wrong_number")
LINES = {"meeting": "Agreed to a talk with the team", "callback": "Asked to be called later", "not_interested": "Not interested",
         "opt_out": "Asked us not to call again", "wrong_number": "Wrong number", "incomplete": "Call ended early",
         "completed": "Conversation finished without a next step"}


def calls_of(day: date, folder: Path) -> list[dict]:
    calls = [json.loads(file.read_text(encoding="utf-8")) for file in sorted(folder.glob(f"{day}-*.json"))]
    return [call for call in calls if not call.get("practice")]


def report(day: date, calls: list[dict]) -> str:
    title = f"AI assistant, {day:%d %b %Y}"
    if not calls:
        return f"{title}\nNo calls."
    everyone, calls = calls, [call for call in calls if not call.get("reminder")]  # a reminder is no sales call
    talks = [call for call in calls if call["outcome"] != "no_answer"]
    interested = [call for call in talks if call["interest"] in ("warm", "hot") and call["outcome"] not in REFUSED]
    lines = [title, f"Calls: {len(calls)}", f"Answered: {len(talks)}", f"Interested: {len(interested)}"]
    outcomes = Counter(call["outcome"] for call in talks)
    lines += [f"{text}: {outcomes[outcome]}" for outcome, text in LINES.items() if outcomes[outcome]]
    if talks:
        seconds = round(sum(call["seconds"] for call in talks) / len(talks))
        lines.append(f"Average talk: {seconds // 60} min {seconds % 60} s")
    if waits := [turn["hear"] + turn["think"] + turn["voice"] for call in talks for turn in call["timings"]]:
        lines.append(f"Time until it replies: {sum(waits) / len(waits):.1f} s on average, {max(waits):.1f} s at most")
    if reminders := [call["outcome"] for call in everyone if call.get("reminder")]:
        lines.append(f"Reminders of an orientation: {len(reminders)}, will attend: {reminders.count('attending')}, cannot: {reminders.count('not_attending')}")
    if questions := list(dict.fromkeys(question for call in everyone for question in call["unanswered"])):
        lines += ["", "Left for the team:", *(f"- {question[1:-1] if question[0] + question[-1] == '()' else question}" for question in questions)]
    if missing := sum(call.get("in_crm") is False for call in everyone):
        lines += ["", f"Not in the CRM yet: {missing}. They are sent when the next run starts."]
    return "\n".join(lines)


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        day = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else datetime.now().date()
    except ValueError:
        print(__doc__)
        return 1
    print(report(day, calls_of(day, CALLS)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
