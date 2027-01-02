"""Talks with the real AI, by text. No phone rings, and the CRM is not touched.

    python check_talks.py             all four talks, about 4 minutes
    python check_talks.py reminder    only this one: sale, hindi, refusal or reminder

The automatic tests (python -m pytest) use a pretend AI, so they cannot see when the real one answers in an unexpected way.
Run this after every change to what the agent says, and before the code goes to GitHub. All four talks use about 30 of the
300 requests that the free AI plan gives for the three models and a day. The people in the talks are made up.
"""
import re
import sys
import time
from datetime import datetime, timedelta

from brain import rules
from brain.agent import DAYS, IST, NEXT, Agent, ModelError, Models

PATIENCE = 3  # how often it waits for the AI, when the words of this minute are used up
PAUSE = 4  # seconds after each answer of the AI, because the free plan allows 8,000 tokens a minute
MOST = 18  # turns
DAY = (datetime.now(IST) + timedelta(days=2)).replace(hour=16, minute=0, second=0, microsecond=0)  # when the caller is free

# What the caller says: the first line that fits the agent's words and still has an answer left. "" fits everything.
TALKS = {
    "sale": ({"name": "Rahul Sharma"}, [
        ("speaking with", "yes speaking"),
        ("2 minutes", "yes please go on"),
        ("sounds closer|better fit|which (of the two|orientation)", "Okay. But where is your company exactly located?", "I would prefer the second one"),
        ("useful for your business", "I would prefer the second one"),
        ("15 minutes|what day|which day|what time", *[f"yes I am free on {DAY:%A} around 4 PM"] * 3),
        ("correct", "yes it is"),
        ("email|at sign", *["my email is rahul one two at the rate example dot com"] * 2),
        ("anything else", "no, thank you for your time"),
        ("software|tools", "we only use Excel"),
        ("", "my company makes medicines", "it is difficult to manage the work from start to end, and the transport of the goods",
         "I have to check everything myself", "about twenty people", "yes, that is right")]),
    "hindi": ({"name": "Rahul Sharma", "introducer": "Asha Mehta"}, [
        ("speaking with", "हाँ जी बोल रहा हूँ"),
        ("2 मिनट", "हाँ बताइए"),
        ("ज़्यादा करीब|(सा|से) orientation|PSO या BSSO|काम का लगता", "कितने पैसे लगेंगे?", "दूसरा वाला", "हाँ, दूसरा वाला"),
        ("15 मिनट|दिन|कितने बजे|किस समय", *[f"{DAYS[1][DAY.weekday()]} को शाम चार बजे"] * 3),
        ("email|address", *["आप मुझे इसी number पर call कर लीजिए"] * 2),
        ("और कुछ", "नहीं, बस इतना ही, धन्यवाद"),
        ("software|tools|सॉफ्टवेयर|टूल", "सिर्फ Excel"),
        ("", "मेरी garment की factory है", "सब कुछ मुझे ही देखना पड़ता है, staff मेरे बिना काम नहीं करता", "रोज़ तीन चार घंटे लगते हैं", "हाँ, सही है", "जी हाँ")]),
    "refusal": ({"name": "Vikram Rao"}, [
        ("speaking with", "yes"),
        ("2 minutes", "yes, tell me"),
        ("half a minute", "no thank you"),
        ("", "we run a few medical stores", "no, I am not interested", "no", "no")]),
    "reminder": ({"name": "Vikram Rao"}, [
        ("speaking with", "yes"),
        ("able to join", "who will take the session?", "can I bring my business partner?", "yes I will come"),
        ("anything else", "when do I get the link?", "no, that's all"),
        ("", "no, that's all", "bye")]),
}


def answers(replies: list[tuple], line: str, used: dict) -> str:
    for number, (fits, *words) in enumerate(replies):
        if used.get(number, 0) < len(words) and re.search(fits, line, re.I):
            used[number] = used.get(number, 0) + 1
            return words[used[number] - 1]
    return "bye"


def think(agent: Agent, words: str) -> dict:
    """As on the phone: when every model rests, it waits until one is free again."""
    for left in reversed(range(PATIENCE)):
        try:
            return agent.think(words)
        except ModelError:
            if not left:
                raise
            time.sleep(min(agent.models.next_in(), 60) + PAUSE)


def talk(name: str, models: Models | None = None) -> Agent:
    lead, replies = TALKS[name]
    if name == "reminder":
        NEXT.setdefault("bss_", DAY)  # also while no date is known
    agent, used = Agent(dict(lead), models, remind="bss_" if name == "reminder" else ""), {}
    line = agent.opening
    print(f"\n==== {name}\nAgent:  {line}", flush=True)
    for _ in range(MOST):
        if agent.ended:
            break
        words = answers(replies, line, used)
        agent.models.last, began = "", time.monotonic()
        line = agent.speak(words, think(agent, words))
        print(f"Caller: {words}\nAgent:  {line}   [{time.monotonic() - began:.1f}s {agent.models.last or 'rules'}]", flush=True)
        time.sleep(PAUSE if agent.models.last else 0)
    return agent


def checks(name: str, agent: Agent) -> dict[str, bool]:
    """What must be true after the talk."""
    lines = [turn["text"] for turn in agent.transcript if turn["speaker"] == "agent"]
    said, result = "\n".join(lines), agent.result()
    asked = [rules.topic(line) for line in lines]
    sentences = re.split(r"(?<=[.?!\u0964])\s+", said)
    agreed = result["outcome"] == "meeting" and result["follow_up_at"] == DAY.isoformat()
    found = {"asks for the name first": "Am I speaking with" in lines[0], "says goodbye itself": agent.ended,
             "asks nothing a third time": all(asked.count(topic) <= 2 for topic in ("challenge", "business", "software"))}
    if name in ("sale", "hindi"):
        found |= {"presents both orientations": "PSO" in said and "BSSO" in said, f"agrees the talk on {DAY:%A} at 4 PM": agreed,
                  "names Mitul or Rohan only after the orientations": "PSO" in said and not re.search("Mitul|Rohan", said[:said.index("PSO")])}
    if name == "sale":
        found |= {"takes the email address": result["email"] == "rahul12@example.com" and result["email_confirmed"]}
    if name == "hindi":
        found |= {"says who referred them, after the name": "Asha Mehta" in said and "Asha Mehta" not in lines[0], "names the right fee": "249" in said,
                  "answers in Hindi": all(re.search("[\u0900-\u097f]", line) for line in lines[1:])}
    if name == "refusal":
        found |= {"takes no for an answer": result["outcome"] == "not_interested" and not result["follow_up_at"], "offers no talk": not re.search("Mitul|Rohan", said)}
    if name == "reminder":
        found |= {"takes only a yes for a yes": said.count("Will you be able to join?") >= 3 and result["outcome"] == "attending",
                  "treats them as registered": not any(map(rules.tells_to_register, sentences)),
                  "allows nothing that no fact says": not any(rules.permits(s) and not re.search("online|link", s, re.I) for s in sentences),
                  "sells nothing": not re.search("Mitul|Rohan|Google Meet", said)}
    return found


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    names = sys.argv[1:] or list(TALKS)
    if not set(names) <= set(TALKS):
        print(__doc__)
        return 1
    wrong, unknown = [], []
    for name in names:
        try:
            agent = talk(name)
        except ModelError as error:
            print(f"  NOT CHECKED: the AI did not answer ({error})")
            unknown.append(name)
            continue
        for what, fine in checks(name, agent).items():
            print(f"  {'ok   ' if fine else 'WRONG'} {what}")
            wrong += [] if fine else [f"{name}: {what}"]
    print("\n" + "\n".join([*(f"WRONG  {text}" for text in wrong), *(f"NOT CHECKED  {name}" for name in unknown)] or [f"All fine: {', '.join(names)}."]))
    return 1 if wrong or unknown else 0


if __name__ == "__main__":
    raise SystemExit(main())
