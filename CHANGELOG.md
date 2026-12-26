# Changelog

All notable changes to this project are documented in this file.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). Before 1.0, a minor version can change the data format.

## [Unreleased]

## [0.1.1] - 2026-12-26

### Added

- Mac app: the notch at the top of the screen: faces of working agents and unread threads, a reply card for a new reply, the message box and your threads, a thread in the narrow window, keys while it is in use.
- Mac app: Settings (Cmd-comma) with a switch for the notch, on from the start on a Mac with a camera notch and off on a Mac without. The notch needs no new macOS permission.
- Windows and Linux: no new features in this release

### Fixed

- Mac and Windows: after the first start, the line at the top of the office showed `Setup, {n} of 4 done (2 / 4)` instead of the number.
- Mac app: macOS made an empty settings file outside the office folder, `~/Library/Preferences/com.useymir.desktop.plist`, when you attached a file. 0.1.0 left it there, also after you removed the app. 0.1.1 removes it when the app quits.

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
