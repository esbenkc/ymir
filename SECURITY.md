# Security policy

## Supported versions

Ymir is at 0.1. Only the latest release gets security fixes.

## What Ymir does by design

Ymir runs AI agents on your computer, as your user. Some things it does are features, not bugs:

- An agent with **full** access runs `claude -p --dangerously-skip-permissions`. It can do anything your
  shell can do: read and write your files, run commands, use the network. Give full access only to agents you
  would let type in your terminal.
- An agent with **scoped** access runs with `--permission-mode dontAsk` and an allow list of tools. It can read
  files, write in its own folder, and use the tools you grant. An agent with **read** access can only read.
  These limits come from Claude Code's permission system. Ymir does not add an OS sandbox.
- The CEO agent can create new agents. It cannot give an agent more access than its own unless you tap "Allow". Read each new agent's profile card.
- Prompts can carry text from the web, files and other agents. Prompt injection is possible. The access levels
  limit the damage; they do not prevent the injection.
- A widget can navigate its own frame to any URL (a sandboxed frame always can, and CSP has no rule against it).
  So a widget can send its own content, or what is typed into it, to another site. Never type a secret into a widget; use a key box.

These are not vulnerabilities in Ymir. If you think one of them can be hardened, open an issue.

## What we do treat as a vulnerability

- The web server answers a request from another machine when you did not bind it to a public address.
- A request gets past `YMIR_TOKEN` without the token.
- A widget (a ```` ```widget ```` block in a reply) reads the app's cookies, page or API, or gets past its
  content security policy with fetch, XHR, remote images or pop-ups. Widgets run in an iframe with
  `sandbox="allow-scripts"` (no same-origin) and a `default-src 'none'` content security policy.
- A `read` or `scoped` agent changes an access profile, its own or another agent's, above its own level without your tap.
- A value saved through a key box reaches the database, the logs, a prompt or the browser after the save.
- Any way for a web page you visit to act in your office (CSRF, DNS rebinding).

## How to report

Use GitHub's private vulnerability reporting: open the **Security** tab of this repository and click
**Report a vulnerability**. Please do not open a public issue. We aim to answer within 7 days.
