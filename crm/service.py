"""The CRM's "Call with AI" button talks to this. It starts one call at a time and says how the call is going.

    python -m crm.service      then the CRM's server sends its requests to http://127.0.0.1:8000

A call from here takes the same steps as "python main.py --crm": the same checks, the same limits on who may be called,
the same agent. Only the CRM's server knows AGENT_KEY, so only it can start a call; who may press the button is
decided in the CRM. This listens on the computer itself only, so the CRM has to run on the same server.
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

import main
from config import normalise_phone, settings
from crm.fetch import CRM, CRMError
from crm.update import OUTCOMES
from phone.caller import why_not

log = logging.getLogger(__name__)
MIN_KEY = 32


def not_ready() -> str:
    return "" if len(settings.agent_key) >= MIN_KEY else f"AGENT_KEY in .env needs at least {MIN_KEY} characters"


def knows_the_key(request: Request) -> None:
    given = request.headers.get("authorization", "")
    if not_ready() or not secrets.compare_digest(given.encode(), f"Bearer {settings.agent_key}".encode()):
        raise HTTPException(401, "Wrong or missing key.")


class Desk(main.Terminal):
    """The one call that is running, or the last one."""

    def __init__(self):
        self.task: asyncio.Task | None = None
        self.clear("")

    def clear(self, lead_id: str) -> None:
        self.lead_id, self.name, self.steps, self.phone_call, self.result, self.problem = lead_id, "", [], None, None, ""

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    # What main.call tells the person who started it. The agreement was given in the CRM.
    def say(self, text: str) -> None:
        self.steps.append(text.strip())

    async def agrees(self) -> bool:
        return True

    def ringing(self, phone_call) -> None:
        self.phone_call = phone_call

    def finished(self, result: dict) -> None:
        self.result = result

    def start(self, lead_id: str) -> None:
        """Nothing is awaited in here, so two clicks cannot start two calls."""
        if self.busy:
            raise HTTPException(409, "A call is already running.")
        self.clear(lead_id)
        self.task = asyncio.create_task(self._run())

    def fetch(self) -> tuple[CRM, dict]:
        crm = CRM()
        return crm, crm.remember(crm.chosen_lead(self.lead_id))

    async def _run(self) -> None:
        try:
            crm, lead = await asyncio.to_thread(self.fetch)
            self.name, phone = lead["name"] or "", normalise_phone(lead["phone"])
            reasons = why_not(phone)
            if reasons:
                self.problem = "; ".join(reasons)
            elif await main.call(phone, crm, lead, False, desk=self) != 0:
                self.problem = "\n".join(s for s in self.steps if "NOT READY" in s or s.startswith("Not called")) or "The call did not start."
        except (CRMError, httpx.HTTPError) as error:
            self.problem = str(error) or type(error).__name__
        except Exception as error:  # the CRM must show it, and the next call must be possible
            log.exception("the call failed")
            self.problem = f"Unexpected problem: {type(error).__name__}. Details are in the program's window."

    def stage(self) -> str:
        if not self.task:
            return "idle"
        if self.busy:
            if not self.phone_call:
                return "preparing"
            if self.phone_call.done.is_set():
                return "saving"
            return "talking" if self.phone_call.streaming else "ringing"
        return "finished" if self.result else "failed"

    def state(self) -> dict:
        agent = self.phone_call.agent if self.phone_call else None
        answered = self.phone_call.streaming if self.phone_call else False
        state = {"lead_id": self.lead_id, "stage": self.stage(), "name": self.name, "step": self.steps[-1] if self.steps else "", "problem": self.problem,
                 "talk": [{"speaker": t["speaker"], "text": t["text"]} for t in list(agent.transcript)] if answered else []}
        if self.result:
            r = self.result
            waits = [t["hear"] + t["think"] + t["voice"] for t in r["timings"]]
            state["result"] = {
                "outcome": OUTCOMES.get(r["outcome"], r["outcome"]), "interest": r["interest"], "summary": r["summary"],
                "resolution": r.get("resolution"), "follow_up_at": r["follow_up_at"], "email": r["email"], "email_confirmed": r["email_confirmed"],
                "seconds": round(r["seconds"]), "faults": r["faults"], "saved": r["saved"],
                "silence": f"{sum(waits) / len(waits):.1f}s on average, {max(waits):.1f}s at most" if waits else ""}
        return state


class Start(BaseModel):
    lead_id: str = Field(min_length=1)
    agreed: bool = False


def make_app() -> FastAPI:
    desk = Desk()

    @asynccontextmanager
    async def life(app: FastAPI):
        yield
        if desk.busy:
            print("A call is still running. Its result is saved before the program stops...")
            await asyncio.gather(desk.task, return_exceptions=True)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=life, dependencies=[Depends(knows_the_key)])

    @app.get("/api/state")
    async def state():
        return desk.state()

    @app.post("/api/call")
    async def call(body: Start):
        if not body.agreed:
            raise HTTPException(400, "Confirm that the owner of the phone agreed to this call.")
        desk.start(body.lead_id)
        return {"ok": True}

    @app.post("/api/end")
    async def end():
        if desk.stage() != "talking":
            raise HTTPException(409, "Nobody is on the phone.")
        await desk.phone_call.end()
        return {"ok": True}

    return app


def run() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    if not_ready():
        print(f"The service cannot start: {not_ready()}")
        return 1
    print(f"Waiting for the CRM at http://127.0.0.1:{settings.agent_port}. Ctrl+C stops it.")
    uvicorn.run(make_app(), host="127.0.0.1", port=settings.agent_port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
