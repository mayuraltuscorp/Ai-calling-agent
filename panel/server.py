"""A private web page to start calls from. One person signs in, sees who is next, presses Call and reads the result.

    python -m panel.server      then open the address it prints

A call from here takes the same steps as "python main.py --crm": the same checks, the same limits on who may be called,
the same agent. Who may sign in is PANEL_EMAIL and PANEL_PASSWORD in .env.
The page listens on this computer only. On a server, a web server with https goes in front of it.
"""
import asyncio
import logging
import secrets
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import uvicorn
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

import main
from config import normalise_phone, settings
from crm.fetch import CRM, CRMError, moment
from crm.update import OUTCOMES
from phone.caller import blocked_numbers, why_not

log = logging.getLogger(__name__)
PAGE = Path(__file__).with_name("page.html")
COOKIE = "panel"
SIGNED_IN_SECONDS = 12 * 3600
MAX_WRONG, WRONG_WAIT = 5, 60  # after five wrong passwords nobody can try for a minute
MIN_PASSWORD = 12
ORDER = ("fresh", "due", "later", "handled")


# ---- who may use the page ----

class Door:
    """Signs in one person. Signing in is forgotten when the program stops."""

    def __init__(self):
        self.sessions: dict[str, float] = {}
        self.wrong, self.closed_until = 0, 0.0

    def sign_in(self, email: str, password: str) -> str:
        if time.monotonic() < self.closed_until:
            raise HTTPException(429, "Too many wrong tries. Wait a minute.")
        right = [secrets.compare_digest(typed.encode(), real.encode()) for typed, real in (
            (email.strip().lower(), settings.panel_email.strip().lower()), (password, settings.panel_password))]
        if not all(right) or not_ready():
            self.wrong += 1
            if self.wrong >= MAX_WRONG:
                self.wrong, self.closed_until = 0, time.monotonic() + WRONG_WAIT
            raise HTTPException(401, "Wrong email or password.")
        self.wrong = 0
        token = secrets.token_urlsafe(32)
        self.sessions = {t: end for t, end in self.sessions.items() if end > time.monotonic()}
        self.sessions[token] = time.monotonic() + SIGNED_IN_SECONDS
        return token

    def knows(self, token: str | None) -> bool:
        return self.sessions.get(token or "", 0) > time.monotonic()


def not_ready() -> list[str]:
    reasons = []
    if "@" not in settings.panel_email:
        reasons.append("PANEL_EMAIL is missing in .env")
    if len(settings.panel_password) < MIN_PASSWORD:
        reasons.append(f"PANEL_PASSWORD in .env needs at least {MIN_PASSWORD} characters")
    return reasons


# ---- the call ----

class Desk(main.Terminal):
    """The one call that is running, or the last one."""

    def __init__(self):
        self.task: asyncio.Task | None = None
        self.clear("")

    def clear(self, name: str) -> None:
        self.name, self.steps, self.phone_call, self.result, self.problem = name, [], None, None, ""

    @property
    def busy(self) -> bool:
        return self.task is not None and not self.task.done()

    # What main.call tells the person who started it. The agreement was given on the page.
    def say(self, text: str) -> None:
        self.steps.append(text.strip())

    async def agrees(self) -> bool:
        return True

    def ringing(self, phone_call) -> None:
        self.phone_call = phone_call

    def finished(self, result: dict) -> None:
        self.result = result

    def start(self, name: str, prepare) -> None:
        """prepare() finds the phone and the lead. Nothing is awaited before this, so two clicks cannot start two calls."""
        if self.busy:
            raise HTTPException(409, "A call is already running.")
        self.clear(name)
        self.task = asyncio.create_task(self._run(prepare))

    async def _run(self, prepare) -> None:
        try:
            phone, crm, lead = await asyncio.to_thread(prepare)
            if lead:
                self.name = lead["name"] or self.name
            reasons = why_not(phone)
            if reasons:
                self.problem = "; ".join(reasons)
            elif await main.call(phone, crm, lead, False, desk=self) != 0:
                self.problem = "\n".join(s for s in self.steps if "NOT READY" in s or s.startswith("Not called")) or "The call did not start."
        except (CRMError, httpx.HTTPError) as error:
            self.problem = str(error) or type(error).__name__
        except Exception as error:  # the page must say so, and the next call must be possible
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
        state = {"stage": self.stage(), "name": self.name, "step": self.steps[-1] if self.steps else "", "problem": self.problem,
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


def leads_to_call() -> list[dict]:
    """Every lead that may be called, in the order in which "python main.py --crm" would take them."""
    crm, blocked, found = CRM(), blocked_numbers(), []
    for listed in crm.newest_first():
        phone = normalise_phone(listed["phone"])
        if phone in settings.allowed_numbers and phone not in blocked:
            lead = crm.lead(listed["id"])
            standing = crm.standing(lead)
            if standing in ORDER:
                found.append({"id": lead["id"], "name": lead["name"] or "(no name)", "company": lead["company"], "ending": phone[-4:],
                              "product": lead["product"], "standing": standing, "resolution": lead["resolution"],
                              "follow_up_at": lead["next_follow_up_at"]})
    return sorted(found, key=lambda lead: (ORDER.index(lead["standing"]),
                                           moment(lead["follow_up_at"]) if lead["standing"] == "due" else moment(None)))


# ---- the page ----

class SignIn(BaseModel):
    email: str
    password: str


class Start(BaseModel):
    lead_id: str | None = None
    ending: str | None = None  # a test call to one of the allowed phones, without a lead
    agreed: bool = False


def make_app() -> FastAPI:
    door, desk = Door(), Desk()

    @asynccontextmanager
    async def life(app: FastAPI):
        yield
        if desk.busy:
            print("A call is still running. Its result is saved before the program stops...")
            await asyncio.gather(desk.task, return_exceptions=True)

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=life)
    app.state.desk = desk

    @app.middleware("http")
    async def same_site(request: Request, forward):
        origin = request.headers.get("origin")
        if request.method != "GET" and origin and urlsplit(origin).netloc != request.headers.get("host"):
            return Response("Not from this page", 403)
        response = await forward(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    def signed_in(request: Request) -> None:
        if not door.knows(request.cookies.get(COOKIE)):
            raise HTTPException(401, "Please sign in.")

    private = [Depends(signed_in)]

    @app.get("/")
    async def page():
        nonce = secrets.token_urlsafe(16)
        return HTMLResponse(PAGE.read_text(encoding="utf-8").replace("{{nonce}}", nonce), headers={"Content-Security-Policy":
            f"default-src 'none'; connect-src 'self'; script-src 'nonce-{nonce}'; style-src 'nonce-{nonce}'; "
            "form-action 'none'; base-uri 'none'; frame-ancestors 'none'"})

    @app.post("/api/sign-in")
    async def sign_in(body: SignIn, request: Request, response: Response):
        secure = "https" in (request.url.scheme, request.headers.get("x-forwarded-proto"))
        response.set_cookie(COOKIE, door.sign_in(body.email, body.password), max_age=SIGNED_IN_SECONDS, httponly=True,
                            samesite="strict", secure=secure)
        return {"ok": True}

    @app.post("/api/sign-out")
    async def sign_out(request: Request, response: Response):
        door.sessions.pop(request.cookies.get(COOKIE) or "", None)
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get("/api/state", dependencies=private)
    async def state():
        return {**desk.state(), "email": settings.panel_email, "test_phones": [n[-4:] for n in settings.allowed_numbers]}

    @app.get("/api/leads", dependencies=private)
    async def leads():
        try:
            return {"leads": await asyncio.to_thread(leads_to_call), "lists": settings.crm_service or "none"}
        except (CRMError, httpx.HTTPError) as error:
            raise HTTPException(502, f"The CRM did not answer: {error or type(error).__name__}")

    @app.post("/api/call", dependencies=private)
    async def call(body: Start):
        if not body.agreed:
            raise HTTPException(400, "Confirm that the owner of the phone agreed to this call.")

        def of_lead():
            crm = CRM()
            lead = crm.remember(crm.chosen_lead(body.lead_id))
            return normalise_phone(lead["phone"]), crm, lead

        def of_phone():
            return next((n for n in settings.allowed_numbers if n[-4:] == body.ending), None), None, None

        desk.start("" if body.lead_id else f"Test call to …{body.ending}", of_lead if body.lead_id else of_phone)
        return {"ok": True}

    @app.post("/api/end", dependencies=private)
    async def end():
        if desk.stage() != "talking":
            raise HTTPException(409, "Nobody is on the phone.")
        await desk.phone_call.end()
        return {"ok": True}

    return app


def run() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    reasons = not_ready()
    if reasons:
        print("The page cannot start: " + "; ".join(reasons))
        return 1
    print(f"Open http://127.0.0.1:{settings.panel_port} and sign in as {settings.panel_email}. Ctrl+C stops the page.")
    uvicorn.run(make_app(), host="127.0.0.1", port=settings.panel_port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
