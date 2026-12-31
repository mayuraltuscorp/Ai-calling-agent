"""Fills in the fields of a lead after a call, in addition to the note. What a person entered there is never changed.

CRM_FILL_FIELDS in .env says which fields. A field that this CRM does not have is skipped.
"""
import re
from datetime import datetime

from brain import rules
from config import settings
from crm.fetch import CALL_MARK, CRM, CRMError, path

HEARD = "Assumed"  # the AI heard it in the call. "Confirmed" is left to a colleague who has checked it
LABELS = {"lead_temperature": "Lead temperature", "bant_b": "Budget", "bant_a": "Authority", "bant_n": "Need", "bant_t": "Timeline"}
MAX_REMARKS = 5000


def heard(result: dict) -> dict[str, str]:
    """What the call says about the lead. Only what is clear: a wrong budget is worse than an empty one."""
    notes, outcome, values = result.get("notes") or {}, result["outcome"], {}
    if outcome in ("no_answer", "opt_out", "wrong_number") or result.get("reminder"):
        return values
    if outcome == "not_interested":
        values["lead_temperature"] = "Cold"
    elif result["interest"] in ("hot", "warm"):  # "cold" is also where every call starts, so it says nothing about a busy person
        values["lead_temperature"] = result["interest"].capitalize()
    if notes.get("problem"):
        values["bant_n"] = HEARD
    if re.search(r"\d|\b(lakhs?|crores?|thousand|hundred)\b|लाख|हज़ार|हजार|करोड़", notes.get("budget", ""), re.I):
        values["bant_b"] = HEARD
    who = notes.get("decision_maker", "")
    if re.search(r"\b(self|himself|herself|themselves|owner|founder|caller|proprietor|director)\b", who, re.I) and not re.search(
            r"\b(not|isn't|partner|brother|sister|father|son|wife|husband|boss|with|and)\b", who, re.I):
        values["bant_a"] = HEARD
    timeline = notes.get("timeline", "")  # mostly the time of the next talk, which is no timeline for buying
    if timeline and not rules.names_a_time(timeline) and not re.search(r"\b(call|callback|meeting|talk|today|now)\b", timeline, re.I):
        values["bant_t"] = HEARD
    return values


def remark(result: dict, outcome: str) -> str:
    said = "" if result["outcome"] == "no_answer" or not result["summary"] else f" {result['summary']}"
    outcome = f"Reminder for {result['reminder']}: {outcome}" if result.get("reminder") else outcome
    return f"{datetime.fromisoformat(result['called_at']):%d %b %Y, %H:%M}, AI call: {outcome}.{said}"


def fill(crm: CRM, lead: dict, result: dict, notes: list[str], outcome: str) -> list[str]:
    """Returns what the CRM took. A field that fails never holds up the others or the note."""
    values, wanted, starts = heard(result), {}, {}
    if result.get("called_at"):
        values["calling_remarks"] = remark(result, outcome)
        if not result.get("practice"):
            values["last_called_on"] = result["called_at"][:10]
    try:
        for start in settings.fill_fields:
            if start not in values:
                continue
            name, new = crm.field(start), values[start]
            old = str(lead["custom_data"].get(name) or "").strip()
            if start == "calling_remarks":  # the newest call on top, and everything that was there stays
                new = f"{new}\n{old}".strip() if new.split(", AI call")[0] not in old else old
                free = len(new) <= MAX_REMARKS
            elif start == "last_called_on":
                free = old < new
            else:  # the temperature may change from call to call, as long as nobody else has set it
                ours = start == "lead_temperature" and any(CALL_MARK in note and f"{LABELS[start]} {old}" in note for note in notes)
                free = old.lower() in ("", "not known") or ours
            if free and new != old:
                wanted[name], starts[name] = new, start
        send(crm, lead["id"], wanted)
        there = crm.lead(lead["id"])["custom_data"] if wanted else {}  # it can answer "ok" and still ignore a value
    except CRMError:
        return []
    taken = [starts[name] for name, value in wanted.items() if there.get(name) == value]
    return [f"{LABELS[start]} {wanted[name]}" if start in LABELS else start.replace("_", " ") for name, start in starts.items() if start in taken]


def send(crm: CRM, lead_id: str, wanted: dict[str, str]) -> None:
    """One field that the CRM refuses takes the others down with it, so then each is sent alone."""
    for part in [wanted, *({name: value} for name, value in wanted.items())] if wanted else []:
        try:
            crm.ask("PATCH", path(lead_id), json={"custom_data": part})
            if part is wanted:
                return
        except CRMError as error:
            if not str(error).startswith("400"):
                raise
