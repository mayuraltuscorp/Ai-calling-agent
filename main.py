"""Altus voice agent.

    python main.py --chat     talk to the agent by typing; no phone, no cost
    python main.py --check    test every service without calling
    python main.py            call your own phone
    python main.py --crm      call the next CRM lead (fresh first), then update that lead

Add --gemini to any of these to test with Gemini only, so Groq's daily requests are kept for real calls.

    python main.py --crm --chat    practise the whole CRM flow by typing: fetch a lead, talk, update that lead

With --crm: --lead ID picks a lead yourself. --stand-in rings your own phone in place of the lead,
to practise with the dummy CRM; it needs CRM_IS_TEST=true in .env.

Add --to NUMBER when LIVE_ALLOWED_NUMBERS holds more than one number.
"""
import argparse
import asyncio
import json
import logging
import sys
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import httpx

from brain.agent import IST, Agent, ModelError, Models
from phone.caller import NotCalled, PhoneCall, Plivo, block_number, blocked_numbers, public_address, server, tunnel_program, why_not
from config import CALLS, normalise_phone, settings
from phone.conversation import sentences
from crm.fetch import MAX_TRIES, CRM, CRMError, moment
from crm.update import save_call
from phone.speech import Speech, SpeechError


def chat(crm: CRM | None = None, lead: dict | None = None) -> None:
    agent, began = Agent(lead), time.monotonic()
    print(f"Type what the caller says. Empty line to stop.\n\nAgent: {agent.opening}")
    while not agent.ended:
        text = input("You:   ").strip()
        if not text:
            break
        start = time.monotonic()
        answer = agent.reply(text)
        print(f"Agent: {answer or '(waits)'}   ({time.monotonic() - start:.1f}s, {agent.models.last or 'rules'})")
    if crm:
        if input(f"\nWrite this practice talk to the CRM lead {lead['name'] or lead['id']}? Type yes: ").strip().lower() == "yes":
            finish("", crm, agent, SimpleNamespace(seconds=time.monotonic() - began, timings=[]), stand_in=True)
        return
    result = agent.result()
    print(f"\nOutcome: {result['outcome']}, interest: {result['interest']}\n{result['summary']}")


class Terminal:
    """Where the person who starts a call sits. The CRM's button has its own version in crm/service.py."""

    def say(self, text: str) -> None:
        print(text)

    async def agrees(self) -> bool:
        typed = await asyncio.to_thread(
            input, "Does the owner of this phone agree to an AI call that is transcribed? Type yes: ")
        return typed.strip().lower() == "yes"

    def ringing(self, phone_call: PhoneCall) -> None:
        pass

    def finished(self, result: dict) -> None:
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


def report(result: dict) -> str:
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


async def call(phone: str, crm: CRM | None, lead: dict | None, only_check: bool, stand_in: bool = False,
               desk: Terminal | None = None) -> int:
    desk = desk or Terminal()
    speech, plivo = Speech(), Plivo()
    agent = Agent(lead)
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
                    desk.say(f"Afterwards the CRM lead {lead['name'] or lead['id']} is updated: activity resolution, "
                             "follow-up and a note.")
                if not await desk.agrees():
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
    desk.finished(await asyncio.to_thread(finish, phone, crm, agent, phone_call, stand_in))
    return 0


def try_again(result: dict, lead: dict, now: datetime) -> None:
    """Nobody answered, or they were busy and named no time: three hours later, or the next morning."""
    if result["follow_up_at"] or result["outcome"] not in ("no_answer", "callback"):
        return
    if moment(lead.get("next_follow_up_at")) > now:
        return  # a time that is already agreed stays
    tries = lead.get("tries") or 0
    if result["outcome"] == "no_answer" and tries + 1 >= MAX_TRIES:
        result["retry"] = f"Nobody answered {tries + 1} times: no more automatic tries."
        return
    later = (now + timedelta(hours=3)).replace(second=0, microsecond=0)
    if not settings.call_window_start <= later.hour < settings.call_window_end or later.date() != now.date():
        later = (now + timedelta(days=1)).replace(hour=min(settings.call_window_start + 1, 23), minute=0, second=0, microsecond=0)
    result["follow_up_at"] = later.isoformat()
    result["retry"] = f"Try again on {later:%d %b at %H:%M}."


def finish(phone: str, crm: CRM | None, agent: Agent, phone_call: PhoneCall, stand_in: bool) -> dict:
    """Keep the result on this computer first, then update the CRM. "saved" says how that went."""
    if agent.outcome in ("opt_out", "wrong_number") and not stand_in:  # then the lead is blocked, not your phone
        block_number(phone)
    now = datetime.now(IST)
    result = {"call_id": f"call-{now:%Y%m%d-%H%M%S}", "called_at": now.isoformat(timespec="seconds"),
              **agent.result(), "seconds": phone_call.seconds, "timings": phone_call.timings}
    if crm:
        try_again(result, agent.lead, now)
    CALLS.mkdir(exist_ok=True)
    file = CALLS / f"{now:%Y-%m-%d-%H%M%S}.json"
    file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{report(result)}\n\nSaved to {file}")
    if not crm:
        return {**result, "saved": "Not a CRM lead, so nothing was updated there."}
    try:
        saved = f"CRM updated: {', '.join(save_call(crm, result, agent.models)) or 'nothing new'}"
        if not result["resolution"]:
            saved += f"\nActivity resolution not set: {result['resolution_reason']}"
    except (CRMError, ValueError) as error:
        saved = f"CRM NOT updated: {error}\nTry again with: python -m crm.update {file.relative_to(CALLS.parent)}"
    print(saved)
    return {**result, "saved": saved}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--chat", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--crm", action="store_true")
    parser.add_argument("--lead", metavar="ID")
    parser.add_argument("--stand-in", action="store_true")
    parser.add_argument("--to", metavar="NUMBER")
    parser.add_argument("--gemini", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    sys.stdout.reconfigure(encoding="utf-8")

    if args.gemini:
        if not settings.gemini_api_key:
            print("--gemini needs GEMINI_API_KEY in .env")
            return 1
        settings.llm_model = settings.cerebras_api_key = ""  # for this run only
    if args.chat and not args.crm:
        chat()
        return 0
    practice = args.stand_in or args.chat  # the lead's own phone never rings
    if (args.lead or args.stand_in) and not args.crm:
        parser.error("--lead and --stand-in need --crm")
    if practice and not settings.crm_is_test:
        print("This writes your practice call onto a lead. Set CRM_IS_TEST=true in .env, only for the dummy CRM.")
        return 1
    allowed = settings.allowed_numbers
    if not args.chat and not args.to and len(allowed) != 1 and (args.stand_in or not args.crm):
        print("Put your mobile number in LIVE_ALLOWED_NUMBERS in .env, or choose one of several with --to NUMBER")
        return 1
    phone = normalise_phone(args.to) if args.to else allowed[0] if allowed else None
    crm = lead = None
    if args.crm:
        try:
            crm = CRM()
            blocked = blocked_numbers()
            callable_numbers = None if practice else [n for n in ([phone] if args.to else allowed) if n not in blocked]
            lead = crm.chosen_lead(args.lead, practice) if args.lead else crm.next_lead(callable_numbers)
            lead = crm.remember(lead)
            if not practice:
                phone = normalise_phone(lead["phone"])
            print(f"CRM        ok: next is {lead['name'] or lead['id']} ({lead['standing']}), product {lead['product']}, "
                  f"stage {lead['stage']}")
        except CRMError as error:
            print(f"CRM        NOT READY: {error}")
            return 1
    if args.chat:
        chat(crm, lead)
        return 0
    return asyncio.run(call(phone, crm, lead, args.check, args.stand_in))


if __name__ == "__main__":
    raise SystemExit(main())
