"""The API that the CRM uses. It starts the calls and says how they are going. How to use it: docs/api.md

    python -m crm.service      then send requests to http://127.0.0.1:8000

A call from here takes the same steps as "python main.py --all" or "--crm": the same checks, the same rules on who may be
called, the same agent. Every CRM user has a run and a state of their own. All of them share one phone line and take
turns, call by call. Only who knows AGENT_KEY can use it.
"""
import asyncio
import logging
import secrets
import sys
from contextlib import asynccontextmanager

import httpx
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request
from pydantic import BaseModel, Field

import workflow
from config import normalise_phone, settings
from crm.fetch import CRM, CRMError
from crm.update import OUTCOMES
from phone.caller import blocked_numbers, why_not

log = logging.getLogger(__name__)
MIN_KEY = 32


def not_ready() -> str:
    return "" if len(settings.agent_key) >= MIN_KEY else f"AGENT_KEY in .env needs at least {MIN_KEY} characters"


def knows_the_key(request: Request) -> None:
    given = request.headers.get("authorization", "")
    if not_ready() or not secrets.compare_digest(given.encode(), f"Bearer {settings.agent_key}".encode()):
        raise HTTPException(401, "Wrong or missing key.")


class Office:
    """Everybody who starts calls. The lock lets them in one by one, in the order they came."""

    def __init__(self):
        self.line, self.queue, self.desks = asyncio.Lock(), [], {}

    def desk(self, user: str) -> "Desk":
        return self.desks.get(user) or Desk(self, user)


class Desk(workflow.Terminal):
    """What one CRM user runs now, or ran last: one call, or a run through leads that are waiting."""

    def __init__(self, office: Office, user: str):
        super().__init__()
        self.office, self.user = office, user
        self.task: asyncio.Task | None = None
        self.run: dict | None = None
        self.clear()

    def clear(self, lead_id: str = "", name: str = "") -> None:
        self.lead_id, self.name, self.step, self.problem = lead_id, name, "", ""
        self.phone_call = self.result = None

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    @property
    def ahead(self) -> int:
        """How many calls of others come first."""
        return self.office.queue.index(self) + 1 if self in self.office.queue else 0

    @asynccontextmanager
    async def turn(self):
        self.office.queue.append(self)
        try:
            await self.office.line.acquire()
        finally:
            self.office.queue.remove(self)
        try:
            yield
        finally:
            self.office.line.release()

    # ---- what workflow.py tells the person who started the calls ----

    def say(self, text: str) -> None:
        self.step = text.strip()
        self.remember(self.step)

    async def agrees(self, reminder: str = "") -> bool:
        return True  # "agreed" came with the request

    async def agrees_to_all(self, leads: list[dict], left_out: dict[str, int]) -> bool:
        self.run |= {"total": len(leads), "left_out": left_out}
        return bool(leads)

    async def who_registered(self, leads: list[dict], left_out: dict[str, int], reminder: str) -> list[dict]:
        self.run["total"] += len(leads)
        self.run["left_out"] = {reason: self.run["left_out"].get(reason, 0) + left_out.get(reason, 0) for reason in {**self.run["left_out"], **left_out}}
        return leads  # the CRM user chose them

    def next(self, lead: dict) -> None:
        self.clear(lead["id"], lead["name"] or "")

    def ringing(self, phone_call) -> None:
        self.phone_call = phone_call

    def over(self) -> None:
        self.run["called"] += self.result is not None
        self.run["calls"].append({"lead_id": self.lead_id, "name": self.name, "problem": self.problem, "result": self.outcome()})

    # ---- what the CRM asks for ----

    def start(self, work) -> None:
        """Nothing is awaited in here, so two clicks cannot start two calls."""
        if self.busy:
            raise HTTPException(409, "A call is already running.")
        self.stopping = False
        self.office.desks[self.user] = self
        self.task = asyncio.create_task(self._guard(work))

    def start_one(self, lead_id: str) -> None:
        self.start(self._one)
        self.run = None
        self.clear(lead_id)

    def start_all(self, most: int | None, chosen: list[str] | None, reminder: bool = False) -> None:
        self.start(lambda: self._all(chosen, reminder))
        self.run = {"most": most, "total": 0, "called": 0, "left_out": {}, "calls": [], "ended": ""}
        self.clear()

    async def _guard(self, work) -> None:
        try:
            await work()
        except (CRMError, httpx.HTTPError) as error:
            self.problem = str(error) or type(error).__name__
        except Exception as error:  # the CRM must show it, and the next call must be possible
            log.exception("the call failed")
            self.problem = f"Unexpected problem: {type(error).__name__}. Details are in the program's window."
        if self.run and not self.run["ended"]:
            self.run["ended"] = f"Stopped: {self.problem}"

    async def _one(self) -> None:
        async with self.turn():
            if self.stopping:
                self.problem = "Stopped before the call."
                return
            crm = CRM()
            if self.user and (await asyncio.to_thread(crm.lead, self.lead_id))["assigned_to"] != self.user:
                self.problem = "This lead is assigned to somebody else."
                return
            lead = await asyncio.to_thread(lambda: crm.remember(crm.chosen_lead(self.lead_id)))
            self.name, phone = lead["name"] or "", normalise_phone(lead["phone"])
            reasons = why_not(phone)
            if reasons:
                self.problem = "; ".join(reasons)
            elif await workflow.call(phone, crm, lead, False, self) != 0:
                self.problem = self.problem or "The call did not start."

    async def _all(self, chosen: list[str] | None, reminder: bool) -> None:
        self.run["ended"] = await (workflow.remind(CRM(), self, chosen) if reminder else workflow.call_all(CRM(), self, self.run["most"], chosen))

    def stage(self) -> str:
        if not self.task:
            return "idle"
        if self.busy:
            if self.ahead:
                return "waiting"
            if not self.phone_call:
                return "preparing"
            if self.phone_call.done.is_set():
                return "saving"
            return "talking" if self.phone_call.streaming else "ringing"
        return "failed" if self.problem and not (self.run and self.run["called"]) else "finished"

    def outcome(self) -> dict | None:
        r = self.result
        return r and {
            "outcome": OUTCOMES.get(r["outcome"], r["outcome"]), "interest": r["interest"], "summary": r["summary"],
            "resolution": r.get("resolution"), "follow_up_at": r["follow_up_at"], "email": r["email"],
            "email_confirmed": r["email_confirmed"], "seconds": round(r["seconds"]), "saved": r["saved"]}

    def state(self) -> dict:
        answered = self.phone_call and self.phone_call.streaming
        talk = list(self.phone_call.agent.transcript) if answered else []
        return {"stage": self.stage(), "ahead": self.ahead, "lead_id": self.lead_id, "name": self.name, "step": self.step, "problem": self.problem,
                "talk": [{"speaker": turn["speaker"], "text": turn["text"]} for turn in talk], "result": self.outcome(),
                "run": self.run and {**self.run, "stopping": self.busy and self.stopping}}


def who_is_waiting() -> dict:
    leads, left_out = CRM().waiting(workflow.may_ring(), blocked_numbers())
    return {"waiting": [{"lead_id": lead["id"], "name": lead["name"], "company": lead["company"], "standing": lead["standing"],
                         "follow_up_at": lead["next_follow_up_at"]} for lead in leads], "left_out": left_out}


class Who(BaseModel):
    user: str = Field("", max_length=100)  # the id of the CRM user who pressed the button


class One(Who):
    lead_id: str = Field(min_length=1)
    agreed: bool = False


class Everyone(Who):
    agreed: bool = False
    lead_ids: list[str] | None = Field(None, min_length=1, max_length=500)
    most: int | None = Field(None, ge=1)


class Registered(Who):
    agreed: bool = False
    lead_ids: list[str] = Field(min_length=1, max_length=500)


def make_app() -> FastAPI:
    office = Office()

    @asynccontextmanager
    async def life(app: FastAPI):
        yield
        busy = [desk for desk in office.desks.values() if desk.busy]
        for desk in busy:
            desk.stopping = True
        if busy:
            print("A call is still running. Its result is saved before the program stops...")
            await asyncio.gather(*(desk.task for desk in busy), return_exceptions=True)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=life, dependencies=[Depends(knows_the_key)])

    def need(agreed: bool) -> None:
        if not agreed:
            raise HTTPException(400, "Confirm with \"agreed\": true that the people agreed to an AI call that is transcribed.")

    @app.get("/api/leads")
    async def leads():
        try:
            return await asyncio.to_thread(who_is_waiting)
        except CRMError as error:
            raise HTTPException(502, f"The CRM did not answer: {error}")

    @app.post("/api/run")
    async def run_all(body: Everyone):
        need(body.agreed)
        if body.user and not body.lead_ids:
            raise HTTPException(422, "Send the leads that this user chose as \"lead_ids\".")
        office.desk(body.user).start_all(body.most, body.lead_ids)
        return {"ok": True}

    @app.post("/api/remind")
    async def remind(body: Registered):
        need(body.agreed)
        office.desk(body.user).start_all(None, body.lead_ids, reminder=True)
        return {"ok": True}

    @app.post("/api/stop")
    async def stop(body: Who | None = None):
        desk = office.desk(body.user if body else "")
        if not (desk.busy and (desk.run or desk.ahead)):
            raise HTTPException(409, "No run is going on.")
        desk.stopping = True
        return {"ok": True}

    @app.post("/api/call")
    async def call(body: One):
        need(body.agreed)
        office.desk(body.user).start_one(body.lead_id)
        return {"ok": True}

    @app.post("/api/end")
    async def end(body: Who | None = None):
        desk = office.desk(body.user if body else "")
        if desk.stage() != "talking":
            raise HTTPException(409, "Nobody is on the phone.")
        await desk.phone_call.end()
        return {"ok": True}

    @app.get("/api/state")
    async def state(user: str = ""):
        return office.desk(user).state()

    return app


def run() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    if not_ready():
        print(f"The service cannot start: {not_ready()}")
        return 1
    workflow.stay_awake()
    who = "EVERY CRM LEAD, except DND" if settings.call_all_leads else "only the numbers in LIVE_ALLOWED_NUMBERS"
    print(f"Waiting for the CRM at http://{settings.agent_host}:{settings.agent_port}. It may call {who}. Ctrl+C stops it.")
    uvicorn.run(make_app(), host=settings.agent_host, port=settings.agent_port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
