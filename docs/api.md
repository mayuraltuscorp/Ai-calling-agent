# Connecting the CRM: the API

For the developer who connects the agent to the CRM. The agent is a separate program. The CRM tells it to start, and the
agent does the rest: it reads the leads from the CRM, calls them one after another, and saves each result to the lead.

- [Start the program](#start-the-program)
- [Requests](#requests)
- [A button for every sales executive](#a-button-for-every-sales-executive)
- [Reminders before an orientation](#reminders-before-an-orientation)
- [Start from the lead, without a button](#start-from-the-lead-without-a-button)
- [What the state looks like](#what-the-state-looks-like)
- [Example](#example)
- [What the CRM must offer](#what-the-crm-must-offer)
- [Leads that somebody referred](#leads-that-somebody-referred)
- [Which leads are called](#which-leads-are-called)
- [The address for Plivo](#the-address-for-plivo)
- [Keep it running on a Linux server](#keep-it-running-on-a-linux-server)

## Start the program

Set it up as in the [README](../README.md), fill in `AGENT_KEY` in `.env`, then:

```
python -m crm.service
```

It listens at `http://127.0.0.1:8000`, so only programs on the same machine can reach it. If the CRM runs in a container,
set `AGENT_HOST=0.0.0.0` and keep port 8000 closed to the internet.

## Requests

Every request needs the header `Authorization: Bearer <AGENT_KEY>`. Send them from the CRM's server, never from the
browser, or everyone who opens the page can read the key. The CRM decides who may press the button.

| Request | Body | What it does |
|---|---|---|
| `GET /api/leads` | | Who would be called now, and how many are left out for which reason. Calls nobody |
| `POST /api/run` | `{"agreed": true, "most": 10}` | Calls everyone who is waiting. `most` is optional |
| `POST /api/remind` | `{"agreed": true, "lead_ids": ["..."]}` | [Reminds people](#reminders-before-an-orientation) of tomorrow's orientation |
| `POST /api/stop` | | Ends the run after the call that is running |
| `POST /api/call` | `{"lead_id": "...", "agreed": true}` | Calls one lead |
| `POST /api/end` | | Hangs up the call that is running. A run goes on with the next lead |
| `GET /api/state` | | What is happening now. Ask every 2 seconds while a call runs |

Every request can also carry `"user"`, and `run` can carry `"lead_ids"`. See the next section.

`agreed` states that these people agreed to an AI call that is transcribed. Without it nothing is called.

`run` and `call` answer `{"ok": true}` at once and work in the background. Errors come as `{"detail": "..."}`:

| Code | Meaning |
|---|---|
| 400 | `agreed` is missing |
| 401 | Wrong or missing key |
| 409 | This user already has a call or a run, or there is nothing to stop or to end |
| 422 | The body is not right, for example no `lead_id`, or a `user` without `lead_ids` |
| 502 | The CRM did not answer |

## A button for every sales executive

One agent serves the whole team. Each executive starts it from their own list of leads and only sees their own calls.

1. The executive ticks leads in the CRM, or chooses all of their own, and presses the button.
2. The CRM's server sends the id of the **logged-in user** and the chosen leads:

   ```
   POST /api/run    {"agreed": true, "user": "2f4db0ec-...", "lead_ids": ["1cc89a84-...", "077ff99e-..."]}
   ```

3. While it runs, the CRM shows `GET /api/state?user=2f4db0ec-...`.
4. `POST /api/stop` and `POST /api/end` with `{"user": "2f4db0ec-..."}` act on this user's calls only.

What to know:

- **`user`** is the id that the lead has in `assigned_to`. Take it from the login session on the server. If the browser could send
  it, one executive could act as another.
- **Only their own leads are called.** The agent looks up `assigned_to` itself and leaves out everyone else's leads.
- **`lead_ids`** may hold up to 500 leads, also ones that are not due. The agent [picks who is called](#which-leads-are-called) and
  says in `left_out` why the others are not. To call a handled lead again, use `POST /api/call`, which takes `user` too.
- **There is one phone line.** When several people start, nobody is refused: they take turns, call by call. Whoever waits has the
  stage `waiting`, and `ahead` says how many calls come first. A call takes about 4 minutes.
- **The key in `CRM_API_KEY` must read and write the leads of everyone** who gets a button. A key that is bound to one user only
  reaches that person's leads. An admin can create a key by service.
- Without `user`, everything works for the whole list of the key, as described above.

## Reminders before an orientation

On the day before a PSO or BSSO, and on the day itself, a short call can remind the people who registered:

```
POST /api/remind    {"agreed": true, "user": "2f4db0ec-...", "lead_ids": ["1cc89a84-...", "077ff99e-..."]}
```

- `lead_ids` is required: only people who registered for this orientation or agreed to come, because only the CRM user knows that.
  The call treats them as registered. Leads that are not in the stage `Pre PSO` or `Pre BSSO` of that
  orientation are not called.
- It runs like `POST /api/run`: watch it with `GET /api/state`, stop it with `POST /api/stop`.
- The date comes from `facts.yaml`. On other days nobody is called, and `ended` says which date comes next.
- Only a note is written: "Will attend" or "Cannot attend, please offer another date".

## Start from the lead, without a button

For testing, or until the button exists. `python main.py --watch` looks at the leads every 15 seconds and does not need the API.
There are two ways to ask for a call.

**A follow-up time.** Nothing has to be prepared in the CRM. Set the resolution "Call Back" and a follow-up time a few minutes from now.
The phone rings when that time comes, once. A lead that was due before the program started is not called until it gets a new time. This works
only while `CALL_ALL_LEADS=false`, for the numbers in `LIVE_ALLOWED_NUMBERS`, because salespeople set follow-ups for themselves too.

**A field.** A CRM admin creates one lead field, called **AI Call**, with these four options:

| Option | Who sets it | Meaning |
|---|---|---|
| `Call now` | A person | Call this lead. The person has agreed to an AI call that is transcribed |
| `Calling` | The agent | The call is being prepared or is running |
| `Done` | The agent | The call is over. Resolution, follow-up and note are on the lead |
| `Not called` | The agent | Nobody was called. A note on the lead says why |

- A lead that was called before can be called again this way. DND leads, blocked numbers, calling hours and `LIVE_ALLOWED_NUMBERS`
  count as always.
- If a lead stays on `Calling` although no call is running, the program was closed in the middle. Set `Call now` again.
- The program reads the whole list of the key each time. That suits the leads of a few people. For the whole team, use the button.
- Do not run it together with `python -m crm.service` on the same computer: both use port 8011.
- If the field has another name, put its beginning in `CRM_CALL_FIELD` in `.env`. The default is `ai_call`.

## What the state looks like

```json
{
  "stage": "talking", "ahead": 0,
  "lead_id": "1cc89a84-...", "name": "Asha Sharma",
  "step": "Ringing...",
  "problem": "",
  "talk": [{"speaker": "agent", "text": "Hello Asha, ..."}, {"speaker": "caller", "text": "yes tell me"}],
  "result": null,
  "run": {
    "total": 12, "called": 3, "most": null, "stopping": false, "ended": "",
    "left_out": {"do not call": 4, "follow-up is later": 2},
    "calls": [{"lead_id": "...", "name": "...", "problem": "", "result": {"outcome": "...", "resolution": "..."}}]
  }
}
```

- `stage` is `idle`, `waiting` (for the line), `preparing`, `ringing`, `talking`, `saving`, `finished` or `failed`. The reason is in `problem`.
- `result` belongs to the last call: `outcome`, `interest`, `summary`, `resolution`, `follow_up_at`, `email`,
  `email_confirmed`, `seconds`, and `saved`, which says what was written to the CRM.
- `run` is `null` for a single call. `ended` says how the run ended, for example `Done: 12 of 12 called.`

The state is kept in memory. After a restart it is `idle`; the results are in the CRM and in the folder `calls/`.

## Example

```
curl -X POST http://127.0.0.1:8000/api/run -H "Authorization: Bearer $AGENT_KEY" -H "Content-Type: application/json" -d '{"agreed": true}'
curl http://127.0.0.1:8000/api/state -H "Authorization: Bearer $AGENT_KEY"
```

From a server route in the CRM:

```js
const answer = await fetch("http://127.0.0.1:8000/api/run", {
  method: "POST",
  headers: { Authorization: `Bearer ${process.env.AGENT_KEY}`, "Content-Type": "application/json" },
  body: JSON.stringify({ agreed: true }),
});
```

A run ends when nobody is waiting any more. To pick up follow-ups later in the day, start a run again, for example every hour.

## What the CRM must offer

The agent uses the Marketplace Leads API. To move from the test CRM to the real one, change these lines in `.env`:

| Setting | Meaning |
|---|---|
| `CRM_BASE_URL` | The address of the API, ending in `/api/marketplace` |
| `CRM_API_KEY` | A key that can read and write leads |
| `CRM_SERVICE` | The lead lists to call from, comma separated. Empty: every list the key can read |
| `CRM_RESOLUTIONS` | Every activity resolution the agent may set, spelled exactly as in the CRM |
| `CALL_ALL_LEADS` | `true`: every lead may be called. `false`: only the numbers in `LIVE_ALLOWED_NUMBERS` |

These requests are used: `GET leads`, `GET leads/{id}`, `GET leads/{id}/notes`, `PATCH leads/{id}` with `custom_data` ([these fields](details.md#what-is-written-to-the-crm)), `resolution_name`,
`follow_up_at` or `email`, and `POST leads/{id}/notes`. Test the connection with `python -m crm.fetch`, which changes nothing.

## Leads that somebody referred

The agent asks every lead for their name first: "Am I speaking with Rahul Sharma?" The lead in the CRM decides what comes next:

| Custom field of the lead | What the agent does with it |
|---|---|
| `introducer_name...` | The ambassador or person who referred them. Filled: the agent says who gave the reference. Empty: the normal cold call |
| `nature_of_business...` | The agent does not ask what the business does. It asks which software they use and how they work |
| `company_name...` | Named in that question |

The CRM adds a code to these names, for example `introducer_name_f9cd6d`. Only the beginning counts, so another code needs no change.
The referrer may also be in a field that begins with `referred_by`, `reference_name` or `ambassador_name`. For any other field, put
its name in `CRM_REFERRER_FIELDS` in `.env`. A lead without a name hears the opening without the question.
If the introducer is CA Manan Vasa, the agent says that he leads Altus Corp. The introducer is only named after the right person has
answered. These names are not sent to the AI provider.

## Which leads are called

Fresh leads first, the newest at the top. Then leads whose follow-up is due. Everyone else is left out:

- marked DND or "do not call", on any lead with the same phone number
- assigned to somebody else, if the request names a `user`
- a follow-up that is later, or a meeting with a colleague (resolution "Scheduled")
- handled already
- no Indian mobile number, or the same phone number as another lead

A run also stops by itself when calling hours end, or when two calls in a row cannot start. If the CRM does not take a
result, the result is kept and sent at the start of the next run, and that person is not called again meanwhile.

## The address for Plivo

During a call, Plivo must reach the agent over https. This is a second port, **8011**, and the only one that may be public.
Its addresses are secret and change with every call. Give it a fixed https address in one of these ways, and set that
address as `PUBLIC_BASE_URL` in `.env`:

- **A path on the CRM's own domain.** With nginx, and `PUBLIC_BASE_URL=https://crm.example.com/agent`:

  ```nginx
  location /agent/ {
      proxy_pass http://127.0.0.1:8011/;
      proxy_http_version 1.1;
      proxy_set_header Upgrade $http_upgrade;
      proxy_set_header Connection "upgrade";
      proxy_read_timeout 600s;
  }
  ```

- **A Cloudflare tunnel** from an address such as `https://agent.example.com` to `http://127.0.0.1:8011`.
- **ngrok**, for testing on a laptop. See the [README](../README.md#the-public-address).

## Keep it running on a Linux server

`/etc/systemd/system/voice-agent.service`, with your own path and user:

```ini
[Unit]
Description=Altus voice agent
After=network-online.target

[Service]
WorkingDirectory=/opt/voice-agent
ExecStart=/opt/voice-agent/venv/bin/python -m crm.service
User=voice-agent
Restart=always
TimeoutStopSec=600

[Install]
WantedBy=multi-user.target
```

Then `systemctl enable --now voice-agent`. When it is stopped, it first lets the running call end and saves its result.
That is what `TimeoutStopSec` is for.
