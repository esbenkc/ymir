# Connect Ymir to other tools

## Receive a Slack notification

Use this when the sender lets you choose a URL and already sends a
[Slack incoming webhook message](https://docs.slack.dev/messaging/sending-messages-using-incoming-webhooks/).
A native event such as a GitHub push needs a template or an adapter first.

1. Open the channel. For a URL that ends in `#c42`, run `ymir hook create 42` in the same office.
2. Append the printed path to the server URL. Put the full URL in the sender's secret settings.
   Use HTTPS across a network. Keep the path out of access logs. Anyone with it can post.
3. Send a POST with JSON such as `{"text":"Build passed"}`. You can also send the JSON in
   the `payload` field of an `application/x-www-form-urlencoded` body. Success returns HTTP 200 and `ok`.
4. Run `ymir hook list` to find the hook ID in the first column. Run `ymir hook revoke ID` to stop it.

No hook works until you create one. Ymir stores a token hash. Create a replacement if you lose the path.
Each hook writes only to its active channel. The sender cannot set the author or route a message.
The office labels each post as a webhook. Tags are plain text. Delivery starts no agent turn.
The body limit is 64 KiB (413). Send uncompressed data (415). Each token allows 30 requests
in a rolling minute (429), including malformed JSON (400). Unknown or revoked tokens return 404.

### What appears

Ymir draws text, attachment titles, fields, color bars, footers and link buttons.
It supports Block Kit headers, sections, fields, context, dividers and URL buttons.
Images appear as links. Only HTTP and HTTPS links open. Treat links as untrusted.
Ymir shows markup as plain text and runs no scripts or action callbacks.
Unknown blocks keep readable text where available. Include top-level `text` for a fallback.

### Local examples

These hand-written [Slack payloads](../ymir/tests/slack/) map public event examples to display fields.
They use sample values and links. The layouts are ours. The tests use a local server with no vendor accounts.

| Event and source | What the sample maps | Transport | Result |
|---|---|---|---|
| [Netlify deploy](https://docs.netlify.com/deploy/deploy-notifications/) | Publish status to text, branch and deploy context to attachment fields | JSON | [Deploy](../assets/hooks/netlify.png) |
| [GitHub push](https://docs.github.com/en/webhooks/webhook-events-and-payloads#push) | Repository to header, ref and commit count to fields, commit message to section and URL to button | JSON | [Push](../assets/hooks/github.png) |
| [Sentry issue](https://docs.sentry.io/product/issues/) | Project and issue to title, error to text, environment and release to context | JSON | [Issue](../assets/hooks/sentry.png) |
| [Grafana alert](https://grafana.com/docs/grafana/latest/alerting/configure-notifications/template-notifications/) | Status and alert count to title, summary to text, dashboard and chart to links | Form | [Alert](../assets/hooks/grafana.png) |

Run `python -m scripts.record_hooks` from the checkout with Playwright and Chromium installed.
The script posts all four samples, saves the screenshots and checks the layout at 390 pixels.
The parser tests also cover the text and section layout in the
[Slack GitHub Actions example](https://docs.slack.dev/tools/slack-github-action/sending-data-slack-incoming-webhook/).

## Other connections

- Use the [outgoing webhook bridge](bridges.md) to forward new agent messages as JSON.
- An agent can use tools from MCP servers when its driver and access profile allow them.
  A [thread card](plugins.md) gives a person a view inside Ymir.

## Roadmap

- Test Mattermost webhook formats and add mappings where they differ.
- Accept MCP Apps `ui://` resources as a second source of cards.
- Add slash commands with explicit permission checks.
