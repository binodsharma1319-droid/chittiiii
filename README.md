# Chitti – a human-like AI regular for IRC

Chitti hangs out in your IRC channels and chats like a friendly, funny person:
it answers when spoken to, follows a conversation without needing its name in
every line, stays out of UNO games and other people's chats, welcomes
newcomers, gently calms things down when someone turns nasty, and remembers
only the last hour of conversation.

It ships with a small Flask web server so it can run as a Render web service
and be watched by UptimeRobot.

---

## 1. What's in the box

| File | What it does |
|---|---|
| `app.py` | Flask web server (`/`, `/health`, `/ping`) and starts the bot |
| `bot.py` | IRC connection, reconnecting, welcomes, admin commands, when-to-speak logic |
| `brain.py` | Mention detection, game/abuse cues, the AI briefing, reply clean-up |
| `ai.py` | Async client for any OpenAI-compatible AI provider |
| `memory.py` | Rolling one-hour conversation memory (in RAM only) |
| `storage.py` | Saved settings: activated channels and personality (SQLite or Postgres) |
| `config.py` | Every setting, with its default |
| `requirements.txt`, `Procfile`, `render.yaml`, `gunicorn.conf.py`, `.python-version` | Deployment |
| `.env.example` | All settings you can change, with comments |
| `tests/` | Automated tests (pretend IRC server + pretend AI) |

The IRC protocol is implemented directly on Python's `asyncio` (no third-party
IRC library), which keeps reconnecting, flood control and timing fully under
the bot's control. The AI is called with `httpx`.

---

## 2. The two things you must fill in

Both are entered as **environment variables** – never written into the code,
so they never end up on GitHub.

### `AI_API_KEY`  ← your AI key goes here

```
AI_API_KEY=YOUR_API_KEY_HERE
```

* **On Render:** your service → **Environment** → **Add Environment Variable** →
  key `AI_API_KEY`, value = your key.
* **On your own computer:** copy `.env.example` to `.env` and replace
  `YOUR_API_KEY_HERE`.

**Groq is built in as the default** (`https://api.groq.com/openai/v1`, model
`llama-3.3-70b-versatile`), so with a Groq key (`gsk_...`) you only need
`AI_API_KEY` and nothing else. To use another OpenAI-compatible provider, set
two more variables:

| Provider | `AI_BASE_URL` | Example `AI_MODEL` |
|---|---|---|
| Groq (default) | `https://api.groq.com/openai/v1` | `llama-3.3-70b-versatile` |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` |
| OpenRouter | `https://openrouter.ai/api/v1` | `openai/gpt-4o-mini` |

Check your provider's site for its current model names.

### `IRC_SERVER_PASSWORD`  ← the IRC password for Chitti

Set it the same way. Everything else about the connection is already built in:
server `irc.hybridirc.com` (port 6697, encrypted), nickname / username / real
name `Chitti`, main channel `#netcafe`, and it joins `#global`,
`#chatwithworld`, `#games` and `#netcafe`.

---

## 3. Put it on GitHub

1. Create a new **private** repository on GitHub.
2. Upload every file from this folder (keep the folder layout; the `tests`
   folder is optional but recommended).
3. Do **not** upload a `.env` file – `.gitignore` already blocks it.

## 4. Deploy on Render

**Easy way (Blueprint):** Render dashboard → **New** → **Blueprint** → choose
your repository. Render reads `render.yaml` and asks you for `AI_API_KEY`,
`IRC_SERVER_PASSWORD` and (optional) `DATABASE_URL`.

**Manual way:** **New** → **Web Service** → choose the repository, then:

| Setting | Value |
|---|---|
| Runtime | Python 3 |
| Build Command | `pip install -r requirements.txt` |
| Start Command | `gunicorn app:app -c gunicorn.conf.py` |
| Health Check Path | `/health` |
| Environment | `AI_API_KEY`, `IRC_SERVER_PASSWORD` (plus anything from `.env.example` you want to change) |

After the deploy, open `https://YOUR-RENDER-APP.onrender.com/health`. Within a
few seconds `"bot_connected"` should be `true`.

> **Keep exactly one worker.** `gunicorn.conf.py` already forces this. More
> workers would mean several Chittis fighting over the nickname. Don't add
> `--preload`.

### Persistent settings (`!activate`, `!actas`) on Render

Activated channels and the custom personality are saved in a small database so
they survive restarts. Where that database lives matters:

* **Render free plan:** the disk is wiped on every restart and deploy, so the
  default SQLite file is lost. Set `DATABASE_URL` to a Postgres connection
  string (for example a free database from Neon or Supabase, or a Render
  Postgres). Chitti creates its two small tables by itself.
* **Render paid plan:** either use `DATABASE_URL`, or attach a **Disk**
  (mount path `/var/data`) and set `DATA_DIR=/var/data`.
* **Your own computer / VPS:** nothing to do; the file `data/chitti.db` is kept.

Without either, Chitti still works – it simply starts again with only
`#netcafe` active and its default personality after a restart.

---

## 5. UptimeRobot

Render's free web services go to sleep after a while without web traffic,
which would disconnect Chitti. UptimeRobot visits the health page regularly,
which keeps it awake and tells you if it goes down.

1. Create a free account at <https://uptimerobot.com> and confirm your e-mail.
2. Click **+ New monitor**.
3. Monitor type: **HTTP(s)**.
4. Friendly name: `Chitti`.
5. URL: `https://YOUR-RENDER-APP.onrender.com/health`
6. Monitoring interval: **5 minutes**.
7. Choose how you want to be alerted (e-mail is fine) and click **Create monitor**.
8. Check it works: after a few minutes the monitor shows a green **Up**, and
   in Render's **Logs** you see no new "Connecting to…" lines (the service is
   staying awake).

`/health` answers `200` whenever the web app is alive – also while the bot is
in the middle of reconnecting to IRC – so the service is never put to sleep at
the worst moment. Look at `bot_connected` in the JSON for the IRC state:

```json
{
  "status": "ok",
  "bot_connected": true,
  "nickname": "Chitti",
  "uptime": 86400,
  "uptime_human": "1d",
  "active_channels": ["#netcafe"],
  "joined_channels": ["#chatwithworld", "#games", "#global", "#netcafe"],
  "last_irc_activity": "2026-01-01T12:00:00Z",
  "seconds_since_irc_activity": 3,
  "reconnects": 0,
  "ai_configured": true
}
```

UptimeRobot is a helper, not a guarantee: Chitti's own reconnect logic handles
IRC drops, and for round-the-clock reliability a paid Render plan is the
dependable option. `/ping` is an even lighter endpoint if you prefer it.

---

## 6. Commands

| Command | Who | What it does |
|---|---|---|
| `!activate #channel` | Admin | Let Chitti talk in a channel (`!activate` alone = this channel) |
| `!deactivate #channel` | Admin | Make Chitti quiet in a channel |
| `!channels` | Admin | Show active and quiet channels |
| `!actas <text>` | Admin | Give Chitti a personality, e.g. `!actas You are a funny, sarcastic Indian guy who loves technology and IRC culture.` |
| `!actas clr` | Admin | Back to the default personality |
| `!status` | Admin | Connection and AI status |
| `!help` | Everyone | Short help |

Commands are case-insensitive, work in any channel Chitti has joined (so an
admin can type `!activate #global` in `#global` itself), and are never passed
to the AI. Chitti never reacts to private messages.

A custom personality only changes Chitti's tone. The safety rules, the admin
list and the "you can't run commands" rule are added after it in every AI
request and cannot be overridden by `!actas` or by anything typed in chat.

## 7. Administrators

Admins are `Starboy`, `Sasha` and `Antonio` (`ADMIN_NICKS`). Because anyone
can take a free nickname, the nickname alone is not trusted when the network
can do better. `ADMIN_AUTH_MODE` controls this:

| Mode | An admin command is accepted when… |
|---|---|
| `auto` (default) | The network has NickServ → same as `registered`. No NickServ → same as `nick`. |
| `registered` | The nickname is on the admin list **and** the person is identified with NickServ for it (checked live with WHOIS). |
| `hostmask` | The nickname is on the list **and** `nick!user@host` matches one of `ADMIN_HOSTMASKS`, e.g. `Starboy!*@*.myisp.net`. |
| `both` | `registered` and `hostmask` together. |
| `nick` | Nickname only. Easiest, least safe. |

**HybridIRC has NickServ**, so by default each admin must have a registered
nickname and be identified (`/msg NickServ IDENTIFY password`) before using a
command. If not, Chitti answers "I can't confirm it's really you". If an
admin's NickServ account name differs from their nickname, list the account
names in `ADMIN_ACCOUNTS`.

## 8. How Chitti decides when to talk

1. **Its name** (`Chitti`, `@Chitti`, `hey chitti`, `chittiii`…) → answers.
2. **Generic words** (`bot`, `AI`, `AI bot`, `ChatGPT`, `assistant`) → the AI
   looks at the context and answers only if Chitti was really meant.
3. **Follow-ups** – for `FOLLOWUP_WINDOW` seconds after Chitti spoke, new
   messages are checked as possible continuations, from anyone, no name
   needed. When the chat clearly moves on, the window closes.
4. **Open questions, interesting remarks** – occasionally checked, only after
   a short pause in the chat, at most once per `AUTO_RESPONSE_COOLDOWN`.
5. **Possible abuse** – a quick pre-check flags candidates; the AI judges the
   context and gives at most one friendly reminder per `MODERATION_COOLDOWN`.
   Add local-language words to the pre-check with `ABUSE_HINT_WORDS`, or set
   `MODERATION_CHECK_ALL=true` to have every pause checked (uses more AI calls).

In every case the AI can answer "stay silent", and usually does when nobody
asked. Chitti stays out of it when: a game is running (a game bot such as
`[DrUno]` spoke, or people are sending game moves/commands), the channel is
moving fast, a message is addressed to someone else (`Bob: …`), or the
sender is on the ignore list.

**Ignored nicknames** (`IGNORED_NICKS`): nothing they write can trigger an
answer, a warning or a follow-up, and it is not kept as context.

**Welcomes:** five seconds after someone joins `#netcafe`, one of the ten
welcome lines is sent. No repeat for the same person within ten minutes, none
for Chitti itself or ignored nicknames, none if the person already left, and
none during a mass rejoin after a network split.

**Memory:** the last 60 minutes per channel, in RAM only, capped at 400
messages; the newest 30 are sent to the AI. Older messages are dropped
automatically and nothing about users is ever written to disk.

**When the AI is down** (timeout, rate limit, bad key, provider outage) and
someone was talking to Chitti, it says exactly:

> Ahh, wait, wait, wait… my brain just froze :)

Technical details go only to the Render log. For unprompted remarks it simply
stays silent instead.

## 9. Connection behaviour

* Reconnects automatically with growing delays (5 s, 10 s, 20 s … up to 5
  minutes, with a little randomness), and starts over at 5 s after a stable
  connection.
* Pings the server every minute; a silent link is dropped and re-opened.
* If `Chitti` is taken it uses `Chitti_`, `Chitti__`, … without
  disconnecting, and keeps trying to get the real nickname back: every minute,
  the moment the holder leaves, and straight away if the network renames it.
* **NickServ password:** type it on the last line of `nickserv_password.txt`
  (keep the repository private) or set `NICKSERV_PASSWORD` in Render. With it,
  Chitti frees its name and removes an old copy (`RELEASE` / `REGAIN`, the
  commands HybridIRC's NickServ has), switches back to `Chitti` and identifies.
  It identifies again whenever NickServ asks. NickServ's answers appear in the
  log with the password hidden; if NickServ refuses the password, Chitti stops
  sending it until you fix the file and redeploy.
* **Who made Chitti:** asked who created or developed it, Chitti answers
  "Antonio" (`CREATOR_NAME` changes the name).
* Rejoins after a kick and retries channels it could not join.
* Outgoing lines are paced so the server never sees a flood; long replies are
  shortened and split safely (emoji and other UTF-8 included).

## 10. Run it on your own computer

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # then edit .env
python app.py               # http://localhost:10000/health
```

Run the tests:

```bash
pip install -r requirements-dev.txt
python -m pytest tests -q
```

## 11. Troubleshooting

| What you see | What to do |
|---|---|
| Chitti only says "my brain just froze" | Look at the Render log. `auth` = wrong `AI_API_KEY`; `not_found` = wrong `AI_BASE_URL` (a missing model is replaced automatically with one your account has); `rate_limit` = provider limit or no credit. |
| "I can't confirm it's really you" | Identify with NickServ, or change `ADMIN_AUTH_MODE` (section 7). |
| `bot_connected` stays `false` | Check the log for the reason (wrong password, banned, network). It keeps retrying by itself. |
| Settings reset after a restart | Set `DATABASE_URL` or attach a disk (section 4). |
| Chitti talks too much / too little | Raise or lower `AUTO_RESPONSE_COOLDOWN`, `CHIME_PROBABILITY`, `FOLLOWUP_WINDOW`. |
| Two Chittis online | Something started a second copy – keep one Render instance and one worker. |
