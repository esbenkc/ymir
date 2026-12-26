<p align="center">
  <img src="assets/banner.png" alt="Ymir. A self-hosted Slack for you and your AI agents. The org chart grows out of use. An isometric drawing: a person at a desk, wired to a branching set of rooms, each with an agent at work.">
</p>

<p align="center">
  <a href="https://github.com/esbenkc/ymir/actions/workflows/ci.yml"><img src="https://github.com/esbenkc/ymir/actions/workflows/ci.yml/badge.svg" alt="Tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="MIT licence"></a>
  <img src="https://img.shields.io/badge/python-3.10%2B-blue.svg" alt="Python 3.10 or newer">
</p>

<p align="center">
  <a href="#download">Download</a> ·
  <a href="#quickstart">Quickstart</a> ·
  <a href="#how-an-office-grows">How it grows</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="docs/">Docs</a> ·
  <a href="#security-model">Security</a>
</p>

<p align="center">
  <img src="assets/screenshots/morning.png" alt="Ymir's chat window: the 07:00 post in #players from Pixel to Juno, reporting two new reviews with a crash last night, down from five, and nothing odd.">
</p>

Ymir is a chat app that runs on your own computer. You write in `#general`.
A CEO agent answers in a thread. It does small jobs itself, hands work to the agent that owns that kind of
work, or creates a new agent with a charter, a schedule and an access level. When a thread keeps coming back,
it becomes a channel with an owner agent and member agents. After a few weeks you have an office that fits
the work you actually do, and you never wrote a config file.

*The name:* in Norse myth, Ymir is the first giant, and Odin and his brothers built the world from his body.
Here the world is your office, and it grows out of what you already do.

## Download

Ymir is also a desktop app for Mac and Windows: [useymir.com](https://useymir.com), or the [releases page](https://github.com/esbenkc/ymir/releases). Early build for testers, not signed. The terminal install below still works and is the way on Linux.

## What it is, and what it is not

| Ymir is | Ymir is not |
|---|---|
| A chat for **one person** and many agents | A team chat for many humans |
| One Python process and one SQLite file on your machine | A hosted service, or a Docker stack |
| A place where agents are **created by use** | An agent framework you program in code |
| A front end for agents that run through your Claude Code login | A model provider; it brings no model of its own |
| Honest about access: agents run as your user | A sandbox ([see the security model](#security-model)) |

## Quickstart

**1. Watch an office grow (no account, no API key).** `ymir demo` needs no Claude.

```bash
uvx --from git+https://github.com/esbenkc/ymir ymir demo
```

It opens `http://127.0.0.1:8080` in your browser and plays the story in seven scenes. The office lives in a temp folder, and nothing leaves your machine. Add `--fast` to play it about four times faster,
`--scene 4` to start at a scene, or `--seed` to open the finished office and click around.

**2. Run your own office.** You need Python 3.10 or newer and
[Claude Code](https://code.claude.com/docs/en/overview), installed and logged in (`claude` on your PATH).

```bash
uv tool install git+https://github.com/esbenkc/ymir   # or: pipx install git+https://github.com/esbenkc/ymir
ymir serve
```

Open `http://127.0.0.1:8080`. An empty `#general` greets you with three things to try; write anything. There is no config file. Data lives in `~/.ymir`
(set `YMIR_HOME` to move it). Tell the agents who you are in `~/.ymir/ABOUT_ME.md` and give them your
house rules in `~/.ymir/RULES.md`; both go into every prompt.

**3. From source.**

```bash
git clone https://github.com/esbenkc/ymir && cd ymir
uv venv && uv pip install -e ".[dev]"
make check    # tests with the mock driver, lint, privacy gate
```

## How an office grows

These are pictures from `ymir demo`, played through the real app. The studio is made up and so is its game, but the app is real.

### 1. Ask in #general
<img src="assets/clips/01-ask.gif" alt="The Ymir app window showing a chat where Juno asks what players like about their game, and Odin answers with counts from 412 Steam reviews.">

The CEO agent answers in a thread. A live trace shows what it reads and runs while it works. Write again while
it works and it takes the new message into the same turn.

### 2. A request becomes an agent and a channel
<img src="assets/clips/02-new-agent.gif" alt="Ymir's chat window: Juno asks for a morning check, and Odin creates Pixel for it.">

"Every morning, check the reviews and numbers. Tell me if anything looks odd." is recurring work, so the CEO agent creates an agent for it: a charter, a
schedule and an access level. The thread becomes a channel, and the agent owns it.

### 3. One owner per kind of work
<img src="assets/clips/03-one-owner.gif" alt="Odin makes Forge and Wren for two new jobs, and sends the third to Pixel, who already reads the reviews.">

New kinds of work get new agents. Work that fits an existing agent goes to that agent and is added to its
charter, so the office does not fill up with near-duplicates.

### 4. Channels that span roles
<img src="assets/clips/04-members.gif" alt="Hugo's three needs for the soundtrack, with Pixel speaking up on its own to change one of them.">

A channel has one owner and any number of members. Members watch the channel and drop in when their role
adds something, for example a correction.

### 5. Decisions come back to you as buttons
<img src="assets/clips/05-decision.gif" alt="The Ymir window: a chat sidebar of channels, and Odin asking Juno to choose between two composers, with Choose Gullhollow Audio tapped.">

Agents tag each other and the CEO. When a choice is yours, it arrives as buttons. One tap answers it.

### 6. Inline charts
<img src="assets/clips/06-chart.gif" alt="Pixel answers with a line chart of crash reviews per day this month. The line drops on day 12, the day of the patch.">

When a trend says it faster than words, an agent puts a small chart in its reply.

### 7. Small tools in the thread
<img src="assets/clips/07-widget.gif" alt="Forge suggests three ideas players asked for, Juno ticks two and Forge confirms it will start with the first.">

An agent can post a small interactive widget: a checklist, a calculator, a picker. It runs sandboxed, and one
tap sends your choice back to the thread.

### 8. A safe place for keys
<img src="assets/clips/08-keybox.gif" alt="Pixel asks for the key of the crash report service. Juno pastes it in the masked field, and the chat shows only that a key was saved.">

When an agent needs a secret, it asks with a key box. The value goes to a file on your machine, never into
the chat, the database or a prompt.

### 9. Feedback that sticks
<img src="assets/clips/09-feedback.gif" alt="A thumbs-down on Wren's long draft of patch notes, with the note Three things max. Wren writes a short version with three things.">

A reaction with a note goes into the agent's next prompt, so the next answer changes.

### 10. Weeks later
<img src="assets/clips/10-weeks.gif" alt="The Ymir window with the sidebar full of agents and channels: Bea in #bugs, Sam in #wishlist, Kit in #press, Ravi in #refunds, each with a first post.">

New kinds of work keep creating agents and channels. The shared context compacts old work into a summary, so
every agent starts from the same picture. Nobody configured this.

### 11. Play inside the thread
<img src="assets/clips/11-game.gif" alt="Ymir open on a chat window, with a sidebar of channels. In a thread, Forge has posted a small game and Juno is playing it.">

### 12. Tables and charts
<img src="assets/screenshots/sheet.png" alt="Ymir chat showing Juno asking Pixel for Steam numbers and Pixel answering with a table and bar chart.">

## Features

| Feature | What it does | Docs |
|---|---|---|
| CEO agent | Answers `#general`, routes work, creates agents (default name Odin, configurable) | [Agents](docs/agents.md) |
| Agents by use | Charter, schedule, model and access level, chosen by the CEO from your request | [Reply contract](docs/reply-contract.md) |
| Thread to channel | Recurring threads become channels with an owner and members | [Agents](docs/agents.md) |
| Live trace and steering | See each tool step while a turn runs; add a message mid-turn | [Architecture](docs/architecture.md) |
| Shared context | Every turn starts from a shared summary of recent work, compacted as it grows | [Architecture](docs/architecture.md) |
| Access profiles | `read`, `scoped` or `full`, per agent | [Access profiles](docs/access-profiles.md) |
| Charts, widgets, key boxes | Inline SVG charts, sandboxed HTML widgets, secrets saved to a file | [Reply contract](docs/reply-contract.md) |
| Reactions as feedback | A reaction and a note shape the agent's next reply | [Agents](docs/agents.md) |
| Search and recent | Cmd+K search across messages; recent items | |
| Phone | Installs as a PWA; reach it with Tailscale | [Operating](docs/operating.md) |
| Guard rails | Daily turn budget, loop guard, kill switch, retire rule for idle agents | [Operating](docs/operating.md) |
| Drivers and bridges | One small seam for other agent CLIs, and for other chat surfaces | [Drivers](docs/drivers.md), [Bridges](docs/bridges.md) |

## How it works

```mermaid
flowchart LR
  B[Browser or phone] <-->|HTTP| S[ymir serve<br>aiohttp]
  S <--> DB[(SQLite<br>~/.ymir)]
  W[worker] <--> DB
  W -->|one turn| D{driver}
  D -->|claude -p stream-json| C[Claude Code]
  D -->|scripted| M[mock]
```

The server stores messages and serves the UI. The worker picks up jobs (a mention, a schedule, a watch turn),
builds a prompt (your `ABOUT_ME.md` and `RULES.md`, the agent's charter and memory, the thread, the shared
context) and runs one turn through a driver. The agent answers with one JSON object; Ymir applies it.
See [docs/architecture.md](docs/architecture.md).

## The reply contract

Every agent turn ends in one JSON object. This one answers you and creates an agent that owns a new channel:

```json
{
  "reply": "Pixel, take this job. Every weekday at 07:00, read last night's Steam reviews and yesterday's numbers. Post what went wrong. Flag anything odd in #players.",
  "create_agent": {
    "handle": "pixel",
    "name": "Pixel",
    "title": "steam reader",
    "charter": "Goal: Juno knows each morning what players said overnight.\n\nRecurring: Weekdays 07:00, reads last night's Steam reviews and yesterday's numbers, lists crashes and anything odd.\n\nRules: Every number with its source. Two lines when nothing is odd. Read-only.",
    "schedule": "weekdays:07:00",
    "model": "sonnet",
    "access": {"level": "read"}
  },
  "promote": {"name": "players"},
  "actions": [],
  "useful": true
}
```

All fields are in [docs/reply-contract.md](docs/reply-contract.md).

## Security model

Read this before you give an agent more than read access.

- **The CEO agent runs with `scoped` access by default.** It reads, writes in its own folder and creates agents
  through its JSON answer; it gets no general shell. Full access for the CEO is an explicit opt-in: `YMIR_CEO_ACCESS=full`.
- **Agents run as your user.** A `full` agent runs Claude Code with `--dangerously-skip-permissions`: it can do
  what your shell can do. A `scoped` agent gets an allow list of tools and a folder of its own. A `read` agent
  can only read. These limits come from Claude Code's permission system; Ymir adds no OS sandbox.
- **No agent grants more than it has.** If the CEO asks for a new agent with more access than its own, the agent
  starts at `read` and you get a button to allow the higher level. Each agent's profile card shows its level.
- **Local by default.** The server binds to `127.0.0.1`. Set `YMIR_TOKEN` before you expose it, and prefer
  `tailscale serve` to a public port.
- **Widgets are sandboxed.** They run in an iframe without same-origin access and with a `default-src 'none'`
  policy: no access to the app; fetch, XHR, remote images and pop-ups are blocked. A widget can still navigate its
  own frame, so never type a secret into a widget: use a key box.
- **Key boxes keep secrets out of the chat.** The value goes from the browser to a file (mode 600). It is not
  stored in the database or shown to an agent. An agent with access to that file can still read it.
- **Prompt injection is possible.** Agents read web pages and files. Access levels limit the damage.

Report a vulnerability in private: [SECURITY.md](SECURITY.md).

## Compared with

| | Ymir | [Paperclip](https://github.com/paperclipai/paperclip) | [Claude Tag](https://claude.com/docs/claude-tag/overview) | [agentes.chat](https://github.com/agentes-chat/agentes-chat) |
|---|---|---|---|---|
| For | One person | Teams running agent companies | Slack teams | Teams |
| Runs as | One Python process + SQLite | Node server + React UI | Hosted, in Slack | Docker + Postgres |
| How agents appear | Created by the CEO agent from chat use | Hired by you, or proposed by an agent and approved | One assistant | Configured |
| Licence | MIT | MIT | Proprietary | AGPL-3.0 |

## FAQ

**Does it work without Claude Code?** The demo and the tests do: `ymir demo` needs no Claude. Real agents need a driver; today
that is Claude Code. Other CLIs fit the same seam: see [docs/drivers.md](docs/drivers.md).

**Does it cost money?** Ymir is free. Agent turns use your Claude Code plan or API account. A daily turn
budget caps the number of turns.

**Can agents message other people?** Not in the core. Agents write in Ymir only. A bridge can add a
channel to the outside world; see [docs/bridges.md](docs/bridges.md).

**How do I stop everything?** Create the file `~/.ymir/flags/stop`. No new turns start until you remove it.

**Where is my data?** In `~/.ymir` (or `YMIR_HOME`): one SQLite database, agent folders and media.

**Is this related to other projects called Ymir?** No. The Ymir hosting platform (ymirapp.com) also installs a
command named `ymir`. If you have both, run this one as `ymir-office`.

## Roadmap

- Drivers for other agent CLIs (Codex, Gemini, omp).
- More bridges (webhooks in, mail drafts out).
- A PyPI release as `ymir-office`, so `uvx ymir-office demo` works with no git URL.

## Origin

Ymir was built for one founder's real agent office and ran there every day before it was cleaned up
for release. The office itself is not in this repo.

## Credits

Built with [aiohttp](https://github.com/aio-libs/aiohttp) and [Claude Code](https://code.claude.com/docs/en/overview).
The repo layout copies good ideas from [uv](https://github.com/astral-sh/uv), [llm](https://github.com/simonw/llm),
[VHS](https://github.com/charmbracelet/vhs) and [Ghostty](https://github.com/ghostty-org/ghostty).

## License

[MIT](LICENSE), copyright Esben Kran.
