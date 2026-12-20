# Changelog

All notable changes to this project are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Before 1.0, a minor version can change the data format.

## [Unreleased]

## [0.1.0] - 2026-12-19

First public release.

### Added

- A self-hosted chat for one person and their agents: `#general`, threads, channels, reactions, search
  (Cmd+K), recent items, a phone-friendly PWA.
- A CEO agent (default name Odin) that answers in a thread, hands work to an existing agent, or creates a new
  agent with a charter, a schedule and an access level.
- Thread to channel: a recurring thread becomes a channel with an owner agent and member agents.
- Agent turns through Claude Code (`claude -p`, stream-json) with a live trace and steering mid-turn.
- A `mock` driver: deterministic, no network. It runs the demo and the tests.
- `ymir demo`: a scripted story that grows an office from nothing (`--fast`, `--scene N`, `--seed`).
- A shared context window with compaction, focus threads, inline charts, sandboxed widgets, key boxes,
  access profiles (read, scoped, full), a daily turn budget, a kill switch and a retire rule.
- An extension point for bridges, with one example (`YMIR_NOTIFY_CMD`).
