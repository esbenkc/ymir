# Writing a driver

A driver runs one agent turn on some model and returns the model's final text. Ymir ships two:

| Driver | Use | Needs |
|---|---|---|
| `claude` (default) | Real agents through headless Claude Code: `claude -p --output-format stream-json` | Claude Code installed and logged in (`claude` on PATH, or `YMIR_CLAUDE_BIN`) |
| `mock` | The demo, the tests and the videos. Scripted and deterministic, no network. | Nothing |

Pick one with `YMIR_DRIVER=claude` or `YMIR_DRIVER=mock`.

## The interface

A driver is a class with a `name` and one method (`ymir/llm.py`):

```python
class MyDriver:
    name = "mycli"

    def run(self, prompt, *, tag, model, tools=(), full=False, timeout=900, cwd=None,
            bare=False, on_live=None, trace=None, steer=None) -> str:
        ...
```

| Argument | Meaning |
|---|---|
| `prompt` | The full prompt for the turn. |
| `tag` | A short id for logs and traces (agent and job). |
| `model` | The model name from the agent's profile, passed as is. |
| `tools` | Extra allowed tools for a `scoped` agent (Claude Code permission syntax). |
| `full` | `True` for a `full` access agent. |
| `timeout` | Seconds before the turn is cut off. |
| `cwd` | The working directory for the turn (the agent's folder). |
| `bare` | `True` for internal calls with no tools, for example context compaction. |
| `on_live` | Call it with a dict (steps so far, a thinking tail, the reply so far) to update the live trace. Optional. |
| `trace` | A dict to fill with metadata about the turn (for example the path of a raw transcript). Optional. |
| `steer` | Call it to get new user messages that arrived during the turn. Feed them to the model if your CLI can take input mid-turn. Optional. |

Return the model's final text. Do not parse it: `agents.py` parses the [reply contract](reply-contract.md) the same
way for every driver.

## Register it

Add the class to `DRIVERS` in `ymir/llm.py`. A driver that does not support live traces or steering can ignore
`on_live` and `steer`; the UI then shows the placeholder until the reply arrives.

## Map the access levels

Your driver must honour the agent's access level. For a CLI without a permission system, refuse `full` and
`scoped` turns rather than run them unrestricted. Say in your pull request how each level maps to your CLI.

## The mock driver

The mock driver picks its answer, first match wins, from:

1. a responder function installed with `llm.set_responder(fn)`: `fn(prompt, tag)` returns a string, a dict or `None`
   (the demo does this);
2. `YMIR_MOCK_SCRIPT`: a JSON file with a list of scripted turns, in the same format as the `turns` of the
   [demo script](demo-script.md): `{"match": {"agent", "kind", "contains"}, "reply", "live", "delay_s"}`.
   The first unused entry that matches wins; each entry answers once;
3. `YMIR_MOCK_FILE`: a JSON file `{tag: text}` (the tests use this);
4. a short generic answer, so `ymir serve` with the mock driver still replies.

A dict answer can hold `{"reply": "<raw model text>", "live": ["Reading builds/nightly.log", ...], "delay_s": 0.6}`:
the steps play as a live trace before the text is returned. `YMIR_MOCK_SPEED` scales the delays (0 = instant).
