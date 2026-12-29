# Altus voice agent

An AI assistant that fetches a lead from the CRM, calls them in English or Hindi, understands their
business problem, answers from approved facts, agrees a follow-up, and updates the lead.

| File | What it does |
|---|---|
| `main.py` | The command: fetch, call, update |
| `crm_fetch.py` | Reads leads from the CRM and decides who is next |
| `caller.py` | Rings the phone through Plivo; decides who may be called |
| `conversation.py` | Listening, turn taking and interruptions during the call |
| `speech.py` | Speech to text and text to speech (Plivo) |
| `agent.py` | The reasoning: what the caller means and what to say |
| `rules.py` | Stop requests, and the check against invented prices and promises |
| `facts.yaml` | Everything the agent may say about the company |
| `crm_resolution.py` | Understands the call summary and picks the activity resolution |
| `crm_update.py` | Writes the result of the call to the CRM |
| `config.py` | Settings from `.env` |

## Set up (Windows)

Python 3.11 or newer is needed.

```
python -m venv venv
venv\Scripts\pip install -r requirements.txt
winget install --id Cloudflare.cloudflared
copy .env.example .env
```

Then fill in `.env`. It is private and never goes to GitHub, so ask the team for the keys or create your own.
`main.py --check` says what is still missing.

## Use

```
venv\Scripts\python main.py --chat     talk to the agent by typing; no phone, no cost
venv\Scripts\python main.py --check    test every service without calling
venv\Scripts\python main.py            call the number in LIVE_ALLOWED_NUMBERS
venv\Scripts\python main.py --crm      call the next CRM lead and update it afterwards
venv\Scripts\python crm_fetch.py       check the CRM key, list leads and the resolutions in use; changes nothing
venv\Scripts\python -m pytest          run the tests; no internet, phone or CRM is used
```

Each call is saved in `calls/`. If the CRM could not be updated, send the saved result again with
`python crm_update.py calls/<file>.json`; the note is never added twice.

## Carry on with the work

Make a branch for each change, run the tests, and open a pull request:

```
git switch -c my-change
venv\Scripts\python -m pytest
git push -u origin my-change
```

| To change | Look at |
|---|---|
| What the agent knows about the company | `facts.yaml` |
| How it talks and what it asks | `PROMPT` and `LINES` in `agent.py` |
| How long it waits, and when it can be interrupted | the constants in `Conversation` and `Listener` in `conversation.py` |
| The voice, and how names are pronounced | `PLIVO_VOICE_ID` in `.env`, `SAY_AS` in `speech.py` |
| What each CRM resolution means | `MEANINGS` in `crm_resolution.py` |

Try wording changes with `main.py --chat` first; it is free and nothing rings.

The first version of `caller.py`, a single file, is still in the history: `git show 1961ebb:caller.py`.

## Which lead is called

Fresh leads first, the newest at the top: no resolution, no follow-up, and not called by the agent before. Then leads
whose follow-up is due, the longest waiting first. `--lead ID` picks one yourself. Only leads whose number is in
`LIVE_ALLOWED_NUMBERS` can be called.

To practise with a dummy CRM, set `CRM_IS_TEST=true` and run `main.py --crm --stand-in`. It takes the next lead from
the CRM but rings your own phone. Set it back to `false` before using the real CRM.

## What is written to the CRM

A note with the outcome and summary, the activity resolution and the next follow-up. Name, phone, product, stage,
owner and BANT status are never changed.

The resolution is chosen by the AI model from the names in `CRM_RESOLUTIONS`, and the reason is added to the note.
Copy those names from the CRM's dropdown; the API does not list them. If none fits, it is left unchanged. Their
meanings are in `crm_resolution.py`. Some have side effects in the CRM: "Abandoned" releases the lead to the
unassigned pool, and so do ten "Call Back" in a row.

## Safety

- Only numbers in `LIVE_ALLOWED_NUMBERS` can ring, inside calling hours, after typing yes.
- The call opens by saying that it is an AI and that the call is transcribed.
- "Don't call me again" ends the call, blocks the number, and is marked on the CRM lead.
- A price, promise or discount that is not in `facts.yaml` is not spoken; a colleague confirms it instead.

## Limits

- Groq's free plan allows about 100 requests a day and 8,000 tokens a minute for each model, so the agent moves
  to the next model when one is busy. The last model in the list is clearly weaker.
- What callers say is sent to Plivo and Groq. Use the free plan with your own phone only, not with customers.
- Not confirmed by the company yet: BSS turnover range and modules, the PS fee, and batch dates. The agent does
  not answer these.
- The Hindi wording needs a review by a native speaker.
- Setting the activity resolution has been tested with a stand-in for the CRM, not yet on a real lead.
- Loud voices in the background can delay a reply by a few seconds.
