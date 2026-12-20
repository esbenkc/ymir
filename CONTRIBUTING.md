# Contributing to Ymir

Thanks for helping. Ymir is small on purpose: one Python package, one dependency (aiohttp), vanilla JavaScript
with no build step. Please keep it that way.

## Set up

You need Python 3.10 or newer. [uv](https://docs.astral.sh/uv/) is the fastest way:

```bash
git clone https://github.com/esbenkc/ymir && cd ymir
uv venv && uv pip install -e ".[dev]"
make check
```

You do not need Claude Code to work on Ymir. The tests and the demo use the `mock` driver.

## Before you open a pull request

- Run `make check`. It runs the tests, `ruff`, the privacy gate and the English-only scan. CI runs the same.
- If you changed the UI, run `make demo` and look at it in a browser, light and dark, and at phone width.
- If you changed what the demo shows, run `make record` and commit the new files in `assets/`.
- Add a line to `CHANGELOG.md` under "Unreleased" for a change a user can see.

## Rules for the code

- **No private data, ever.** No real names, messages, emails, keys, hosts or home paths, also not in tests or
  fixtures. Use made-up data. `scripts/privacy_gate.sh` catches the common shapes; it cannot catch everything.
- **English only** in code, UI strings, prompts and docs.
- **One dependency.** A new runtime dependency needs a strong reason in the pull request.
- **Tests use the mock driver.** A test must never call a real model, open a network connection to the
  internet, or bind the port of a running office.

## Where things are

See [docs/architecture.md](docs/architecture.md). New model backends go in a driver
([docs/drivers.md](docs/drivers.md)); new outside channels go in a bridge ([docs/bridges.md](docs/bridges.md)).

## AI-assisted contributions

AI tools are welcome. Say in the pull request which tool you used and for which part. You must understand
every line you submit and be able to explain it without the tool.

## Code of conduct

This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md).
