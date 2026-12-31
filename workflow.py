"""How calls are run: check the services, ring, talk, save the result, update the lead.

call()      one phone call from start to end
call_all()  every lead that is waiting, one after another
remind()    everybody who registered for the orientation of today or tomorrow
watch()     waits for somebody to ask for a call in the CRM
finish()    saves the result on this computer first, then in the CRM

main.py starts these from the command line, and crm/service.py starts them for the CRM.
"""
import asyncio
import json
import re
import sys
import time
from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime, timedelta

import httpx

from brain.agent import IST, NEXT, PROGRAMS, Agent, ModelError, Models, reminder_of
from config import CALLS, normalise_phone, settings
from crm.fetch import BROKE_OFF, CALL_NOW, MAX_TRIES, CRM, CRMError, moment, wished
from crm.update import Refused, send, show, unsent
from phone.caller import NotCalled, PhoneCall, Plivo, block_number, blocked_numbers, public_address, server, tunnel_program, why_not
from phone.conversation import sentences
from phone.speech import Speech, SpeechError


def by_reference(lead: dict) -> str:
    return f", reference from {lead['introducer']}" if lead.get("introducer") else ""


class Terminal:
    """Where the person who starts the calls sits. The CRM has its own version in crm/service.py."""

    def __init__(self):
        self.agreed = self.stopping = False  # agreed: asked once for the whole list. stopping: no call after this one
        self.problem, self.result = "", None  # of the call that runs now, or the last one
        self.user = ""  # the CRM user who started the calls. Empty: nobody in particular

    def turn(self):
        """Held while the phone line is used. In the terminal nobody else waits for it."""
        return nullcontext()

    def say(self, text: str) -> None:
        print(text)
        self.remember(text)

    def remember(self, text: str) -> None:
        if "NOT READY" in text or text.startswith("Not called"):
            self.problem = f"{self.problem}\n{text}".strip()

    async def agrees(self, reminder: str = "") -> bool:
        registered = f"Did this person register for the {reminder}, or agree to come? And does" if reminder else "Does"
        return self.agreed or await self.ask(f"{registered} the owner of this phone agree to an AI call that is transcribed? Type yes: ")

    async def ask(self, question: str) -> bool:
        return (await asyncio.to_thread(input, question)).strip().lower() == "yes"

    def show(self, leads: list[dict], left_out: dict[str, int], detail: str) -> None:
        for number, lead in enumerate(leads, 1):
            print(f"  {number}. {lead['name'] or '(no name)'}, phone ending {normalise_phone(lead['phone'])[-4:]}, {lead[detail] or 'no status'}{by_reference(lead)}")
        print("Not called now: " + (", ".join(f"{count} {reason}" for reason, count in left_out.items()) or "nobody"))

    async def who_registered(self, leads: list[dict], left_out: dict[str, int], reminder: str) -> list[dict]:
        """The stage "Pre BSSO" does not say who registered, so a person picks them."""
        self.show(leads, left_out, "resolution")
        if not leads:
            return []
        typed = (await asyncio.to_thread(input, f"Who registered for the {reminder}, or agreed to come, and agreed to an AI call that is transcribed?\n"
                                         "Type only their numbers, such as 1,3 or 1-5. Anything else calls nobody: ")).strip()
        picked = [range(int(first), int(last or first) + 1) for first, last in re.findall(r"(\d+)(?:\s*-\s*(\d+))?", typed)] if re.fullmatch(r"\d+(\s*[-,\s]\s*\d+)*", typed) else []
        return [lead for number, lead in enumerate(leads, 1) if any(number in numbers for numbers in picked)]

    async def agrees_to_all(self, leads: list[dict], left_out: dict[str, int]) -> bool:
        """Shows who will be called, and asks once for all of them."""
        self.show(leads, left_out, "standing")
        if not leads:
            return False
        return await self.ask(f"This rings {len(leads)} phones, one after another. Did all these people agree to an AI call "
                              "that is transcribed? Type yes: ")

    def next(self, lead: dict) -> None:
        self.problem, self.result = "", None
        print(f"\n==== {lead['name'] or lead['id']}{by_reference(lead)} ====")

    def ringing(self, phone_call: PhoneCall) -> None:
        pass

    def finished(self, result: dict) -> None:
        self.result = result

    def over(self) -> None:
        pass


async def check(speech: Speech, plivo: Plivo, phone: str | None, say=print) -> bool:
    """Tests everything a call needs, at the same time."""
    async def phone_line():
        return await plivo.account()

    async def voice():
        start = time.monotonic()
        heard = await speech.transcribe(await speech.speak("Hello, this is a test of the phone voice."))
        if not heard:
            raise SpeechError("the voice was not heard back")
        return f"spoke and heard it back in {time.monotonic() - start:.1f}s"

    async def reasoning():
        def state(name):
            models = Models()
            try:
                models.ask('Reply with only this JSON: {"action": "continue", "say": "ok"}', [{"role": "user", "content": "Hello"}], names=[name])
            except ModelError as error:
                return False, f"{name} NOT AVAILABLE ({str(error).split()[-1]})"
            few = models.left.isdigit() and int(models.left) < 10
            return not few, name + (f" {models.left} requests left today" if models.left else " ready") + (" - TOO FEW for a call" if few else "")

        names = Models().names
        states = await asyncio.gather(*(asyncio.to_thread(state, name) for name in names))
        text = "\n           ".join(line for _, line in states)
        if not any(ready for ready, _ in states):
            raise ModelError(f"no model has enough requests for a call\n           {text}")
        weak = names[1:] and not any(ready for ready, _ in states[:-1])
        if weak and settings.call_all_leads:
            raise ModelError(f"only the weakest model is left, and it is not used for real leads\n           {text}")
        return ("WEAK MODEL ONLY, the better ones are used up for now\n           " if weak else "") + text

    reasons = why_not(phone)
    if not settings.public_base_url and not tunnel_program():
        reasons.append("cloudflared is missing: winget install --id Cloudflare.cloudflared")
    say("Settings   " + ("NOT READY: " + "; ".join(reasons) if reasons else "ok"))
    tests = {"Plivo": phone_line, "Speech": voice, "Reasoning": reasoning}
    results = await asyncio.gather(*(test() for test in tests.values()), return_exceptions=True)
    for name, result in zip(tests, results):
        bad = isinstance(result, BaseException)
        say(f"{name:<10} {'NOT READY: ' if bad else 'ok, '}{result}")
    return not reasons and not any(isinstance(r, BaseException) for r in results)


def talk_text(result: dict) -> str:
    lines = [f"Outcome: {result['outcome']}, interest: {result['interest']}, {result['seconds']:.0f} seconds"]
    lines += [f"{'Agent' if t['speaker'] == 'agent' else 'You  '}: {t['text']}" for t in result["transcript"]]
    lines.append(f"\nSummary: {result['summary']}")
    if result["email"]:
        lines.append(f"Email: {result['email']}{'' if result['email_confirmed'] else ' (not confirmed)'}")
    waits = [t["hear"] + t["think"] + t["voice"] for t in result["timings"]]
    if waits:
        lines.append(f"Silence before a reply: average {sum(waits) / len(waits):.1f}s, longest {max(waits):.1f}s")
    lines += [f"Problem: {fault}" for fault in result["faults"]]
    return "\n".join(lines)


async def call(phone: str, crm: CRM | None, lead: dict | None, only_check: bool, desk: Terminal | None = None, reminder: str = "") -> int:
    """reminder: "ps_" or "bss_" for a reminder of that orientation instead of a sales call."""
    desk = desk or Terminal()
    speech, plivo = Speech(), Plivo()
    agent = Agent(lead, remind=reminder)
    phone_call = PhoneCall(agent, speech, plivo)
    try:
        if only_check:
            return 0 if await check(speech, plivo, phone, desk.say) else 1
        # The public address takes 10 to 40 seconds, so it is prepared while the checks run and you answer.
        async with server(phone_call.app):
            address = public_address(desk.say)
            opening = asyncio.create_task(address.__aenter__())
            try:
                if not await check(speech, plivo, phone, desk.say):
                    return 1
                desk.say(f"\nThis will ring the phone ending {phone[-4:]} and use Plivo credit.")
                if crm:
                    desk.say(f"Afterwards the CRM lead {lead['name'] or lead['id']} is updated: " + (
                        "a note." if reminder else "activity resolution, follow-up, fields and a note."))
                if not await desk.agrees(reminder_of(reminder) if reminder else ""):
                    return 1
                await asyncio.gather(*(speech.speak(piece) for piece in sentences(agent.opening)))  # ready to play
                if not opening.done():
                    desk.say("Waiting for the public address, usually 10 to 40 seconds...")
                base_url = await opening
                desk.say("Ringing...")
                desk.ringing(phone_call)
                await phone_call.run(phone, base_url)
            finally:
                if not opening.done():
                    opening.cancel()
                await asyncio.gather(opening, return_exceptions=True)
                if not opening.cancelled() and not opening.exception():
                    await address.__aexit__(None, None, None)
    except (NotCalled, httpx.HTTPError) as error:
        desk.say(f"Not called: {error or type(error).__name__}")
        return 1
    finally:
        await speech.close()
        await plivo.client.aclose()
    desk.finished(await asyncio.to_thread(finish, phone, crm, agent, phone_call, started_by=desk.user))
    return 0


def may_ring() -> list[str] | None:
    """The numbers that leads may be called on. None: all of them."""
    return None if settings.call_all_leads else settings.allowed_numbers


async def call_all(crm: CRM, desk: Terminal, most: int | None = None, chosen: list[str] | None = None) -> str:
    """Calls everyone who is waiting, one after another, and updates each lead. Returns why it ended. chosen: only these lead ids.
    One call that cannot start is passed over; after two in a row something general is wrong, and it stops."""
    async with desk.turn():  # else the result of a colleague's call that is being saved now could be sent twice
        held = await asyncio.to_thread(send_unsent, crm)
        leads, left_out = await asyncio.to_thread(crm.waiting, may_ring(), blocked_numbers(), chosen, desk.user)
    leads = [lead for lead in leads if lead["id"] not in held][:most]  # the CRM does not know yet that held were called
    if held:
        left_out["called, but the CRM has not taken the result"] = len(held)
    if not await desk.agrees_to_all(leads, left_out):
        return "Nothing was called." if leads else "Nobody is waiting for a call."
    return await ring(crm, desk, leads, lambda lead: lead["standing"] in CALL_NOW and desk.user in ("", lead["assigned_to"]))


async def remind(crm: CRM, desk: Terminal, chosen: list[str] | None = None) -> str:
    """Reminds everybody who registered for an orientation, on the day before or on the day itself. Returns why it ended.
    The dates come from facts.yaml. chosen: only these lead ids."""
    now, ended = datetime.now(IST), []
    coming = {program: when for program, when in NEXT.items() if when > now}
    for program in [p for p, when in coming.items() if (when.date() - now.date()).days <= 1]:
        short, reminder = PROGRAMS[program][0], reminder_of(program)
        async with desk.turn():
            leads, left_out = await asyncio.to_thread(crm.to_remind, short, reminder, may_ring(), blocked_numbers(), chosen, desk.user)
        leads = await desk.who_registered(leads, left_out, reminder)
        done = await ring(crm, desk, leads, lambda lead: lead["standing"] != "blocked" and desk.user in ("", lead["assigned_to"]), program) if leads else "Nobody was called."
        ended.append(f"{reminder}: {done}")
        if desk.stopping:
            break
    dates = ", ".join(map(reminder_of, coming)) or "no date is in facts.yaml"
    return " ".join(ended) or f"Nobody is reminded now, because reminders go out on the day before and on the day itself. Coming up: {dates}."


async def ring(crm: CRM, desk: Terminal, leads: list[dict], may: Callable[[dict], bool], reminder: str = "") -> str:
    """Calls these leads one after another. may: whether a lead may still be called, asked right before its phone rings."""
    desk.agreed, called, failed = True, 0, 0
    for listed in leads:
        async with desk.turn():
            reasons = why_not(normalise_phone(listed["phone"]))  # calling hours end, for example
            if desk.stopping or reasons:
                return f"Stopped after {called} of {len(leads)} calls: {'; '.join(reasons) or 'as asked'}."
            desk.next(listed)
            started = False
            try:
                lead = await asyncio.to_thread(crm.current, listed["id"])  # somebody may have changed it since
                if may(lead):
                    lead = await asyncio.to_thread(crm.remember, lead)
                    started = await call(normalise_phone(lead["phone"]), crm, lead, False, desk, reminder) == 0
                else:
                    desk.say("Not called: the lead was changed in the CRM meanwhile")
                    started = None
            except CRMError as error:
                desk.say(f"Not called: the CRM did not answer: {error}")
            desk.over()
        called += bool(started)
        failed = failed + 1 if started is False else 0
        if failed == 2:
            return f"Stopped after {called} of {len(leads)} calls, because two in a row could not start. {desk.problem}"
    return f"Done: {called} of {len(leads)} called."


async def watch(crm: CRM, desk: Terminal, every: float = 15) -> str:
    """Calls leads as somebody asks for it in the CRM, one after another, until Ctrl+C: a lead that is set to "Call now", and
    a lead whose follow-up time comes. The second way is for tests, so it needs LIVE_ALLOWED_NUMBERS: people use follow-ups for themselves too."""
    phones = may_ring() or []
    if not await desk.ask('Leads that you set to "Call now" in the CRM will ring' + (", and those with an allowed number when their follow-up time comes"
                          if phones else "") + ". Do this only for people who agreed to an AI call that is transcribed. Type yes to start: "):
        return "Nothing was called."
    desk.agreed, called, trouble = True, 0, ""
    await asyncio.to_thread(send_unsent, crm)
    passed = set()  # follow-ups that are over. Each one rings once at most, and never one that was due before the start
    for lead in await asyncio.to_thread(crm.due, phones) if phones else []:
        passed.add((lead["id"], lead["next_follow_up_at"]))
        print(f"{lead['name']} was due before the start and is not called. Set a new follow-up time to call them.")
    print("Watching the CRM. Ctrl+C stops.")
    while not desk.stopping:
        began = time.monotonic()
        try:
            wishes = await asyncio.to_thread(crm.wishes)
            come = await asyncio.to_thread(crm.due, phones) if phones else []
            wishes += [(lead, "") for lead in come if (lead["id"], lead["next_follow_up_at"]) not in passed]
            pause = max(every, 5 * (time.monotonic() - began))  # a long list is read less often
            for lead, field in wishes:
                if not desk.stopping:
                    if not field:
                        passed.add((lead["id"], lead["next_follow_up_at"]))
                    called += await grant(crm, lead, field, desk)
            trouble = ""
        except CRMError as error:  # tried again after the pause. Said once, not every 15 seconds
            pause = every
            if str(error) != trouble:
                print(f"The CRM did not answer as it should: {(trouble := str(error))}")
        pause += time.monotonic()
        while not desk.stopping and time.monotonic() < pause:
            await asyncio.sleep(min(0.5, every))
    return f"Stopped. {called} called."


async def grant(crm: CRM, lead: dict, field: str, desk: Terminal) -> bool:
    """One wish for a call. The field says "Calling" before the phone rings, so one wish never rings twice. Then "Done" or "Not called".
    field is empty for a lead whose follow-up time has come."""
    time_set = lead["next_follow_up_at"]
    lead = await asyncio.to_thread(lambda: crm.remember(crm.current(lead["id"])))
    if not (wished(lead, field) if field else (lead["standing"], lead["next_follow_up_at"]) == ("due", time_set)):
        return False  # somebody changed it while another call was running
    desk.next(lead)
    phone, started = normalise_phone(lead["phone"]), False
    problem = "This lead is marked do not call." if lead["standing"] == "blocked" else "; ".join(why_not(phone))
    if not problem:
        await asyncio.to_thread(show, crm, lead["id"], field, "Calling")
        started = await call(phone, crm, lead, False, desk) == 0
        problem = "" if started else desk.problem or "The call did not start."
    if problem:
        print(f"Not called: {problem}")
    await asyncio.to_thread(show, crm, lead["id"], field, "Done" if started else "Not called", problem)
    return started


def send_unsent(crm: CRM) -> set[str]:
    """Results of earlier calls that the CRM did not get. Returns the leads whose result it still does not take."""
    held = set()
    for file in unsent(CALLS):
        try:
            send(file, crm)
        except Refused:
            pass
        except (CRMError, ValueError):
            held.add(json.loads(file.read_text(encoding="utf-8"))["lead_id"])
    return held


HOURS_LATER = {"no_answer": 3, "callback": 3, "incomplete": 1, "meeting": 1}  # by outcome, if no time was agreed


def try_again(result: dict, lead: dict, now: datetime) -> None:
    """Nobody answered, or they were busy and named no time: three hours later. The call broke off: one hour later, but only once.
    Too late for today: the next morning."""
    if result["follow_up_at"] or result["outcome"] not in HOURS_LATER:
        return
    if moment(lead.get("next_follow_up_at")) > now:
        return  # a time that is already agreed stays
    tries = lead.get("tries") or 0
    if result["outcome"] == "no_answer" and tries + 1 >= MAX_TRIES:
        result["retry"] = f"Nobody answered {tries + 1} times: no more automatic tries."
        return
    why = f"{BROKE_OFF} " if result["outcome"] in ("incomplete", "meeting") else ""
    if why and lead.get("broke_off"):
        result["retry"] = f"{why}It is the second time in a row, so a colleague should call."
        return
    later = (now + timedelta(hours=HOURS_LATER[result["outcome"]])).replace(second=0, microsecond=0)
    if not settings.call_window_start <= later.hour < settings.call_window_end or later.date() != now.date():
        later = (now + timedelta(days=1)).replace(hour=min(settings.call_window_start + 1, 23), minute=0, second=0, microsecond=0)
    result["follow_up_at"] = later.isoformat()
    result["retry"] = f"{why}Try again on {later:%d %b at %H:%M}."


def finish(phone: str, crm: CRM | None, agent: Agent, phone_call: PhoneCall, practice: bool = False, started_by: str = "") -> dict:
    """Keep the result on this computer first, then update the CRM. "saved" says how that went."""
    if agent.outcome in ("opt_out", "wrong_number") and not practice:
        block_number(phone)
    now = datetime.now(IST)
    while (file := CALLS / f"{now:%Y-%m-%d-%H%M%S}.json").exists():
        now += timedelta(seconds=1)
    result = {"call_id": f"{'reminder' if agent.remind else 'call'}-{now:%Y%m%d-%H%M%S}", "called_at": now.isoformat(timespec="seconds"),
              **({"started_by": started_by} if started_by else {}), **({"practice": True} if practice else {}), **agent.result(), "seconds": phone_call.seconds, "timings": phone_call.timings}
    if crm:
        if not (phone_call.ended_here or agent.remind):  # who ends a call on purpose decides about the next one
            try_again(result, agent.lead, now)
        result["in_crm"] = False
    CALLS.mkdir(exist_ok=True)
    file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{talk_text(result)}\n\nSaved to {file}")
    if not crm:
        return {**result, "saved": "Not a CRM lead, so nothing was updated there."}
    try:
        result, done = send(file, crm, agent.models)
        saved = f"CRM updated: {', '.join(done) or 'nothing new'}"
        if not result["resolution"]:
            saved += f"\nActivity resolution not set: {result['resolution_reason']}"
    except (CRMError, ValueError) as error:
        saved = f"CRM NOT updated: {error}\nTry again with: python -m crm.update {file.relative_to(CALLS.parent)}"
    print(saved)
    return {**result, "saved": saved}


def stay_awake() -> bool:
    """Windows: no sleep while this program runs. A laptop that nobody touches during a call went to sleep and cut it off.
    Closing the lid still does that."""
    if sys.platform != "win32":
        return True
    import ctypes
    return ctypes.windll.kernel32.SetThreadExecutionState(0x80000003) != 0  # until the program ends: system and screen stay on
