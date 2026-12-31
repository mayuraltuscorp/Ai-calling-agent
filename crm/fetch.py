"""Reads leads from the company CRM (Marketplace Leads API) and decides who is called next. Changes nothing.

    python -m crm.fetch      check the API key and list the newest leads and the resolutions in use

Order: fresh leads first, newest at the top. Then leads whose follow-up is due, the longest waiting first.
Everyone else is not called: marked DND, handled already, a follow-up later, or a meeting with a colleague.
"""
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import quote

import httpx

from config import normalise_phone, settings
from crm.resolution import MEETING_NAME, STOP_NAME

PAGE = 100  # the API's maximum
DO_NOT_CALL = "DO NOT CALL"
CALL_MARK = "[ref call-"  # in every note this agent writes
MAX_TRIES = 3  # calls without an answer, then the lead is left to a person
REMINDER = "AI reminder call for "  # begins the note of a reminder. Such a call is no sales call, so CALL_MARK is not in it
BROKE_OFF = "The call broke off."  # in the note of such a call
CALL_NOW = ("fresh", "due")
WISH = "Call now"  # what a person sets in the "AI Call" field of a lead to have it called
LEFT_OUT = {"blocked": "do not call", "later": "follow-up is later", "handled": "handled already",
            "meeting": "has a meeting with a colleague"}


class CRMError(Exception):
    pass


class CRM:
    def __init__(self, transport: httpx.BaseTransport | None = None):
        if not settings.crm_api_key.strip():
            raise CRMError("set CRM_API_KEY in .env")
        if not settings.crm_base_url.startswith("https://"):
            raise CRMError("CRM_BASE_URL must start with https://")
        self.client = httpx.Client(base_url=settings.crm_base_url.rstrip("/") + "/", timeout=20, transport=transport,
                                   headers={"Authorization": f"Bearer {settings.crm_api_key.strip()}"})
        self._fields: set[str] | None = None

    def ask(self, method: str, path: str, **options) -> dict:
        try:
            response = self.client.request(method, path, **options)
            data = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise CRMError(f"no usable reply from the CRM: {type(error).__name__}") from error
        if not isinstance(data, dict) or response.is_error or not data.get("ok"):
            reason = data.get("error") if isinstance(data, dict) else None
            raise CRMError(f"{response.status_code}: {reason or 'no explanation given'}")
        return data

    def leads(self) -> list[dict]:
        """Every lead the key can read, from all pages."""
        found: dict[str, dict] = {}
        for service in [s.strip() for s in settings.crm_service.split(",") if s.strip()] or [None]:
            page = 1
            while True:
                query = {"limit": PAGE, "page": page, **({"service": service} if service else {})}
                batch = self.ask("GET", "leads", params=query).get("leads") or []
                new = {raw["id"]: to_lead(raw) for raw in batch if raw["id"] not in found}
                found |= new
                if len(batch) < PAGE or not new:
                    break
                page += 1
        return list(found.values())

    def lead(self, lead_id: str) -> dict:
        return to_lead(self.ask("GET", path(lead_id))["lead"])

    def field(self, start: str) -> str:
        """The full name of a lead field. The CRM adds a code to most of them, as in "last_called_on_3a80a5"."""
        if self._fields is None:
            self._fields = {name for lead in self.leads() for name in lead["custom_data"]}
        return next((name for name in sorted(self._fields) if re.fullmatch(rf"{re.escape(start)}(_[0-9a-f]{{2,8}})?", name)), start)

    def notes(self, lead_id: str) -> list[str]:
        return [item.get("note") or "" for item in self.activities(lead_id)]

    def activities(self, lead_id: str) -> list[dict]:
        return self.ask("GET", f"{path(lead_id)}/notes").get("activities") or []

    def remember(self, lead: dict) -> dict:
        """The lead with how often nobody answered since the last talk, and whether that talk broke off, from this agent's own notes."""
        ours = sorted((a for a in self.activities(lead["id"]) if CALL_MARK in (a.get("note") or "")),
                      key=lambda a: moment(a.get("created_at")), reverse=True)
        return {**lead, "tries": next((i for i, a in enumerate(ours) if "call: Not answered" not in a["note"]), len(ours)),
                "broke_off": bool(ours) and BROKE_OFF in ours[0]["note"]}

    def standing(self, lead: dict) -> str:
        """One of CALL_NOW or LEFT_OUT. Needs a lead from lead(), which has the resolution."""
        activities = self.activities(lead["id"])
        if STOP_NAME.search(lead["resolution"] or "") or any((item.get("note") or "").startswith(DO_NOT_CALL) for item in activities):
            return "blocked"
        if MEETING_NAME.search(lead["resolution"] or ""):
            return "meeting"  # its follow-up is the time of the meeting, not of another call
        our_calls = [moment(item.get("created_at")) for item in activities if CALL_MARK in (item.get("note") or "")]
        if lead["next_follow_up_at"]:
            follow_up = moment(lead["next_follow_up_at"])
            if follow_up > datetime.now(timezone.utc):
                return "later"
            return "handled" if our_calls and max(our_calls) >= follow_up else "due"
        return "handled" if lead["resolution"] or our_calls else "fresh"

    def waiting(self, phones: list[str] | None, blocked: set[str] = frozenset(), chosen: list[str] | None = None,
                owner: str = "") -> tuple[list[dict], dict[str, int]]:
        """Everyone to call now, in order, and how many are left out for which reason.
        phones limits the choice to these numbers; None allows every lead. chosen: only these lead ids.
        owner: only leads that the CRM has assigned to this user, whatever was chosen."""
        listed, others, left_out = [], [], Counter()
        everyone = self.newest_first()
        if missing := len(set(chosen or ()) - {lead["id"] for lead in everyone}):
            left_out["not found in the CRM"] = missing
        for lead in everyone:
            phone = normalise_phone(lead["phone"])
            if chosen is not None and lead["id"] not in chosen:
                others.append(lead)
            elif phone and (phones is None or phone in phones):
                listed.append(lead)
            else:
                left_out["not in LIVE_ALLOWED_NUMBERS" if phone else "no Indian mobile number"] += 1
        numbers = {normalise_phone(lead["phone"]) for lead in listed}
        others = [lead for lead in others if normalise_phone(lead["phone"]) in numbers]  # the same people on leads that were not chosen
        with ThreadPoolExecutor(4) as pool:
            leads, others = (list(pool.map(lambda lead: self.current(lead["id"]), some)) for some in (listed, others))
        # One person can be on several leads: a "do not call" on one counts for all, and nobody is called twice.
        stop = set(blocked) | {normalise_phone(lead["phone"]) for lead in (*leads, *others) if lead["standing"] == "blocked"}
        fresh, due, taken = [], [], set()
        for lead in leads:
            phone, standing = normalise_phone(lead["phone"]), lead["standing"]
            if owner and lead["assigned_to"] != owner:
                left_out["assigned to somebody else"] += 1
            elif phone in stop:
                left_out[LEFT_OUT["blocked"]] += 1
            elif standing not in CALL_NOW:
                left_out[LEFT_OUT[standing]] += 1
            elif phone in taken:
                left_out["same phone as another lead"] += 1
            else:
                taken.add(phone)
                (fresh if standing == "fresh" else due).append(lead)
        return fresh + sorted(due, key=lambda lead: moment(lead["next_follow_up_at"])), dict(left_out)

    def to_remind(self, short: str, reminder: str, phones: list[str] | None, blocked: set[str] = frozenset(),
                  chosen: list[str] | None = None, owner: str = "") -> tuple[list[dict], dict[str, int]]:
        """Leads in the stage before an orientation ("Pre BSSO"), and how many of them are left out for which reason.
        short: PSO or BSSO. reminder: with its date, as in the note, so that nobody is reminded twice."""
        everyone, left_out = self.leads(), Counter()
        picked = [lead for lead in everyone if (lead["stage"] or "").strip().lower() == f"pre {short.lower()}" and (chosen is None or lead["id"] in chosen)]
        numbers = {normalise_phone(lead["phone"]) for lead in picked} - {None}
        with ThreadPoolExecutor(4) as pool:
            same_phone = list(pool.map(lambda lead: self.current(lead["id"]), [lead for lead in everyone if normalise_phone(lead["phone"]) in numbers]))
        stop = set(blocked) | {normalise_phone(lead["phone"]) for lead in same_phone if lead["standing"] == "blocked"}
        leads, details = {}, {lead["id"]: lead for lead in same_phone}
        for lead in picked:
            lead, phone = details.get(lead["id"], lead), normalise_phone(lead["phone"])
            if not phone:
                left_out["no Indian mobile number"] += 1
            elif phones is not None and phone not in phones:
                left_out["not in LIVE_ALLOWED_NUMBERS"] += 1
            elif owner and lead["assigned_to"] != owner:
                left_out["assigned to somebody else"] += 1
            elif phone in stop:
                left_out[LEFT_OUT["blocked"]] += 1
            elif re.search(r"not interested|junk", lead["resolution"] or "", re.I):
                left_out["not interested"] += 1
            elif any(f"{REMINDER}{reminder}" in note and ": Not answered" not in note for note in self.notes(lead["id"])):
                left_out["reminded already"] += 1
            elif phone in leads:
                left_out["same phone as another lead"] += 1
            else:
                leads[phone] = lead
        return list(leads.values()), dict(left_out)

    def wishes(self) -> list[tuple[dict, str]]:
        """Leads that somebody set to "Call now" in the CRM, each with the full name of that field."""
        return [(lead, field) for lead in self.leads() for field in lead["custom_data"] if field.startswith(settings.crm_call_field) and wished(lead, field)]

    def due(self, phones: list[str]) -> list[dict]:
        """Leads with one of these phones whose follow-up time has come."""
        ours = [self.lead(lead["id"]) for lead in self.leads() if normalise_phone(lead["phone"]) in phones]
        come = [lead for lead in ours if lead["next_follow_up_at"] and moment(lead["next_follow_up_at"]) <= datetime.now(timezone.utc)]
        return [lead for lead in come if self.standing(lead) == "due"]

    def next_lead(self, phones: list[str] | None, blocked: set[str] = frozenset()) -> dict:
        everyone, _ = self.waiting(phones, blocked)
        if not everyone:
            raise CRMError("no lead that may be called is fresh or due for a follow-up")
        return everyone[0]

    def current(self, lead_id: str) -> dict:
        lead = self.lead(lead_id)
        return {**lead, "standing": self.standing(lead)}

    def chosen_lead(self, lead_id: str, practice: bool = False) -> dict:
        lead = self.current(lead_id)
        if lead["standing"] == "blocked" and not practice:  # in practice no phone rings
            raise CRMError("this lead asked not to be called again")
        return lead

    def newest_first(self) -> list[dict]:
        return sorted(self.leads(), key=lambda lead: moment(lead["created_at"]), reverse=True)


def moment(raw: str | None) -> datetime:
    try:
        when = datetime.fromisoformat(raw)
    except (TypeError, ValueError):
        return datetime.min.replace(tzinfo=timezone.utc)
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def path(lead_id: str) -> str:
    return f"leads/{quote(lead_id, safe='')}"


def known(raw: dict, field: str) -> str | None:
    """A custom field of the lead. The CRM adds a code to most names ("introducer_name_f9cd6d"), so only the beginning counts."""
    own = raw.get("custom_data") or {}
    values = (str(own[name] or "").strip() for name in sorted(own) if name.startswith(field) and not isinstance(own[name], (dict, list)))
    return next((value for value in values if not re.fullmatch(r"\W*(na|n/a|nil|none|no|not known|unknown)?\W*", value, re.I)), None)


def wished(lead: dict, field: str) -> bool:
    return str(lead["custom_data"].get(field)).strip().lower().startswith(WISH.lower())


def to_lead(raw: dict) -> dict:
    product, stage = raw.get("product") or {}, raw.get("stage")
    return {"id": raw["id"], "name": " ".join(filter(None, (raw.get("first_name"), raw.get("last_name")))),
            "phone": raw.get("phone"), "email": raw.get("email"), "product": product.get("name") or product.get("code"),
            "stage": stage.get("name") if isinstance(stage, dict) else stage,  # a list gives an object
            "resolution": raw.get("resolution"), "next_follow_up_at": raw.get("next_follow_up_at"),
            "assigned_to": raw.get("assigned_to"), "created_at": raw.get("created_at"), "custom_data": raw.get("custom_data") or {},
            "company": known(raw, "company_name"), "business": known(raw, "nature_of_business"),
            "introducer": next(filter(None, (known(raw, field) for field in settings.referrer_fields)), None)}


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        crm = CRM()
        config = crm.ask("GET", "leads/config")
        print("Key works. It may:", ", ".join(config.get("capabilities") or ["(nothing listed)"]))
        for service in config.get("services") or []:
            print(f"  service {service['id']}: read={service.get('read')} write={service.get('write')}")
        leads = crm.newest_first()
        print(f"{len(leads)} leads. The newest 20:")
        seen = set()
        for listed in leads[:20]:
            lead = crm.lead(listed["id"])
            seen.add(lead["resolution"])
            digits = re.sub(r"\D", "", lead["phone"] or "")
            print(f"  {crm.standing(lead):<8} {lead['name'] or '(no name)'}, phone ending {digits[-4:] or 'none'}, "
                  f"{lead['product']}, {lead['stage']}, resolution {lead['resolution'] or 'none'}, id {lead['id']}")
    except CRMError as error:
        print(f"NOT WORKING: {error}")
        return 1
    print("Resolutions on these leads:", ", ".join(sorted(seen - {None, ""})) or "none")
    unknown = seen - {None, ""} - set(settings.resolutions)
    if unknown:
        print("Not in CRM_RESOLUTIONS in .env:", ", ".join(sorted(unknown)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
