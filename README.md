# Altus voice agent

An AI assistant that phones business owners for Altus Corp. It takes the leads from the CRM, calls them, talks with them
in English or Hindi, and saves the result to the lead.

> **Status: tested with the test CRM and our own phones.** Before you call real customers, read
> [Before real customers](#before-real-customers).

## What happens in a call

1. It says that it is an AI and that the call is transcribed, and asks for the lead by name.
2. When the right person is on the phone, it says who referred them, if the CRM names an ambassador or introducer.
   If somebody else answers, it asks when the lead can be reached.
3. It asks about the business and its biggest problem.
4. It presents two orientations: **PSO** (Productivity Shastra orientation) and **BSSO** (Business Scale-Up Shastra
   orientation). It explains the full programs only if the person asks.
5. If the person is interested, it agrees a time for 15 minutes with Mitul or Rohan, and takes an email address.
6. If not, it tries once more, then says goodbye politely.
7. It saves a note, the call status and the next follow-up to the lead in the CRM, and fills in fields such as the temperature
   and the need. What your team entered, and older notes, stay.

It does **not** send emails or Google Meet links. The note in the CRM asks the team to do that.
Callers who speak Marathi or Gujarati are answered in Hindi.

## Set up, once

You need Python 3.11 or newer. The commands are for Windows.

**1. Install.** Open Command Prompt in this folder and run:

```
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
```

**2. Fill in `.env`.** Every line in it has a comment. Ask the team for the keys, and never share this file.

| Lines | What they are for |
|---|---|
| `PLIVO_...` | The phone line, and the assistant's ears and voice |
| `LLM_API_KEY` | The AI that does the thinking (Groq) |
| `CRM_...` | The leads |
| `LIVE_...` and `CALL_ALL_LEADS` | Who may be called, and who approved it |
| `PUBLIC_BASE_URL` | The address from step 3 |

<a id="the-public-address"></a>
**3. Get a public address.** The phone company must be able to reach your computer during a call.

- Sign up at https://dashboard.ngrok.com and run `winget install Ngrok.Ngrok`.
- Run `ngrok config add-authtoken YOUR_TOKEN` with the token from the ngrok website.
- Run `ngrok http 8011` and copy the `https://...` address it shows into `.env` as `PUBLIC_BASE_URL`.

**4. Check that everything works.** No phone rings:

```
python main.py --check
```

## Use it

Open two Command Prompt windows in this folder:

- **Window 1:** `ngrok http 8011`. Leave it open.
- **Window 2:** `venv\Scripts\activate`, then one of these commands:

| I want to | Command | Does a phone ring? |
|---|---|---|
| Try a talk by typing | `python main.py --chat` | No |
| Call my own phone | `python main.py` | **Yes** |
| Call a lead at the follow-up time set in the CRM | `python main.py --watch` | **Yes**, at that time |
| Call the next lead that is waiting | `python main.py --crm` | **Yes** |
| Call every lead that is waiting | `python main.py --all` | **Yes** |
| Remind people of the orientation of today or tomorrow | `python main.py --remind` | **Yes**, those you pick |
| Try a reminder by typing | `python main.py --remind --chat` | No |
| See the figures of today's calls | `python report.py` | No |

Before a phone rings, the program asks you to type `yes`. Press **Ctrl+C once** to stop: a call that is running ends normally and
is saved first. If `LIVE_ALLOWED_NUMBERS` holds several numbers, add `--to NUMBER` to say which phone is yours.
More commands: [docs/details.md](docs/details.md#every-command).

**Who can be called?** With `CALL_ALL_LEADS=false`, only the numbers in `LIVE_ALLOWED_NUMBERS`. Use this for testing. With `true`,
every lead in the CRM except those marked DND.

### Test it with a lead from the CRM

1. Start `python main.py --watch` and type `yes`.
2. In the CRM, set the lead to **Call Back** with a follow-up time a few minutes from now. (**Scheduled** does not ring: it means
   a meeting with a colleague.)
3. The phone rings at that time. Afterwards the result is on the lead, and the full talk is in the folder `calls/`.

## Connect it to the CRM

- **Another CRM, such as the real one:** change the `CRM_...` lines in `.env`. The code stays the same.
- **A button in the CRM:** the CRM starts the calls through a small API (`python -m crm.service`). Each sales executive can have a
  button for their own leads. Everything the CRM developer needs is in [docs/api.md](docs/api.md).

## The files

```
main.py               The commands you type
workflow.py           One call from start to end, and who is called next
facts.yaml            Everything the assistant may say about the company
config.py             Reads the settings from .env
report.py             The figures of one day

brain/                THE THINKING
  agent.py              Works out what the caller means and what to say
  rules.py              Fixed safety rules, such as "don't call me again"

phone/                THE CALL
  caller.py             Rings the phone, and checks who may be called
  conversation.py       Whose turn it is to speak
  speech.py             Speech to text, and text to speech

crm/                  THE LEADS
  fetch.py              Reads the leads and picks who is next
  update.py             Saves the result to the lead
  fields.py             Fills in fields such as the temperature
  resolution.py         Picks the call status
  service.py            The API for the CRM's button

docs/api.md           For the developer of the CRM
docs/details.md       All commands, problems and how it behaves
tests/                Checks that need no phone, internet or CRM
```

| To change | Go to |
|---|---|
| What it knows about the company | `facts.yaml` |
| What it says and asks | `LINES` and `PROMPT` in `brain/agent.py` |
| Its voice | `PLIVO_VOICE_ID` in `.env` |

After a change, run these two. No phone rings:

- `python -m pytest` tests the program with a pretend AI. GitHub does the same on Linux at every push.
- `python check_talks.py` holds four short talks with the real AI and says what went wrong. It takes about 4 minutes and about 30 of
  the day's 300 free AI requests.

Something does not work? See [If something goes wrong](docs/details.md#if-something-goes-wrong).

## Safety

- Only people who agreed to an AI call may be called, and only during calling hours.
- "Don't call me again" ends the call, blocks the number and marks the lead in the CRM.
- It never makes up a price, promise or discount. If something is not in `facts.yaml`, a colleague answers it.
- What callers say is sent to Plivo and to the AI service.
- `.env` and `calls/` are private. Never put them on GitHub.

## Before real customers

- **A paid AI plan.** The free one is enough for about 10 calls a day.
- **A server** with a [fixed address](docs/api.md#the-address-for-plivo). A laptop must stay online for the whole call.
- **The rules for AI sales calls in India:** the consent of the people, and a number from the 140 series.
- **Answers from the company:** the turnover needed for Business Scale-Up Shastra and its modules, the hours per week for
  Productivity Shastra, and the batch dates. Until then a colleague answers these questions.
- **A check of the Hindi** by a native speaker.
