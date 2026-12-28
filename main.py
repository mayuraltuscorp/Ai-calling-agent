"""Altus voice agent.

    python main.py --chat     talk to the agent by typing; no phone, no cost
    python main.py --check    test every service without calling
    python main.py            call your own phone
    python main.py --crm      fetch your lead from the CRM, call, then update the lead

Add --to NUMBER when LIVE_ALLOWED_NUMBERS holds more than one number.
"""
import argparse
import asyncio
import json
import logging
import sys
import time
from datetime import datetime

import httpx

from agent import IST, Agent, ModelError, Models
from caller import NotCalled, PhoneCall, Plivo, block_number, public_address, server, tunnel_program, why_not
from config import CALLS, normalise_phone, settings
from conversation import sentences
from crm_fetch import CRM, CRMError
from crm_update import save_call
from speech import Speech, SpeechError


def chat() -> None:
    agent = Agent()
    print(f"Type what the caller says. Empty line to stop.\n\nAgent: {agent.opening}")
    while not agent.ended:
        text = input("You:   ").strip()
        if not text:
            break
        start = time.monotonic()
        answer = agent.reply(text)
        print(f"Agent: {answer}   ({time.monotonic() - start:.1f}s, {agent.models.last or 'rules'})")
    result = agent.result()
    print(f"\nOutcome: {result['outcome']}, interest: {result['interest']}\n{result['summary']}")


async def check(speech: Speech, plivo: Plivo, phone: str | None) -> bool:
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
        models = Models()
        await asyncio.to_thread(models.ask, 'Reply with only this JSON: {"action": "continue", "say": "ok"}',
                                [{"role": "user", "content": "Hello"}])
        return models.last

    reasons = why_not(phone)
    if not settings.public_base_url and not tunnel_program():
        reasons.append("cloudflared is missing: winget install --id Cloudflare.cloudflared")
    print("Settings   " + ("NOT READY: " + "; ".join(reasons) if reasons else "ok"))
    tests = {"Plivo": phone_line, "Speech": voice, "Reasoning": reasoning}
    results = await asyncio.gather(*(test() for test in tests.values()), return_exceptions=True)
    for name, result in zip(tests, results):
        bad = isinstance(result, BaseException)
        print(f"{name:<10} {'NOT READY: ' if bad else 'ok, '}{result}")
    return not reasons and not any(isinstance(r, BaseException) for r in results)


def report(result: dict) -> str:
    lines = [f"Outcome: {result['outcome']}, interest: {result['interest']}, {result['seconds']:.0f} seconds"]
    lines += [f"{'Agent' if t['speaker'] == 'agent' else 'You  '}: {t['text']}" for t in result["transcript"]]
    lines.append(f"\nSummary: {result['summary']}")
    waits = [t["hear"] + t["think"] + t["voice"] for t in result["timings"]]
    if waits:
        lines.append(f"Silence before a reply: average {sum(waits) / len(waits):.1f}s, longest {max(waits):.1f}s")
    lines += [f"Problem: {fault}" for fault in result["faults"]]
    return "\n".join(lines)


async def call(phone: str, crm: CRM | None, lead: dict | None, only_check: bool) -> int:
    speech, plivo = Speech(), Plivo()
    agent = Agent(lead)
    phone_call = PhoneCall(agent, speech, plivo)
    try:
        if only_check:
            return 0 if await check(speech, plivo, phone) else 1
        # The public address takes 10 to 40 seconds, so it is prepared while the checks run and you answer.
        async with server(phone_call.app):
            address = public_address()
            opening = asyncio.create_task(address.__aenter__())
            try:
                if not await check(speech, plivo, phone):
                    return 1
                print(f"\nThis will ring the phone ending {phone[-4:]} and use Plivo credit.")
                if crm:
                    print("Afterwards a note, a follow-up and any new BANT details are saved on your lead in the CRM.")
                agreed = await asyncio.to_thread(
                    input, "Is it your own phone, and do you agree to an AI call that is transcribed? Type yes: ")
                if agreed.strip().lower() != "yes":
                    return 1
                await asyncio.gather(*(speech.speak(piece) for piece in sentences(agent.opening)))  # ready to play
                if not opening.done():
                    print("Waiting for the public address...")
                base_url = await opening
                print("Ringing...")
                await phone_call.run(phone, base_url)
            finally:
                if not opening.done():
                    opening.cancel()
                await asyncio.gather(opening, return_exceptions=True)
                if not opening.cancelled() and not opening.exception():
                    await address.__aexit__(None, None, None)
    except (NotCalled, httpx.HTTPError) as error:
        print(f"Not called: {error or type(error).__name__}")
        return 1
    finally:
        await speech.close()
        await plivo.client.aclose()
    finish(phone, crm, agent, phone_call)
    return 0


def finish(phone: str, crm: CRM | None, agent: Agent, phone_call: PhoneCall) -> None:
    """Keep the result on this computer first, then update the CRM."""
    if agent.outcome in ("opt_out", "wrong_number"):
        block_number(phone)
    now = datetime.now(IST)
    result = {"call_id": f"call-{now:%Y%m%d-%H%M%S}", "called_at": now.isoformat(timespec="seconds"),
              **agent.result(), "seconds": phone_call.seconds, "timings": phone_call.timings}
    CALLS.mkdir(exist_ok=True)
    file = CALLS / f"{now:%Y-%m-%d-%H%M%S}.json"
    file.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n{report(result)}\n\nSaved to {file}")
    if crm:
        try:
            print("CRM updated:", ", ".join(save_call(crm, result)) or "nothing new")
        except (CRMError, ValueError) as error:
            print(f"CRM NOT updated: {error}\nTry again with: python crm_update.py {file.relative_to(CALLS.parent)}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--chat", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--crm", action="store_true")
    parser.add_argument("--to", metavar="NUMBER")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    sys.stdout.reconfigure(encoding="utf-8")

    if args.chat:
        chat()
        return 0
    allowed = settings.allowed_numbers
    if not args.to and len(allowed) != 1:
        print("Put your mobile number in LIVE_ALLOWED_NUMBERS in .env, or choose one of several with --to NUMBER")
        return 1
    phone = normalise_phone(args.to) if args.to else allowed[0]
    crm = lead = None
    if args.crm:
        try:
            crm = CRM()
            lead = crm.lead_for(phone)
            print(f"CRM        ok: found your lead, product {lead['product']}, stage {lead['stage']}")
        except CRMError as error:
            print(f"CRM        NOT READY: {error}")
            return 1
    return asyncio.run(call(phone, crm, lead, args.check))


if __name__ == "__main__":
    raise SystemExit(main())
