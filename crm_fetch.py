"""Reads leads from the company CRM (Marketplace Leads API). Changes nothing.

    python crm_fetch.py      check the API key and list the leads it can read
"""
import re
from urllib.parse import quote

import httpx

from config import normalise_phone, settings

PAGE = 100  # the API's maximum
DO_NOT_CALL = "DO NOT CALL"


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
        return [item.get("note") or "" for item in self.ask("GET", f"{path(lead_id)}/notes").get("activities") or []]

    def lead_for(self, phone: str) -> dict:
        """The one lead with this phone number, unless they asked not to be called."""
        mine = [lead for lead in self.leads() if normalise_phone(lead["phone"]) == phone]
        if len(mine) != 1:
            raise CRMError(f"{len(mine)} CRM leads have the number ending {phone[-4:]}; exactly one is needed")
        if any(note.startswith(DO_NOT_CALL) for note in self.notes(mine[0]["id"])):
            raise CRMError("this lead asked not to be called again")
        return self.lead(mine[0]["id"])


def path(lead_id: str) -> str:
    return f"leads/{quote(lead_id, safe='')}"


def to_lead(raw: dict) -> dict:
    product, stage = raw.get("product") or {}, raw.get("stage")
    return {"id": raw["id"], "name": " ".join(filter(None, (raw.get("first_name"), raw.get("last_name")))),
            "phone": raw.get("phone"), "product": product.get("name") or product.get("code"),
            "stage": stage.get("name") if isinstance(stage, dict) else stage,  # a list gives an object
            "resolution": raw.get("resolution"), "custom_data": raw.get("custom_data") or {}}


def main() -> int:
    try:
        crm = CRM()
        config = crm.ask("GET", "leads/config")
        print("Key works. It may:", ", ".join(config.get("capabilities") or ["(nothing listed)"]))
        for service in config.get("services") or []:
            print(f"  service {service['id']}: read={service.get('read')} write={service.get('write')}")
        leads = crm.leads()
    except CRMError as error:
        print(f"NOT WORKING: {error}")
        return 1
    print(f"{len(leads)} leads. The first 20:")
    for lead in leads[:20]:
        digits = re.sub(r"\D", "", lead["phone"] or "")
        print(f"  {lead['name'] or '(no name)'}, phone ending {digits[-4:] or 'none'}, {lead['product']}, {lead['stage']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
