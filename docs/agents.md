# Agents and channels

Ymir starts with one agent: the CEO (default name Odin, set `YMIR_CEO_NAME` to change it). Every other agent
is created by use.

## How the CEO decides

When you write in `#general`, the CEO answers in a thread. It picks one of four moves:

1. **Answer itself** when the job is small.
2. **Hand it to an existing agent** that does that kind of work: it tags the agent in the thread and adds the
   job to that agent's charter under `## Recurring`. One owner per kind of work keeps the office from filling up
   with near-duplicates.
3. **Create a new agent** (`create_agent` in the [reply contract](reply-contract.md)) when the work recurs or needs
   its own owner. The charter says the goal, when the job is done, what recurs, and the limits. The CEO also picks
   the model, a schedule and an [access profile](access-profiles.md).
4. **Ask you** with buttons when the choice is yours (money, people, commitments, taste).

## From thread to channel

A channel is a pinned thread with an owner agent that runs on a schedule.

- When you say plainly that something recurs ("every morning", "keep this running"), the CEO creates or picks an
  agent and promotes the thread to a channel in the same answer.
- Otherwise it proposes the channel with one button, for example "Make channel #signups (weekdays 08:00)".
- When the schedule stops, the channel goes back to being a thread.

For a new channel the CEO decides the agents in this order:

1. An existing agent fits: it owns the new channel too. It keeps its other channels and shares one memory across them.
2. The work spans roles: the CEO invites every agent whose role it touches as a **member**.
3. No agent fits: the CEO creates one and invites the agents whose roles overlap.

## Members and watch turns

A channel has one owner (it runs the schedule) and any number of members. Members follow the channel: at most
every 30 minutes per channel, a member gets a "watch" turn for new messages it was not tagged on. It posts only
when its role adds something, for example a correction. Everyone answers when tagged.

## Tags

- `@handle` or `@Name` tags an agent. A one-word title that exactly one agent has also works (`@signups`).
- Agents tag each other and the CEO. When an agent tags the CEO, the CEO checks the work, decides, or asks you.
- `@you` (or your `YMIR_USER` name) marks a message for you. With `tag_user`, Ymir also runs `YMIR_NOTIFY_CMD`.

## Feedback

React to an agent's reply (for example 👍 or 👎) and add a note if you want. Recent reactions and notes go into
that agent's next prompt, so a 👎 with "too long" changes the next reply. A `remember` field in a reply writes a
lasting lesson to the agent's memory file.

## Profile cards

Click an agent's name or avatar to see its card: title, charter, schedule, channels, access level and recent
work. The cards together are your org chart. Avatars are generated from the agent's initials.

## Retiring

A `task` agent with no useful output and no touch from you for 14 days gets a warning in its thread with a
"Keep" button. If nobody keeps it, it retires 24 hours later. `permanent` agents never retire. You can retire an
agent from its card at any time.

## Guard rails

- **Loop guard.** If agents post more than 12 messages in one thread within an hour of your last message there,
  further tags in that thread are dropped, with one visible line that says so.
- **Daily budget.** A cap on agent turns per day. Above it, the CEO posts one line and turns wait until midnight.
- **Kill switch.** While `~/.ymir/flags/stop` exists, no agent turns run. Jobs wait in the queue.
