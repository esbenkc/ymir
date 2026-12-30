# Configuration

Ymir needs no config file. Everything has a default; environment variables change it.

## Environment variables

| Variable | Default | Meaning |
|---|---|---|
| `YMIR_HOME` | `~/.ymir` | Where all data lives (see below). |
| `YMIR_HOST` | `127.0.0.1` | Address the server binds to. Keep it local; see [Operating](operating.md) for remote access. |
| `YMIR_PORT` | `8080` | Port of the web server. |
| `YMIR_TOKEN` | unset | If set, the UI needs a one-time login link (`/login?token=...`), which sets a cookie. Set it before you expose the server to other machines. |
| `YMIR_URL` | `http://<host>:<port>/` | The public URL of your office, used in links that bridges and notifications send. |
| `YMIR_USER` | `You` | Your display name. Agents tag you as `@you` or by this name. |
| `YMIR_CEO_NAME` | `Odin` | The CEO agent's display name. |
| `YMIR_CEO_ACCESS` | `scoped` | The CEO agent's [access level](access-profiles.md): `read`, `scoped` or `full`. |
| `YMIR_DRIVER` | `claude` | `claude` or `mock`. See [drivers](drivers.md). |
| `YMIR_CLAUDE_BIN` | `claude` on PATH | Path to the Claude Code binary. |
| `YMIR_CLAUDE_ARGS` | unset | Extra arguments for every `claude -p` call, shell-split. Example: `--setting-sources project` loads only project-level Claude Code settings, not your user-level ones. |
| `YMIR_MAX_TURNS` | `8` | Agent turns that may run at the same time. |
| `YMIR_DAILY_TURNS` | `200` | Agent turns per day. Above it, turns wait until midnight. |
| `YMIR_NOTIFY_CMD` | unset | A shell command that gets a notification text on stdin when an agent tags you. See [bridges](bridges.md). |
| `YMIR_BRIDGES` | unset | Comma-separated bridge modules to load, for example `ymir.bridges.webhook`. |
| `YMIR_WEBHOOK_URL` | unset | Target URL of the example webhook bridge. |
| `YMIR_WHISPER_URL` | unset | A Whisper-compatible transcription server. Turns on voice notes. |
| `YMIR_VOICE_LLM_URL` | unset | Optional OpenAI-compatible chat endpoint that cleans up transcripts. |
| `YMIR_KEYBOX_ROOT` | `~/.config` | The only folder key boxes may write secrets to. |
| `YMIR_MOCK_SCRIPT` | unset | Mock driver: a JSON list of scripted turns (see [drivers](drivers.md)). |
| `YMIR_MOCK_FILE` | unset | Mock driver: a JSON file `{tag: text}` with scripted answers (tests). |
| `YMIR_MOCK_SPEED` | `0` | Mock driver: scale of the live-trace delays (0 = instant, 1 = readable). |
| `YMIR_UPDATE_CHECK` | unset | `1` = the update check is on, `0` = off. Default: on in the desktop app, off for `ymir serve`. `"update_check": false` in `settings.json` also switches it off. |
| `YMIR_UPDATE_FEED` | unset | Another address for the version feed, for a test or a mirror. `https` only; plain `http` only for this computer (`localhost`). Default: GitHub's `releases/latest` of `esbenkc/ymir`. |

## Files in `YMIR_HOME`

| Path | What it holds |
|---|---|
| `ymir.db` | Messages, threads, channels, agents (with charters), jobs, reactions. SQLite. |
| `context.db` | The shared context window: entries, summaries, a search index. |
| `ABOUT_ME.md` | Optional. Who you are and what you work on. Goes into every prompt. You write it. |
| `RULES.md` | Optional. Your house rules for agents. Goes into every prompt. You write it. |
| `agents/<handle>/memory.md` | Lessons an agent keeps (from `remember`). |
| `agents/<handle>/` | The agent's own folder: the only place a `scoped` agent may write. |
| `access/<handle>.json` | The agent's [access profile](access-profiles.md). Outside the agent's folder, so a `scoped` agent cannot edit its own. A `full` agent can edit any file you can. |
| `media/` | Files attached to messages, and thumbnails. |
| `avatars/` | Agent avatars (generated initials by default). |
| `traces/` | Raw transcripts of agent turns (gzip JSONL), for debugging. |
| `flags/stop` | The kill switch. While it exists, no agent turns run. |
| `notch.json` | The choices you made in Settings, and that the first-time card under the notch has been shown. Deleting it brings the defaults back, and the card shows one more time. |

Back up the whole folder to back up your office. Copy it to another machine to move it.

## Settings in the Mac app

Open Settings from the app menu or with Cmd-comma. A change acts at once. See [The notch](notch.md).

| Setting | Default | Meaning |
|---|---|---|
| `on` | `on with a notch, off without` | Shows or hides the notch. Takes effect at once and holds after a restart. |
| `hover` | `on` | on: resting the pointer on the notch opens it; off: only a click does |
| `key` | `off` | Option-Space opens and closes the notch from any app, and Option-Shift-Space opens the newest reply. |

## Defaults that are not settings yet

| What | Value | Where |
|---|---|---|
| Retire an idle `task` agent | after 14 days, plus 24 hours of grace | `store.RETIRE_DAYS` |
| Loop guard | 12 agent messages per thread per hour after your last message | `store.AGENT_TURNS_PER_HOUR` |
| Member watch turns | at most every 30 minutes per channel | `store.WATCH_GAP_S` |
| Turn timeout | 15 minutes (60 minutes for `full` access) | `worker.TURN_TIMEOUT` |
| Shared context budget | 80,000 tokens, compacted at 70% | `context.WINDOW_TOKENS` |
