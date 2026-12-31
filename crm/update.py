"""Writes the result of a finished call to the lead in the company CRM.

    python -m crm.update calls/2026-12-28-185012.json      send a saved result again

It sets the activity resolution (chosen in crm/resolution.py) and the next follow-up, fills in the fields of crm/fields.py, and
always adds a note with everything that was learned. Older notes stay, and so does what a person entered. A confirmed email
address is filled in only if the lead has none. It never changes a name, phone, product, stage or owner.
"""
import json
import sys
from pathlib import Path

from brain.agent import Models
from crm import fields
from crm.fetch import CRM, DO_NOT_CALL, REMINDER, CRMError, moment, path
from crm.resolution import choose

MAX_NOTE = 2000
OUTCOMES = {"meeting": "Wants to talk to the team", "callback": "Asked to be called later",
            "attending": "Will attend", "not_attending": "Cannot attend, please offer another date",
            "completed": "Conversation finished", "incomplete": "Call ended early", "not_interested": "Not interested",
            "opt_out": "Asked us not to call", "wrong_number": "Wrong number", "no_answer": "Not answered"}


def note_text(result: dict) -> str:
    warning = f"{DO_NOT_CALL} THIS PERSON AGAIN. " if result["outcome"] in ("opt_out", "wrong_number") else ""
    outcome = OUTCOMES.get(result["outcome"], result["outcome"])
    if result.get("reminder"):
        text = f"{warning}{REMINDER}{result['reminder']}: {outcome}. {result['summary']}".strip()
    else:
        text = f"{warning}AI voice agent call: {outcome}. Interest: {result['interest']}. {result['summary']}"
    if result.get("email"):
        text += f" Email: {result['email']}{'' if result.get('email_confirmed') else ' (not confirmed by them)'}."
    if result["outcome"] == "meeting" and result["follow_up_at"] and not result.get("retry"):
        text += (" To do: send the details and a Google Meet link for the 15 minute call with Mitul or Rohan." if result.get("email") else
                 " To do: Mitul or Rohan call them on this number. They gave no email address.")
    if result.get("retry"):
        text += f" {result['retry']}"
    if result.get("resolution"):
        text += f" Resolution {result['resolution']}: {result['resolution_reason']}"
    if filled := [name for name in result.get("filled") or [] if name[0].isupper()]:
        text += f" Filled in: {', '.join(filled)}."
    mark = f"[ref {result['call_id']}]"
    return f"{text[:MAX_NOTE - len(mark) - 1]} {mark}"


class Refused(CRMError):
    """The CRM did not take one of the values. The note is there, so the lead counts as called."""


def change_lead(crm: CRM, lead_id: str, change: dict) -> list[str]:
    """Returns what the CRM really took. It answers "ok" even when it ignores a value, such as a time that is over."""
    answer = crm.ask("PATCH", path(lead_id), json=change)
    if len(answer.get("changed", change)) >= len(change):
        return list(change)
    lead = crm.lead(lead_id)
    there = {"resolution_name": lead["resolution"] == change.get("resolution_name"),
             "follow_up_at": moment(lead["next_follow_up_at"]) == moment(change.get("follow_up_at")),
             "email": (lead["email"] or "").lower() == (change.get("email") or "").lower()}
    return [key for key in change if there[key]]


def show(crm: CRM, lead_id: str, field: str, value: str, why: str = "") -> None:
    """Shows in the "AI Call" field how the wish for a call is going. Fails if the CRM did not take it. Without a field only why is noted."""
    if field:
        crm.ask("PATCH", path(lead_id), json={"custom_data": {field: value}})
        if crm.lead(lead_id)["custom_data"].get(field) != value:
            raise CRMError(f"the CRM did not change the field {field}")
    if why:
        crm.ask("POST", f"{path(lead_id)}/notes", json={"note": f"AI assistant: not called. {why}"[:MAX_NOTE]})


def save_call(crm: CRM, result: dict, models: Models | None = None) -> list[str]:
    """Returns what was changed. Safe to repeat: the note is not added twice."""
    lead_id = result["lead_id"]
    only_note = result.get("reminder") and result["outcome"] not in ("opt_out", "wrong_number")
    if only_note:  # the lead keeps the resolution and the follow-up that the team has set for the orientation
        result["resolution"], result["resolution_reason"] = None, "a reminder leaves it as it is"
    elif not result.get("resolution"):
        result["resolution"], result["resolution_reason"] = choose(result, models or Models())
    lead, change, done, refused = crm.lead(lead_id), {}, [], []
    if result["follow_up_at"] and not only_note:
        change["follow_up_at"] = result["follow_up_at"]
    if result["resolution"]:
        change["resolution_name"] = result["resolution"]
    if result.get("email_confirmed") and not lead["email"]:
        change["email"] = result["email"]
    try:
        if change:
            done = change_lead(crm, lead_id, change)
            refused = [f"{key} ({change[key]}): the CRM ignored it" for key in change if key not in done]
    except CRMError:  # one refused value must not lose the others
        for key, value in change.items():
            try:
                if not change_lead(crm, lead_id, {key: value}):
                    raise CRMError("the CRM ignored it")
                done.append(key)
            except CRMError as error:
                refused.append(f"{key} ({value}): {error}")
    if result.get("retry") and result["follow_up_at"] and "follow_up_at" not in done:
        result["retry"] = None
    if result["resolution"] and "resolution_name" not in done:
        result["resolution"], result["resolution_reason"] = None, "the CRM refused it"
    done = [f"resolution {result['resolution']}" if key == "resolution_name" else key for key in done]
    # The note comes last, so it only claims what the CRM accepted.
    notes = crm.notes(lead_id)
    if not any(f"[ref {result['call_id']}]" in note for note in notes):
        result["filled"] = fields.fill(crm, lead, result, notes, OUTCOMES.get(result["outcome"], result["outcome"]))
        done += [f"fields ({', '.join(result['filled'])})"] if result["filled"] else []
        crm.ask("POST", f"{path(lead_id)}/notes", json={"note": note_text(result)})
        done.append("note")
    if refused:
        raise Refused(f"refused: {'; '.join(refused)}. Saved: {', '.join(done) or 'nothing new'}")
    return done


def send(file: Path, crm: CRM, models: Models | None = None) -> tuple[dict, list[str]]:
    """Sends a saved result. "in_crm" in the file says whether the CRM has it."""
    result, done, refused = json.loads(file.read_text(encoding="utf-8")), [], None
    try:
        done = save_call(crm, result, models)
    except Refused as error:
        refused = error
    result["in_crm"] = True
    file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if refused:
        raise refused
    return result, done


def unsent(folder: Path) -> list[Path]:
    """Results that the CRM did not get, for example because it was down. Files without the mark are older."""
    return [file for file in sorted(folder.glob("*.json"))
            if json.loads(file.read_text(encoding="utf-8")).get("in_crm") is False]


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) != 2:
        print(__doc__)
        return 1
    file = Path(sys.argv[1])
    if not json.loads(file.read_text(encoding="utf-8")).get("lead_id"):
        print("This call was not made to a CRM lead, so there is nothing to update.")
        return 1
    try:
        result, done = send(file, CRM())
        print("Saved in the CRM:", ", ".join(done) or "nothing new")
        if not result["resolution"]:
            print("Resolution not set:", result["resolution_reason"])
    except CRMError as error:
        print(f"NOT saved: {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
