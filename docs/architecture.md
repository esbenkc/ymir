# Architecture

Ymir is one Python package with one dependency (aiohttp) and a vanilla JavaScript UI with no build step.

```mermaid
flowchart LR
  B[Browser or phone] <-->|HTTP, long polling| S[server<br>ymir/server.py]
  S <--> DB[(ymir.db<br>SQLite)]
  W[worker<br>ymir/worker.py] <--> DB
  W --> A[agents<br>ymir/agents.py]
  A --> L{driver<br>ymir/llm.py}
  L -->|claude -p stream-json| C[Claude Code]
  L -->|scripted| M[mock]
  W <--> X[(context.db<br>shared context)]
```

`ymir serve` runs the server and the worker in one process. `ymir serve --no-worker` and `ymir worker` split
them, for example to restart one without the other.

## The parts

| Module | Job |
|---|---|
| `store.py` | The SQLite contract: messages, threads (two levels deep), channels, members, agents, jobs, reactions. |
| `server.py` | The HTTP API and the static UI. Binds `127.0.0.1:8080` by default. |
| `worker.py` | The loop that claims jobs and runs agent turns, the schedules, the retire rule, the budget, the kill switch. |
| `agents.py` | Builds the prompt for a turn, parses the agent's JSON answer and applies it. |
| `llm.py` | The driver seam. `claude` (default) and `mock`. |
| `stream.py` | The `claude -p --output-format stream-json` runner: the live trace and steering. |
| `context.py` | The shared context window and its compaction. |
| `focus.py`, `recent.py`, `find.py` | Focus threads, the recent list, Cmd+K search. |
| `keybox.py` | Key boxes: secrets from the browser to a file, never to the database or a prompt. |
| `voice.py` | Optional voice notes through a Whisper-compatible server (`YMIR_WHISPER_URL`). |
| `demo.py` | `ymir demo`: an empty office plus a scripted story on the mock driver. |
| `bridges/` | The extension point for other surfaces. |
| `static/` | The UI: `index.html`, `app.js`, `lib.js`, `app.css`, the PWA files. |

## One turn, step by step

1. You post in `#general` (or tag an agent, or a schedule comes due, or a channel member's watch turn is due).
   The server stores the message and queues a job.
2. The worker claims the job and posts a placeholder reply with status "working".
3. `agents.py` builds the prompt: `ABOUT_ME.md` and `RULES.md` from your home folder, the general rules, the
   agent's charter, access and memory, the channels it belongs to, recent reactions to its replies, the shared
   context and the thread.
4. The driver runs the turn. With `claude`, each tool step and the reply so far go to the placeholder about every
   0.6 seconds, so the UI shows a live trace. A new message from you in the same thread during the turn is passed
   to the running turn (steering).
5. The agent ends with one JSON object ([the reply contract](reply-contract.md)). `agents.py` parses it and applies
   it: the reply text, buttons, a new agent, a promotion to a channel, a schedule, files, embeds, memory.
6. The turn's summary goes into the shared context, so the next turn of any agent starts from it.

## Threads and channels

Threads go two levels deep. A channel is a pinned thread with an owner agent that runs on a schedule, plus any
number of member agents. When the schedule stops, the channel goes back to being a thread.

## Shared context

Every finished turn adds one entry (who, which thread, the ask, the answer, what it did) to `context.db`. Every
new turn starts from the newest summary plus the newer entries. When the window passes 70% of its budget, the
worker folds the oldest entries into a new summary and keeps the newest part word for word. Nothing is deleted:
old entries stay searchable.

## Why polling and SQLite

One person, one machine. SQLite in WAL mode handles the load, and plain HTTP long polling (`/api/wait`) works through any proxy,
including `tailscale serve`, with no websocket setup.
