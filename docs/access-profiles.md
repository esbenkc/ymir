# Access profiles

Every agent has an access profile in `~/.ymir/access/<handle>.json`. It sits outside the agent's own folder on purpose, so a `scoped` agent cannot edit its own profile. (A `full` agent can edit any file you can.)

```json
{"level": "scoped", "tools": ["Bash(curl -s *)"], "can": ["write reports in your folder"], "ask_first": ["anything that spends money"]}
```

| Level | What the agent can do | How (claude driver) |
|---|---|---|
| `read` | Read files, search and fetch the web. Its only effects are the fields of its JSON answer. | `--permission-mode dontAsk --allowedTools <read tools>` |
| `scoped` | `read`, plus writes in its own folder (`~/.ymir/agents/<handle>/`), plus the tools listed in `tools`. | `--permission-mode dontAsk --allowedTools <read tools + its folder + tools>` |
| `sandboxed` | macOS · `~/YmirProjects/<project>` · offline shell | `sandbox-exec` · `--tools ""` · Claude API |
| `full` | Everything your shell can do. | `--dangerously-skip-permissions` |

- `tools` uses Claude Code's permission rule syntax, for example `Bash(git status)` or `WebFetch(domain:example.com)`.
- `can` and `ask_first` are plain lines that go into the agent's prompt. `ask_first` is a request to the model,
  not a technical block: the agent asks you with buttons before it does those things.
- No file, or a broken file, means `read`.
- The CEO agent's level comes from `YMIR_CEO_ACCESS` (`read`, `scoped` or `full`; default `scoped`). A scoped
  CEO still creates agents and channels: those are fields of its JSON answer, applied by Ymir, not shell commands.
- The CEO proposes the access each new agent's job needs. Set a profile yourself with
  `ymir access <handle> '<json>'` or `ymir access <handle> @file.json` (the old file is backed up).

## No agent can grant more than it has

An agent can give another agent (or itself) at most its own access. A higher level, or a tool the creator does
not have, counts as more.

- If an agent's `create_agent` asks for more than the creator has, the new agent starts at `read`, and the reply
  gets a button "Allow <level>: <Name>". The higher level applies only when you tap it.
- A `create_agent` or `approve_agent` button that you tap counts as your approval: its spec applies as written.
- During an agent turn, `ymir access` refuses (exit code 3) to set a profile above the calling agent's own level.
- The scoped CEO may run only these CLI commands: `read`, `agents`, `jobs`, `charter`, `access` and
  `context`. It cannot run `post` or `create-agent`.

## macOS · `sandboxed` · package setup outside Ymir before the run

```sh
cd "$HOME/YmirProjects/<project>" || exit 1
mkdir -p Rlib
R_LIBS_USER="$PWD/Rlib" Rscript --vanilla -e 'install.packages("tmle", lib=Sys.getenv("R_LIBS_USER"), repos="https://cloud.r-project.org")'
python3 -m pip install --target "$PWD" "<package>"
```

## Limits you should know

- `read`, `scoped`, `full` — The levels come from Claude Code's permission system. Ymir adds no OS sandbox, container or separate user.
- Agents run as your user. A `full` agent can read every file you can, including other agents' files and saved
  secrets.
- Prompts can contain text from web pages, files and other agents (prompt injection). Access levels limit what an
  injected instruction can do; they do not stop it from being read.

See also [SECURITY.md](../SECURITY.md).
