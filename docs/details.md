# How the agent behaves, in detail

The [README](../README.md) explains how to set it up and use it. This page is for anyone who changes its behaviour.

- [Which lead is called](#which-lead-is-called)
- [What it knows about the person](#what-it-knows-about-the-person)
- [The order of a call](#the-order-of-a-call)
- [Agreeing a time and an email address](#agreeing-a-time-and-an-email-address)
- [Real situations](#real-situations)
- [What is written to the CRM](#what-is-written-to-the-crm)
- [The AI models](#the-ai-models)

## Which lead is called

Leads come from the lists in `CRM_SERVICE`, for example `qualified_leads,leads`. The order is:

1. **Fresh leads**, the newest first: no resolution, no follow-up, and not called by the agent before.
2. **Leads whose follow-up is due**, the longest waiting first.

Only leads whose number is in `LIVE_ALLOWED_NUMBERS` can be called. A lead whose resolution is DND is never called.
Nothing rings by itself: `python main.py --crm` takes the next lead when you run it.

To practise with a dummy CRM, set `CRM_IS_TEST=true` and use `--stand-in`. Set it back to `false` before you use the
real CRM.

## What it knows about the person

| What | Where it comes from | Sent to the AI model? |
|---|---|---|
| Name | The lead. Entries that are not real names ("zzz", "Test") are not spoken | No |
| Company | The lead | Yes |
| The last call | Only the agent's own notes on the lead, never notes written by people | Yes |
| Email address | Said in the call, understood on this computer (`spoken_email` in `brain/rules.py`) | No |

## The order of a call

1. The company and its challenge.
2. The two orientations (`LINES["overview"]` in `brain/agent.py`).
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
| They are driving or in a meeting | Asks when to call back, then ends the call |
| "One minute please" | Waits up to 45 seconds, then repeats its question |
| "Sorry?" | Repeats its question |
| They talk to somebody else in the room | Usually stays quiet once |
| Somebody else answers | Says who it is and asks when to try again. It does not mention the last call |
| Voicemail | Says nothing and ends the call |
| They are angry | Apologises, and asks whether to stop calling |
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
`CEREBRAS_API_KEY` and `GEMINI_API_KEY` in `.env` add those services to the list.

If the internet connection drops during a call, the program waits up to 10 minutes before it saves the result.

## The first version

The first version of the caller, a single file, is still in the history: `git show 1961ebb:caller.py`. To run it, first
`pip install requests plivo python-dotenv google-genai`.
