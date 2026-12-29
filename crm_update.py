"""Writes the result of a finished call to the lead in the company CRM.

    python crm_update.py calls/2026-12-28-185012.json      send a saved result again

It sets the activity resolution (chosen in crm_resolution.py) and the next follow-up, and adds a note. It never
changes a name, phone, product, stage, owner or BANT status; what was learned for BANT is in the note.
"""
import json
import sys
from pathlib import Path

from agent import Models
from crm_fetch import CRM, DO_NOT_CALL, CRMError, path
from crm_resolution import choose

MAX_NOTE = 2000
OUTCOMES = {"meeting": "Wants to talk to the team", "callback": "Asked to be called later",
            "completed": "Conversation finished", "incomplete": "Call ended early", "not_interested": "Not interested",
            "opt_out": "Asked us not to call", "wrong_number": "Wrong number", "no_answer": "Not answered"}


def note_text(result: dict) -> str:
    warning = f"{DO_NOT_CALL} THIS PERSON AGAIN. " if result["outcome"] in ("opt_out", "wrong_number") else ""
    text = (f"{warning}AI voice agent call: {OUTCOMES.get(result['outcome'], result['outcome'])}. "
            f"Interest: {result['interest']}. {result['summary']}")
    if result.get("resolution"):
        text += f" Resolution {result['resolution']}: {result['resolution_reason']}"
    mark = f"[ref {result['call_id']}]"
    return f"{text[:MAX_NOTE - len(mark) - 1]} {mark}"


def save_call(crm: CRM, result: dict, models: Models | None = None) -> list[str]:
    """Returns what was changed. Safe to repeat: the note is not added twice."""
    lead_id = result["lead_id"]
    if not result.get("resolution"):
        result["resolution"], result["resolution_reason"] = choose(result, models or Models())
    change, refused = {}, None
    if result["follow_up_at"]:
        change["follow_up_at"] = result["follow_up_at"]
    if result["resolution"]:
        change["resolution_name"] = result["resolution"]
    if change:
        try:
            crm.ask("PATCH", path(lead_id), json=change)
        except CRMError as error:
            if "resolution_name" not in change:
                raise
            refused = error  # a refused resolution must not lose the follow-up and the note
            result["resolution"] = None
            del change["resolution_name"]
            if change:
                crm.ask("PATCH", path(lead_id), json=change)
    done = [f"resolution {value}" if key == "resolution_name" else key for key, value in change.items()]
    # The note comes last, so it only claims what the CRM accepted.
    if not any(f"[ref {result['call_id']}]" in note for note in crm.notes(lead_id)):
        crm.ask("POST", f"{path(lead_id)}/notes", json={"note": note_text(result)})
        done.append("note")
    if refused:
        raise CRMError(f"the resolution was refused: {refused}. Saved: {', '.join(done) or 'nothing new'}")
    return done


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) != 2:
        print(__doc__)
        return 1
    result = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    if not result.get("lead_id"):
        print("This call was not made to a CRM lead, so there is nothing to update.")
        return 1
    try:
        print("Saved in the CRM:", ", ".join(save_call(CRM(), result)) or "nothing new")
        if not result["resolution"]:
            print("Resolution not set:", result["resolution_reason"])
    except CRMError as error:
        print(f"NOT saved: {error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
