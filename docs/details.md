# Details

Start with the [README](../README.md). This page has everything that you only need now and then.

**Using it**

- [Every command](#every-command)
- [If something goes wrong](#if-something-goes-wrong)

**How it behaves**, for anyone who changes it

- [What it knows about the person](#what-it-knows-about-the-person)
- [The order of a call](#the-order-of-a-call)
- [Agreeing a time and an email address](#agreeing-a-time-and-an-email-address)
- [Real situations](#real-situations)
- [Reminders before an orientation](#reminders-before-an-orientation)
- [What is written to the CRM](#what-is-written-to-the-crm)
- [Where the finer settings are](#where-the-finer-settings-are)
- [The AI models](#the-ai-models)
- Which leads are called, and in which order: [api.md](api.md#which-leads-are-called)

## Every command

Run `venv\Scripts\activate` first, in each new window.

| Command | What it does | Does a phone ring? |
|---|---|---|
| `python main.py` | Calls your own phone, without the CRM | **Yes** |
| `python main.py --crm` | Calls the next lead that is waiting, and updates it. `--lead ID` chooses the lead | **Yes** |
| `python main.py --all` | Calls every lead that is waiting, one after another. `--most 5` stops after five calls | **Yes** |
| `python main.py --watch` | Waits, and calls a lead when [somebody asks for it in the CRM](api.md#start-from-the-lead-without-a-button) | **Yes**, when asked |
| `python main.py --remind` | [Reminds people](#reminders-before-an-orientation) of the orientation of today or tomorrow | **Yes**, those you pick |
| `python main.py --remind --chat` | A reminder by typing | No |
| `python main.py --remind --lead ID` | Reminds only this lead, on any day. Good for a test with your own phone | **Yes** |
| `python -m crm.service` | Waits for the CRM's button, see [api.md](api.md) | When the CRM says so |
| `python main.py --check` | Tests every service | No |
| `python main.py --chat` | A talk by typing | No |
| `python main.py --crm --chat` | Practises with a lead by typing. **Updates the lead**; needs `CRM_IS_TEST=true` | No |
| `python report.py 2026-12-30` | The figures of that day. Without a date: today | No |
| `python -m crm.fetch` | Lists the newest leads. Changes nothing | No |
| `python -m crm.update calls\<file>.json` | Sends a saved result to the CRM again. The note is never added twice | No |
| `python -m pytest` | Runs the tests, with a pretend AI | No |
| `python check_talks.py` | Four talks with the real AI by text, and what went wrong in them. `reminder` after it does only that one | No |

`--to NUMBER` chooses the phone if `LIVE_ALLOWED_NUMBERS` holds more than one. `--all` shows who will be called and asks once for all.

## If something goes wrong

| You see | What to do |
|---|---|
| `No module named ...` | Run `venv\Scripts\activate`, then `pip install -r requirements.txt` |
| `Settings NOT READY: ...` | The rest of the line names the setting in `.env` that is missing or wrong |
| `... does not lead to this computer` | `ngrok http 8011` is not running |
| `could not start on port 8011` | The assistant is already making a call in another window. Wait for it, or close that window |
| A lead does not ring with `--watch` | It must be **Call Back**, not Scheduled, with a time after the program started, and its number must be in `LIVE_ALLOWED_NUMBERS` |
| `Nobody is waiting for a call`, or `no lead that may be called ...` | The line above it says why each lead is left out. Choose one yourself with `--crm --lead ID` |
| CRM error 401 | The CRM key is wrong. Check `CRM_API_KEY` for a missing letter or an extra `=` |
| `CRM NOT updated` | The result is safe in `calls/`. Run the command that is printed below the message |
| `TOO FEW for a call` | That AI model's free requests are nearly used up. The next model takes over, but the last one is clearly weaker |
| `no model has enough requests for a call` | The free requests are used up for now. Try again later |
| `only the weakest model is left` | The good models are used up for today. That model is not used for real leads |
| `The service cannot start` | Fill in `AGENT_KEY` in `.env` |
| The call breaks off, with `ConnectionClosedError` | The internet of this computer was cut. The program keeps a laptop awake, but do not close the lid |
| The agent answers other people in the room | It hears them too. Test in a quiet place |
| `cloudflared is missing`, or `Cloudflare gave 3 temporary addresses, but none ...` | `PUBLIC_BASE_URL` is empty, so a temporary address was tried. Set a [public address](../README.md#the-public-address) |

## What it knows about the person

The AI model is told the product, stage and resolution of the lead. It is never told the name, phone number or email
address from the CRM, nor who referred them: the names that the agent says are hidden in what the AI provider gets. An email address said in the call is understood on this computer (`spoken_email` in `brain/rules.py`).

## The order of a call

0. The name of the lead (`_who_is_there` in `brain/agent.py`). An unclear answer: asked once more. Somebody else: asked when the lead can
   be reached. Nobody there knows the name: treated as a wrong number, so the number is not called again.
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
| They do not answer a question | Asks once more. Then it goes on: to the orientations, or without a time for the next call |
| They speak Marathi or Gujarati | Answers in Hindi |
| "Don't call me", or a wrong number | Ends the call at once and never calls that number again |
| Other people talk in the room | Leaves out words that are far quieter than the caller. It cannot tell them apart before the caller has spoken, or if they sit right next to the phone |
| A noise cuts the agent off | Goes on after two seconds, from the sentence it was at |
| They want the details on WhatsApp, or no email | Keeps the meeting, and leaves a note for the team |
| Nobody says anything | Asks once whether they are still there, then ends the call |
| No answer, or busy without naming a time | Sets a follow-up: three hours later, or the next morning |
| The call breaks off, or ends before a time for the talk is fixed | Sets a follow-up: one hour later, or the next morning |

After three unanswered calls in a row it sets no more follow-ups, and after two calls in a row that broke off neither: the note then asks a
colleague to call. Ending a call with the button sets none. A time that is already agreed is never overwritten.

The sentences are in `LINES` in `brain/agent.py`. The words it listens for are in `brain/rules.py`.

## Reminders before an orientation

`python main.py --remind` works on the day before a PSO or BSSO and on the day itself. The dates are under `next_sessions` in `facts.yaml`.

1. It lists the leads in the stage **Pre PSO** or **Pre BSSO**. Every new lead of an orientation starts in that stage, so it does not
   say who registered. You type the numbers of those who registered or agreed to come, such as `1,3-5`. Nobody else is called.
2. The call is short: the name, the day and the time, and "Will you be able to join?" It answers questions, and sells nothing.
   It treats the person as registered, so it never asks them to register. "Where is it?" and "When do I get the link?" have fixed
   answers, under `spoken_where` in `facts.yaml`. Who asks for the link is noted for a colleague.
3. The note on the lead says "Will attend" or "Cannot attend, please offer another date". The resolution and the follow-up stay as they are.

Nobody is reminded twice of the same orientation, except people who did not answer. DND leads and "Not Interested" are left out.

## What is written to the CRM

| Written | Never changed |
|---|---|
| A note with the outcome, a summary and the email address. Older notes stay | Name and phone |
| The activity resolution, with the reason in the note | Product and stage |
| The next follow-up | Owner |
| The lead's email field, if it was empty and the caller confirmed the address | Anything that a person entered |
| The fields below | |

**The fields** (`crm/fields.py`, chosen with `CRM_FILL_FIELDS` in `.env`):

| Field | What the agent enters |
|---|---|
| Last Called On | The day of the call |
| Lead Temperature | Hot or Warm. Cold only after a clear "not interested" |
| BANT Budget, Authority, Need, Timeline | "Assumed" when the caller spoke about it. "Confirmed" is left to a colleague |
| Calling Remarks | One line per call with what was learned, the newest on top. Older remarks stay |

A field is filled in only if it is empty or "Not Known". The temperature may change with the next call, unless a person has set it.
The note always holds everything, also what has no field. A field that the CRM does not have is skipped.

**The resolution** is chosen by the AI model from the names in `CRM_RESOLUTIONS`. Copy those names from the CRM's
dropdown, because the API does not list them. If none fits, the resolution stays as it was. If no good model is free,
clear outcomes such as an agreed meeting or an unanswered call are set by rule.

Some resolutions have side effects in the CRM: "Abandoned" releases the lead to the unassigned pool, and so do ten
"Call Back" in a row.

## Where the finer settings are

| To change | Go to |
|---|---|
| How long it waits, and when it can be interrupted | The constants in `Conversation` and `Listener` in `phone/conversation.py` |
| How names are pronounced | `SAY_AS` in `phone/speech.py` |
| What each CRM resolution means | `MEANINGS` in `crm/resolution.py` |

## The AI models

The models in `LLM_MODEL` are tried in order, and the agent moves to the next one when a model is busy or used up.
Any other service with an OpenAI-style API works too: set `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL`.

If the internet connection drops during a call, the program waits up to 10 minutes before it saves the result.
