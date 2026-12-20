# Operating

How to run Ymir all day, reach it from your phone, and keep it under control.

## One process

`ymir serve` runs the web server and the worker in one process. That is all most people need. To restart the
worker without the server (for example after a code change), split them:

```bash
ymir serve --no-worker     # terminal 1, or a service
ymir worker                # terminal 2, or a second service
```

`ymir restart-worker` restarts the worker safely: a new worker starts claiming jobs at once, and the old one
finishes its running turns before it exits. Do not kill the worker while turns run; a `SIGTERM` also lets running
turns finish, for up to 14 minutes.

## Claude Code login

The `claude` driver runs `claude -p` as your user, with the login that `claude` has in that environment. A
terminal where `claude` works is enough. A service (launchd, systemd, tmux started at boot) may not see your
login and then fails every turn with "Not logged in". Fix: run `claude setup-token` once (it needs a Claude
subscription) and give the service the token as `CLAUDE_CODE_OAUTH_TOKEN`, for example in a file only you can read.
Test it with `ymir serve` from the same environment and one message in `#general`.

## Run it as a service

### macOS (launchd)

Save as `~/Library/LaunchAgents/com.example.ymir.plist`, then
`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.ymir.plist`.

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.example.ymir</string>
  <key>ProgramArguments</key>
  <array><string>/bin/zsh</string><string>-lc</string><string>exec ymir serve</string></array>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ExitTimeOut</key><integer>900</integer>
  <key>StandardOutPath</key><string>/tmp/ymir.log</string>
  <key>StandardErrorPath</key><string>/tmp/ymir.log</string>
</dict>
</plist>
```

The login shell (`zsh -l`) finds `ymir` and `claude` on your PATH. `ExitTimeOut` gives running turns time to finish.

### Linux (systemd, user service)

Save as `~/.config/systemd/user/ymir.service`, then `systemctl --user enable --now ymir`.

```ini
[Unit]
Description=Ymir agent office

[Service]
ExecStart=%h/.local/bin/ymir serve
Restart=always
TimeoutStopSec=900
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin

[Install]
WantedBy=default.target
```

Logs: `journalctl --user -u ymir -f`. Run `loginctl enable-linger $USER` to keep it running after you log out.

## Reach it from your phone

Keep the server on `127.0.0.1` and put [Tailscale](https://tailscale.com/docs/reference/tailscale-cli/serve) in front of it.
Only devices on your tailnet can reach it, with HTTPS:

```bash
tailscale serve --bg 8080
```

Open the `https://<machine>.<tailnet>.ts.net/` address on your phone and add it to the home screen: Ymir installs
as a PWA. To serve it under a path, use `tailscale serve --bg --set-path /ymir 8080`; the UI uses relative URLs,
so it works there too. Set `YMIR_TOKEN` as a second lock if other people share your tailnet.

Do not bind Ymir to `0.0.0.0` on an untrusted network. Agents with `full` access can run commands on this machine.

## Control

| You want to | Do this |
|---|---|
| Stop all agent turns now | `mkdir -p ~/.ymir/flags && touch ~/.ymir/flags/stop`. Jobs wait in the queue. Remove the file to resume. |
| Cap the cost per day | `YMIR_DAILY_TURNS` (default 200 turns). |
| Limit parallel turns | `YMIR_MAX_TURNS` (default 8). |
| See what runs | `ymir jobs` and `ymir agents`. |
| Read an office from the terminal | `ymir read`, `ymir post --as you "text"`. |
| Change an agent's access | `ymir access <handle> '<json>'` |
| Debug a turn | The raw transcript is in `~/.ymir/traces/`. |

## Back up and upgrade

Everything is in `~/.ymir`. Stop Ymir, copy the folder, start it again. To upgrade, stop Ymir, run
`uv tool upgrade ymir-office` (or `pipx upgrade ymir-office`), and start it again. Before 1.0 a release can change
the data format; the changelog says so when it does.
