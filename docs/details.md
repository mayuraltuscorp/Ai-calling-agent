# How the agent behaves, in detail

The [README](../README.md) explains how to set it up and use it. This page is for anyone who changes its behaviour.
Which leads are called is in [api.md](api.md#which-leads-are-called).

- [What it knows about the person](#what-it-knows-about-the-person)
- [The order of a call](#the-order-of-a-call)
- [Agreeing a time and an email address](#agreeing-a-time-and-an-email-address)
- [Real situations](#real-situations)
- [What is written to the CRM](#what-is-written-to-the-crm)
- [The AI models](#the-ai-models)

## What it knows about the person

The AI model is told the product, stage and resolution of the lead. It is never told the name, phone number or email
address. An email address said in the call is understood on this computer (`spoken_email` in `brain/rules.py`).

## The order of a call

1. The company and its challenge.
2. The two orientations, PSO and BSSO (`LINES["overview"]` in `brain/agent.py`). They are sold first. The program that follows
   an orientation is only explained if the caller asks about it.
3. Questions, and which of the two fits.
4. Only if they are interested: 15 minutes with Mitul or Rohan, tomorrow or the day after.

The AI model proposes each step, and `_in_order` in `brain/agent.py` keeps the order. Someone who asks for a person is
offered the talk at once.

If they say no, the agent tries once before the overview (`pitch`) and once after it (`objection`), then ends the call.
"Don't call me again" and a wrong number end it at once.

## Agreeing a time and an email address

- It accepts only a time that the caller really said. If they name just a day, it asks for the hour.
- It reads the email address back, letter by letter, and corrects it if needed.
- Once everything is agreed, "thank you" or "okay" ends the call.

## Real situations

| What happens | What the agent does |
|---|---|
| "Call me later" | Agrees a time to call back |
| "Don't call me", or a wrong number | Ends the call at once and never calls that number again |
| Other people talk in the room | Leaves out words that are far quieter than the caller. It cannot tell them apart before the caller has spoken, or if they sit right next to the phone |
| A noise cuts the agent off | Goes on after two seconds, from the sentence it was at |
| They want the details on WhatsApp, or no email | Keeps the meeting, and leaves a note for the team |
| Nobody says anything | Asks once whether they are still there, then ends the call |
| No answer, or busy without naming a time | Sets a follow-up: three hours later, or the next morning |

After three unanswered calls in a row it sets no more follow-ups. A time that is already agreed is never overwritten.

The sentences are in `LINES` in `brain/agent.py`. The words it listens for are in `brain/rules.py`.

## What is written to the CRM

| Written | Never changed |
|---|---|
| A note with the outcome, a summary and the email address | Name and phone |
| The activity resolution, with the reason in the note | Product and stage |
| The next follow-up | Owner |
| The lead's email field, if it was empty and the caller confirmed the address | BANT status |

**The resolution** is chosen by the AI model from the names in `CRM_RESOLUTIONS`. Copy those names from the CRM's
dropdown, because the API does not list them. If none fits, the resolution stays as it was. If no good model is free,
clear outcomes such as an agreed meeting or an unanswered call are set by rule.

Some resolutions have side effects in the CRM: "Abandoned" releases the lead to the unassigned pool, and so do ten
"Call Back" in a row.

## The AI models

The models in `LLM_MODEL` are tried in order, and the agent moves to the next one when a model is busy or used up.
Any other service with an OpenAI-style API works too: set `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL`.

If the internet connection drops during a call, the program waits up to 10 minutes before it saves the result.
