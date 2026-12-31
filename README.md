# Altus voice agent

An AI assistant that phones business owners for Altus Corp, in English or Hindi. It takes the leads from the company CRM
and calls them one after another. In each call it finds out what the business struggles with, explains the two
orientations, and agrees a time for a talk with the team. Then it saves the result to the lead in the CRM.

> **Status: tested with the test CRM and our own phones.** Read [Before real customers](#before-real-customers) before you
> connect the real CRM.

**On this page:** [How it works](#how-it-works) · [Set up](#set-up) · [The public address](#the-public-address) ·
[Commands](#commands) · [Connect the CRM](#connect-the-crm) · [What is in this repo](#what-is-in-this-repo) ·
[Where to change things](#where-to-change-things) · [If something goes wrong](#if-something-goes-wrong) · [Safety](#safety)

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

More detail, such as how it agrees a time and an email address: [docs/details.md](docs/details.md).

## Set up

You need Python 3.11 or newer. Run these once, in Command Prompt, in this folder:

```
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

Then open `.env` and fill it in. Each line has a comment that explains it. You need:

| Service | What it is for | Settings in `.env` |
|---|---|---|
| Plivo | The phone line, and the agent's hearing and voice | `PLIVO_...` |
| Groq | The AI model that does the thinking | `LLM_API_KEY` |
| Altus CRM | The leads | `CRM_...` |
| Your permission | Who may be called, and who approved it | `LIVE_...`, `CALL_ALL_LEADS` |
| A public address | Plivo reaches the agent through it | `PUBLIC_BASE_URL`, see below |

`.env` is private and never goes to GitHub. Ask the team for the keys or create your own.

Finally, check that everything is ready. Nothing rings:

```
python main.py --check
```

## The public address

During a call, Plivo must reach this program over https. On a laptop, a free ngrok account gives you a fixed address:

1. Sign up at https://dashboard.ngrok.com and run `winget install Ngrok.Ngrok`.
2. Run `ngrok config add-authtoken YOUR_TOKEN` once, with the token from the ngrok dashboard.
3. Run `ngrok http 8011` and leave that window open while you make calls.
4. Copy the `https://...` address it shows into `.env` as `PUBLIC_BASE_URL`. It stays the same.

On a server, use an address of the company instead: [docs/api.md](docs/api.md#the-address-for-plivo).
If `PUBLIC_BASE_URL` is empty, each call opens a temporary Cloudflare address (`winget install --id Cloudflare.cloudflared`).
On some days those do not work.

## Commands

Open Command Prompt in this folder and run `venv\Scripts\activate` first, each time.

| Command | What it does | Does a phone ring? |
|---|---|---|
| `python main.py --all` | **The whole flow:** fetches the leads, calls everyone who is waiting, updates each lead | **Yes** |
| `python main.py --watch` | Waits, and calls a lead when somebody asks for it in the CRM, see [Connect the CRM](#connect-the-crm) | **Yes**, when it is asked for |
| `python main.py --crm` | The same for the next lead only. Add `--lead ID` to choose the lead | **Yes** |
| `python main.py` | Calls your own phone, without the CRM | **Yes** |
| `python -m crm.service` | Waits for the CRM to start the calls, see [Connect the CRM](#connect-the-crm) | When the CRM says so |
| `python main.py --check` | Tests every service | No |
| `python main.py --chat` | Talk to the agent by typing. The best way to try a change | No |
| `python main.py --crm --chat` | Practises with a lead by typing. **Updates the lead**; needs `CRM_IS_TEST=true` | No |
| `python report.py` | The figures of today's calls, ready to send. Add a date such as `2026-12-30` for another day | No |
| `python -m crm.fetch` | Lists the newest leads. Changes nothing | No |
| `python -m crm.update calls\<file>.json` | Sends a saved result to the CRM again. The note is never added twice | No |
| `python -m pytest` | Runs the tests. No internet needed | No |

`--all` shows who will be called and asks once before it starts. Add `--most 5` to stop after five calls. Ctrl+C lets the
running call end first. `--to NUMBER` chooses the phone if `LIVE_ALLOWED_NUMBERS` holds more than one.

**Who is called:** with `CALL_ALL_LEADS=true`, every lead except those marked DND. With `false`, only leads whose number is
in `LIVE_ALLOWED_NUMBERS`. Use `false` for testing. The full rules: [docs/api.md](docs/api.md#which-leads-are-called).

Every call is saved in `calls/` with its transcript. That folder is private and stays on your computer.

## Connect the CRM

The CRM starts the agent through a small API: one request calls every waiting lead, another shows how it is going.
One agent serves the whole team: every sales executive can have a button for their own leads, and they share the phone line.
Everything the developer of the CRM needs is in **[docs/api.md](docs/api.md)**.

**Without a button:** `python main.py --watch` starts calls from the lead in the CRM. For tests, set the resolution "Call Back" and a
follow-up time a few minutes from now: the phone rings when that time comes. This works only for `LIVE_ALLOWED_NUMBERS`. With a field
"AI Call" on the leads, no time is needed: [docs/api.md](docs/api.md#start-from-the-lead-without-a-button).

To move from the test CRM to the real one, change the `CRM_...` lines in `.env`. The code stays the same.

## What is in this repo

```
main.py             Start here: every command goes through this file
facts.yaml          Everything the agent may say about the company
config.py           Reads the settings from .env
report.py           The figures of one day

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
  service.py          The API that the CRM uses

docs/api.md         For the developer who connects the CRM
docs/details.md     How the agent behaves in a call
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
| `cloudflared is missing` | Set a [public address](#the-public-address) |
| `TOO FEW for a call` | That model's free requests are nearly used up. The agent moves to the next model by itself, but the last one is clearly weaker |
| `no model has enough requests for a call` | The free requests are used up for now. Try again later |
| CRM error 401 | The CRM key is wrong. Check `CRM_API_KEY` for a missing letter or an extra `=` |
| `Nobody is waiting for a call`, or `no lead that may be called ...` | The line above it says why each lead is left out. Choose one yourself with `--crm --lead ID` |
| `The service cannot start` | Fill in `AGENT_KEY` in `.env` |
| `Cloudflare gave 3 temporary addresses, but none ...` | A fault at Cloudflare, not on your computer. Set a [public address](#the-public-address) |
| The call breaks off, with `ConnectionClosedError` | The internet of this computer was cut. The program keeps a laptop awake, but do not close the lid |
| `... does not lead to this computer` | `ngrok http 8011`, or the tunnel you use, is not running |
| `only the weakest model is left` | The good models are used up for today. That model is not used for real leads |
| `CRM NOT updated` | The result is safe in `calls/`. Run the command that is printed below the message |
| The agent answers other people in the room | It hears them too. Test in a quiet place |

## Safety

- Nothing rings until somebody types yes, or the CRM sends `"agreed": true`. Calls are made only during calling hours.
- A lead marked DND is never called. "Don't call me again" ends the call, blocks the number and marks the lead in the CRM.
- A price, promise or discount that is not in `facts.yaml` is not spoken. A colleague confirms it instead.
- What callers say goes to Plivo and to the AI service.
- Never commit `.env` or anything from `calls/`.

## Before real customers

- A paid AI plan. Groq's free plan allows about 100 requests a day for each model, which is enough for about 10 calls.
- A server and a [fixed address](docs/api.md#the-address-for-plivo). A laptop must stay online for the whole call.
- The rules for AI sales calls in India: the consent of the people, and a number from the 140 series.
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
