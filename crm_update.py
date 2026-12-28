"""Writes the result of a finished call to the lead in the company CRM.

    python crm_update.py calls/2026-12-28-185012.json      send a saved result again

It adds a note, sets the next follow-up, and fills the BANT fields that are still empty.
It never changes a name, phone, product, stage or owner. A call resolution is set only for the
outcomes in CRM_RESOLUTIONS, because the API reference does not list the valid names.
"""
import json
import sys
from pathlib import Path

from config import settings
from crm_fetch import CRM, DO_NOT_CALL, CRMError, path

MAX_NOTE = 2000
OUTCOMES = {"meeting": "Wants to talk to the team", "callback": "Asked to be called later",
            "completed": "Conversation finished", "incomplete": "Call ended early", "not_interested": "Not interested",
            "opt_out": "Asked us not to call", "wrong_number": "Wrong number", "no_answer": "Not answered"}
BANT = {"bant_b": "budget", "bant_a": "decision_maker", "bant_n": "problem", "bant_t": "timeline"}


def note_text(result: dict) -> str:
    warning = f"{DO_NOT_CALL} THIS PERSON AGAIN. " if result["outcome"] in ("opt_out", "wrong_number") else ""
    text = (f"{warning}AI voice agent call: {OUTCOMES.get(result['outcome'], result['outcome'])}. "
            f"Interest: {result['interest']}. {result['summary']}")
    mark = f"[ref {result['call_id']}]"
    return f"{text[:MAX_NOTE - len(mark) - 1]} {mark}"


def save_call(crm: CRM, result: dict) -> list[str]:
    """Returns what was changed. Safe to repeat: the note is not added twice."""
    lead_id, done = result["lead_id"], []
    if not any(f"[ref {result['call_id']}]" in note for note in crm.notes(lead_id)):
        crm.ask("POST", f"{path(lead_id)}/notes", json={"note": note_text(result)})
        done.append("note")

    change = {}
    if result["follow_up_at"]:
        change["follow_up_at"] = result["follow_up_at"]
    resolution = json.loads(settings.crm_resolutions or "{}").get(result["outcome"])
    if resolution:
        change["resolution_name"] = resolution
    existing = crm.lead(lead_id)["custom_data"]
    learned = {field: result["notes"][note] for field, note in BANT.items()
               if result["notes"].get(note) and not existing.get(field)}
    if learned:
        change["custom_data"] = learned
    if change:
        crm.ask("PATCH", path(lead_id), json=change)
    return done + list(change)


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__)
        return 1
    result = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    if not result.get("lead_id"):
        print("This call was not made to a CRM lead, so there is nothing to update.")
        return 1
    try:
        print("Saved in the CRM:", ", ".join(save_call(CRM(), result)) or "nothing new")
    except CRMError as error:
        print(f"NOT saved: {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
