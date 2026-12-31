"""Altus voice agent.

    python main.py --all      call every CRM lead that is waiting, one after another, and update each lead
    python main.py --watch    wait for the CRM: call each lead that is set to "Call now", or whose follow-up time comes
    python main.py --remind   remind people of the orientation of today or tomorrow. You pick who registered
    python main.py --crm      call only the next CRM lead, then update that lead
    python main.py            call your own phone; the CRM is not used
    python main.py --chat     talk to the agent by typing; no phone, no cost
    python main.py --check    test every service without calling

    python main.py --crm --chat    practise the CRM flow by typing: fetch a lead, talk, update that lead
    python main.py --remind --chat    practise a reminder by typing
    python main.py --remind --lead ID    remind only this lead, on any day. Good for a test with your own phone

Fresh leads come first, then follow-ups that are due. Add --most 5 to --all to stop after five calls, and --lead ID to
--crm to pick a lead yourself. Who may be called is decided by CALL_ALL_LEADS and LIVE_ALLOWED_NUMBERS in .env.
Add --to NUMBER when LIVE_ALLOWED_NUMBERS holds more than one number.
"""
import argparse
import asyncio
import logging
import signal
import sys
import time
from types import SimpleNamespace

from brain.agent import NEXT, PROGRAMS, Agent, reminder_of
from config import normalise_phone, settings
from crm.fetch import CRM, CRMError
from phone.caller import blocked_numbers
from workflow import Terminal, by_reference, call, call_all, finish, may_ring, remind, stay_awake, watch


def chat(crm: CRM | None = None, lead: dict | None = None, reminder: str = "") -> None:
    agent, began = Agent(lead, remind=reminder), time.monotonic()
    print(f"Type what the caller says. Empty line to stop.\n\nAgent: {agent.opening}")
    while not agent.ended:
        text = input("You:   ").strip()
        if not text:
            break
        start = time.monotonic()
        answer = agent.reply(text)
        print(f"Agent: {answer}   ({time.monotonic() - start:.1f}s, {agent.models.last or 'rules'})")
    if crm:
        if input(f"\nWrite this practice talk to the CRM lead {lead['name'] or lead['id']}? Type yes: ").strip().lower() == "yes":
            finish("", crm, agent, SimpleNamespace(seconds=time.monotonic() - began, timings=[], ended_here=not agent.ended), practice=True)
        return
    result = agent.result()
    print(f"\nOutcome: {result['outcome']}, interest: {result['interest']}\n{result['summary']}")


def stop_gently(desk: Terminal) -> None:
    """The first Ctrl+C lets the call that is running end and be saved. The second one breaks it off."""
    def handler(*_):
        signal.signal(signal.SIGINT, signal.default_int_handler)
        desk.stopping = True
        print("\nStopping after this call. Press Ctrl+C again to break it off.")
    signal.signal(signal.SIGINT, handler)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--remind", action="store_true")
    parser.add_argument("--most", type=int, metavar="CALLS")
    parser.add_argument("--crm", action="store_true")
    parser.add_argument("--lead", metavar="ID")
    parser.add_argument("--chat", action="store_true")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--to", metavar="NUMBER")
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    sys.stdout.reconfigure(encoding="utf-8")

    if not args.chat:
        stay_awake()
    if args.all and (args.crm or args.lead or args.chat or args.check or args.to):
        parser.error("--all goes only with --most")
    if args.watch and len(sys.argv) > 2:
        parser.error("--watch goes alone")
    if args.remind and len(sys.argv) > 2 and not (args.chat and len(sys.argv) == 3 or args.lead and len(sys.argv) == 4):
        parser.error("--remind goes alone, with --chat or with --lead ID")
    if args.most is not None and (not args.all or args.most < 1):
        parser.error("--most needs --all and a number from 1")
    if args.lead and not (args.crm or args.remind):
        parser.error("--lead needs --crm or --remind")
    if args.chat and args.remind and not NEXT:
        print("No date of an orientation is in facts.yaml under next_sessions.")
        return 1
    if args.chat and not args.crm:
        chat(reminder=min(NEXT, key=NEXT.get) if args.remind else "")
        return 0
    if args.chat and not settings.crm_is_test:
        print("This writes your practice talk onto a lead. Set CRM_IS_TEST=true in .env, only while you use test leads.")
        return 1
    try:
        if args.remind and args.lead:
            crm = CRM()
            lead = crm.remember(crm.chosen_lead(args.lead))
            program = next((key for key, (_, name) in PROGRAMS.items() if name.split()[0].lower() in (lead["product"] or "").lower()), "")
            if program not in NEXT:
                print(f"No date is in facts.yaml under next_sessions for the product of this lead: {lead['product'] or 'none'}")
                return 1
            print(f"CRM        ok: {lead['name'] or lead['id']} is reminded of the {reminder_of(program)}")
            return asyncio.run(call(normalise_phone(lead["phone"]), crm, lead, False, reminder=program))
        if args.all or args.watch or args.remind:
            desk = Terminal()
            stop_gently(desk)
            work = watch(CRM(), desk) if args.watch else remind(CRM(), desk) if args.remind else call_all(CRM(), desk, args.most)
            print(f"\n{asyncio.run(work)}")
            return 0
        if args.crm:
            crm, phones = CRM(), [normalise_phone(args.to)] if args.to else None if args.chat else may_ring()
            lead = crm.remember(crm.chosen_lead(args.lead, args.chat) if args.lead else crm.next_lead(phones, blocked_numbers()))
            print(f"CRM        ok: next is {lead['name'] or lead['id']} ({lead['standing']}{by_reference(lead)}), product {lead['product']}, "
                  f"stage {lead['stage']}")
            if args.chat:
                chat(crm, lead)
                return 0
            return asyncio.run(call(normalise_phone(lead["phone"]), crm, lead, args.check))
    except CRMError as error:
        print(f"CRM        NOT READY: {error}")
        return 1
    phone = normalise_phone(args.to) if args.to else settings.allowed_numbers[0] if len(settings.allowed_numbers) == 1 else None
    if args.check and settings.call_all_leads:
        phone = phone or "any lead"
    elif phone not in settings.allowed_numbers:  # without a lead, only the phones that you named yourself can ring
        print("Put your mobile number in LIVE_ALLOWED_NUMBERS in .env, or choose one of several with --to NUMBER")
        return 1
    return asyncio.run(call(phone, None, None, args.check))


if __name__ == "__main__":
    raise SystemExit(main())
