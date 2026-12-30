# Altus voice agent

An AI assistant that phones business owners for Altus Corp, in English or Hindi. It takes a lead from the company CRM,
calls them, finds out what their business struggles with, explains the two orientations, and agrees a time for a talk
with the team. Then it saves the result back to the CRM.

> **Status: test version.** It works on test leads and your own phone. It is not ready for real customers yet, see
> [Before real customers](#before-real-customers).

**On this page:** [How it works](#how-it-works) · [Set up](#set-up) · [Commands](#commands) ·
[What is in this repo](#what-is-in-this-repo) · [Where to change things](#where-to-change-things) ·
[The button in the CRM](#the-button-in-the-crm) · [If something goes wrong](#if-something-goes-wrong) · [Safety](#safety) · [Working on it together](#working-on-it-together)

## How it works

```
 CRM lead   →   phone call: listen → think → speak   →   result saved to the CRM
  crm/               phone/         brain/  phone/              crm/
```

What happens in a call:

1. It says that it is an AI and that the call is transcribed.
2. It asks about the business and its biggest challenge. If it spoke with them before, it picks up from there.
3. It explains the two orientations: Productivity Shastra and Business Scale-Up Shastra.
4. If they are interested, it agrees a day and time for 15 minutes with Mitul or Rohan, and takes an email address.
5. If they are not interested, it tries once before step 3 and once after it, then says goodbye politely.

The agent does **not** send the email or create the Google Meet link. Its note in the CRM asks the team to do that.

More detail, such as how it reacts to voicemail or a busy person: [docs/details.md](docs/details.md).

## Set up

You need Windows and Python 3.11 or newer. Run these once, in Command Prompt, in this folder:

```
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
winget install --id Cloudflare.cloudflared
copy .env.example .env
```

Then open `.env` and fill it in. Each line has a comment that explains it. You need:

| Service | What it is for | Settings in `.env` |
|---|---|---|
| Plivo | The phone line, and the agent's hearing and voice | `PLIVO_...` |
| Groq | The AI model that does the thinking | `LLM_API_KEY` |
| Altus CRM | The leads; only needed for `--crm` | `CRM_...` |
| Your permission | Which phones may ring, and who approved it | `LIVE_...` |

`.env` is private and never goes to GitHub. Ask the team for the keys or create your own.

Finally, check that everything is ready. Nothing rings:

```
python main.py --check
```

## Commands

Open Command Prompt in this folder and run `venv\Scripts\activate` first, each time.

| Command | What it does | Does a phone ring? |
|---|---|---|
| `python main.py --chat` | Talk to the agent by typing. The best way to try a change | No |
| `python main.py --check` | Tests every service | No |
| `python -m crm.service` | Waits for the [button in the CRM](#the-button-in-the-crm) | When somebody presses it |
| `python main.py` | Calls the number in `LIVE_ALLOWED_NUMBERS` | **Yes** |
| `python main.py --crm` | Calls the next CRM lead, then updates that lead | **Yes** |
| `python -m crm.fetch` | Lists the newest leads. Changes nothing | No |
| `python -m crm.update calls\<file>.json` | Sends a saved result to the CRM again. The note is never added twice | No |
| `python -m pytest` | Runs the tests. No internet needed | No |

You can add these to `main.py`:

| Option | What it does |
|---|---|
| `--to NUMBER` | Which phone to use. Needed without `--crm` if `LIVE_ALLOWED_NUMBERS` holds more than one number |
| `--crm --lead ID` | Chooses the lead yourself |
| `--crm --chat` | Practises the whole CRM flow by typing. **Updates the lead**; needs `CRM_IS_TEST=true` |
| `--crm --stand-in` | Rings your own phone instead of the lead's. **Updates the lead**; needs `CRM_IS_TEST=true` |
| `--gemini` | Uses only Gemini, to save Groq's daily requests |

Every call is saved in `calls/` with its transcript. That folder is private and stays on your computer.

## The button in the CRM

The team starts calls from the lead page in the CRM. There is no separate page and no separate login: the CRM decides who
may press the button. Its server then talks to this program, which runs on the same machine.

1. In `.env`, fill in `AGENT_KEY`. The comment above it shows how to make one. The CRM's server needs the same key.
2. Run `python -m crm.service`. It listens at http://127.0.0.1:8000, on that machine only.

Every request carries the header `Authorization: Bearer <AGENT_KEY>`:

| Request | What it does | Answer |
|---|---|---|
| `POST /api/call` with `{"lead_id": "...", "agreed": true}` | Calls that lead | 409 if a call is already running |
| `GET /api/state` | Says how the call is going | `lead_id`, `stage`, `problem`, `talk`, `result` |
| `POST /api/end` | Hangs up | 409 if nobody is on the phone |

The stages are `idle`, `preparing`, `ringing`, `talking`, `saving`, then `finished`, or `failed` with the reason in
`problem`. `agreed` means that the owner of the phone agreed to an AI call that is transcribed. A call from the CRM follows
the same rules as `python main.py --crm`.

### A fixed address

Plivo must reach this program during a call. Without a fixed address, each call opens a temporary one at Cloudflare, and on
some days those do not work. In the company's Cloudflare account, make a tunnel from an address such as
`https://agent.example.com` to `http://127.0.0.1:8011`, and set that address as `PUBLIC_BASE_URL` in `.env`.

## What is in this repo

```
main.py             Start here: every command goes through this file
facts.yaml          Everything the agent may say about the company
config.py           Reads the settings from .env

phone/              THE CALL
  caller.py           Rings the phone, and decides who may be called
  conversation.py     Whose turn it is, pauses and interruptions
  speech.py           Speech to text, and text to speech

brain/              THE THINKING
  agent.py            Works out what the caller means and what to say
  rules.py            Fixed rules: stop requests, email addresses, no invented prices

crm/                THE LEADS
  fetch.py            Reads leads and picks who is next
  resolution.py       Picks the activity resolution after the call
  update.py           Saves the result to the lead
  service.py          What the "Call with AI" button in the CRM talks to

docs/details.md     How it behaves in detail
tests/              Checks that run without a phone, the internet or the CRM
.env.example        Copy this to .env and fill it in
```

## Where to change things

| To change | Look at |
|---|---|
| What the agent knows about the company | `facts.yaml` |
| How it talks and what it asks | `PROMPT` and `LINES` in `brain/agent.py` |
| How long it waits, and when it can be interrupted | The constants in `Conversation` and `Listener` in `phone/conversation.py` |
| The voice | `PLIVO_VOICE_ID` in `.env` |
| How names are pronounced | `SAY_AS` in `phone/speech.py` |
| What each CRM resolution means | `MEANINGS` in `crm/resolution.py` |

After a change, try it with `python main.py --chat` and run `python -m pytest`.

## If something goes wrong

| You see | What to do |
|---|---|
| `No module named ...` | Run `venv\Scripts\activate`, then `pip install -r requirements.txt` |
| `Settings NOT READY: ...` | The rest of the line names the setting in `.env` that is missing or wrong |
| `cloudflared is missing` | `winget install --id Cloudflare.cloudflared`, then open a new Command Prompt |
| `TOO FEW for a call` | That model's free requests are nearly used up. The agent moves to the next model by itself, but the last one is clearly weaker |
| `no model has enough requests for a call` | The free requests are used up for now. Try again later |
| CRM error 401 | The CRM key is wrong. Check `CRM_API_KEY` for a missing letter or an extra `=` |
| `no lead that may be called is fresh or due` | Every allowed lead was handled already. Choose one with `--lead ID` |
| `The service cannot start` | Fill in `AGENT_KEY` in `.env` |
| `Cloudflare gave 3 temporary addresses, but none ...` | A fault at Cloudflare, not on your computer. Try again later, or use a [fixed address](#a-fixed-address) |
| `... does not lead to this computer` | The tunnel of the fixed address is not running, or it does not lead to port 8011 |
| `CRM NOT updated` | The result is safe in `calls/`. Run the command that is printed below the message |
| The agent answers other people in the room | It hears them too. Test in a quiet place |

## Safety

- Only the numbers in `LIVE_ALLOWED_NUMBERS` can ring, only during calling hours, and only after you type yes.
- "Don't call me again" ends the call, blocks the number and marks the lead in the CRM.
- A price, promise or discount that is not in `facts.yaml` is not spoken. A colleague confirms it instead.
- What callers say goes to Plivo and to the AI service. On the free plans, call only your own phone, not customers.
- Never commit `.env` or anything from `calls/`.

## Before real customers

- A paid AI plan. Groq's free plan allows about 100 requests a day and 8,000 tokens a minute for each model.
- The office server, next to the CRM. Today the laptop must stay online for the whole call.
- A [fixed address](#a-fixed-address). The temporary ones do not work every day.
- The rules for AI sales calls in India.
- Confirmation from the company: Business Scale-Up Shastra turnover range and modules, Productivity Shastra hours per
  week, and batch dates. Until then the agent does not answer these.
- A check of the Hindi wording by a native speaker.

## Working on it together

Make a branch for each change, run the tests, and open a pull request:

```
git switch -c my-change
python -m pytest
git push -u origin my-change
```
