# Notes for coding agents

- Run `make check` before you say a change is done. Tests: `YMIR_DRIVER=mock python -m unittest discover -s ymir/tests -t .`
- Never call a real model in a test. Use the mock driver (`ymir/llm.py`).
- Never bind a port that a running office may use. Tests pick a free port.
- English only, also in UI strings and prompts. `scripts/danish_scan.py` fails on non-ASCII letters.
- No private data in any file: no real names, emails, hosts, keys or home paths. `scripts/privacy_gate.sh` checks.
- The UI is vanilla JavaScript in `ymir/static/` with no build step. Do not add a bundler.
- The agent reply contract is documented in `docs/reply-contract.md`. Change both together.
