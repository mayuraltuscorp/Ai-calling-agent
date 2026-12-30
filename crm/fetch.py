"""Reads leads from the company CRM (Marketplace Leads API) and decides who is called next. Changes nothing.

    python -m crm.fetch      check the API key and list the newest leads and the resolutions in use

Order: fresh leads first, newest at the top. Then leads whose follow-up is due, the longest waiting first.
Everyone else is not called: marked DND, handled already, a follow-up later, or a meeting with a colleague.
"""
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

import httpx

from config import normalise_phone, settings
from crm.resolution import MEETING_NAME, STOP_NAME

PAGE = 100  # the API's maximum
DO_NOT_CALL = "DO NOT CALL"
CALL_MARK = "[ref call-"  # in every note this agent writes
MAX_TRIES = 3  # calls without an answer, then the lead is left to a person
CALL_NOW = ("fresh", "due")
LEFT_OUT = {"blocked": "do not call", "later": "follow-up is later", "handled": "handled already",
            "meeting": "has a meeting with a colleague"}
_PARTS = re.compile(r"\b(Business|Problem|Budget|Decision maker|Timeline|Other|Call back on|Colleague to answer|Email|To do|Resolution)\b:? ")
_NOTHING = re.compile(r"^\s*(unclear|unknown|none|not )|shastra|\bBSSO?\b|\bPSO?\b|orientation", re.I)  # or our own program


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

    def notes(self, lead_id: str) -> list[str]:
        return [item.get("note") or "" for item in self.activities(lead_id)]

    def activities(self, lead_id: str) -> list[dict]:
        return self.ask("GET", f"{path(lead_id)}/notes").get("activities") or []

    def remember(self, lead: dict) -> dict:
        """The lead with what this agent's own notes say: the last talk, and how often nobody answered since.
        Notes of other people are not used; they may hold things that a customer should not hear."""
        ours = sorted((a for a in self.activities(lead["id"]) if CALL_MARK in (a.get("note") or "")),
                      key=lambda a: moment(a.get("created_at")), reverse=True)
        tries = next((i for i, a in enumerate(ours) if "call: Not answered" not in a["note"]), len(ours))
        for item in ours:
            pieces = _PARTS.split(re.split(r" Resolution | \[ref ", item["note"])[0])
            told = {k.lower(): v.strip(" .") for k, v in zip(pieces[1::2], pieces[2::2]) if k in ("Business", "Problem")}
            told = {k: v[:200] for k, v in told.items() if v and not _NOTHING.search(v)}
            if told:
                day = moment(item.get("created_at")).astimezone(timezone(timedelta(hours=5, minutes=30)))
                return {**lead, "tries": tries, "last_call": {"date": f"{day.day} {day:%B}", **told}}
        return {**lead, "tries": tries, "last_call": None}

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

    def waiting(self, phones: list[str] | None, blocked: set[str] = frozenset()) -> tuple[list[dict], dict[str, int]]:
        """Everyone to call now, in order, and how many are left out for which reason.
        phones limits the choice to these numbers; None allows every lead."""
        listed, left_out = [], Counter()
        for lead in self.newest_first():
            phone = normalise_phone(lead["phone"])
            if phone and (phones is None or phone in phones):
                listed.append(lead)
            else:
                left_out["not in LIVE_ALLOWED_NUMBERS" if phone else "no Indian mobile number"] += 1
        with ThreadPoolExecutor(4) as pool:
            leads = list(pool.map(lambda lead: self.current(lead["id"]), listed))
        # One person can be on several leads: a "do not call" on one counts for all, and nobody is called twice.
        stop = set(blocked) | {normalise_phone(lead["phone"]) for lead in leads if lead["standing"] == "blocked"}
        fresh, due, taken = [], [], set()
        for lead in leads:
            phone, standing = normalise_phone(lead["phone"]), lead["standing"]
            if phone in stop:
                left_out[LEFT_OUT["blocked"]] += 1
            elif standing not in CALL_NOW:
                left_out[LEFT_OUT[standing]] += 1
            elif phone in taken:
                left_out["same phone as another lead"] += 1
            else:
                taken.add(phone)
                (fresh if standing == "fresh" else due).append(lead)
        return fresh + sorted(due, key=lambda lead: moment(lead["next_follow_up_at"])), dict(left_out)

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


def to_lead(raw: dict) -> dict:
    product, stage = raw.get("product") or {}, raw.get("stage")
    return {"id": raw["id"], "name": " ".join(filter(None, (raw.get("first_name"), raw.get("last_name")))),
            "phone": raw.get("phone"), "email": raw.get("email"), "product": product.get("name") or product.get("code"),
            "stage": stage.get("name") if isinstance(stage, dict) else stage,  # a list gives an object
            "resolution": raw.get("resolution"), "next_follow_up_at": raw.get("next_follow_up_at"),
            "created_at": raw.get("created_at"), "custom_data": raw.get("custom_data") or {},
            "company": (raw.get("custom_data") or {}).get("company_name")}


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
