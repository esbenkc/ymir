# Tauri shell (desktop candidate B)

A Tauri v2 window (`src-tauri/src/main.rs`, Rust only, no JS project) on the unchanged Python server. The server is
the `ymir` console program frozen by `packaging/desktop/ymir.spec`, bundled as a Tauri resource (`server/`) and run
as a child process on 8080 or, when taken, a free port. Log and port: `YMIR_HOME/desktop.log`, `desktop.json`.

Build: `.github/workflows/desktop-spike-tauri.yml` (manual). It freezes the server, copies `build/dist/Ymir` to
`src-tauri/resources/server`, runs `tauri icon` and `tauri build` (dmg + app, NSIS), then installs, starts and quits
the app and writes sizes and timings to `spike-tauri-<target>.json` with `ci/record.py`.

Known limits:
- Unsigned (ad-hoc on macOS), no updater, no Cargo.lock yet (the workflow uploads the one it resolved).
- macOS: a hard kill of the shell leaves the server running. Windows: a job object takes it down with the shell.
- One app per user, not per YMIR_HOME. Pages get no Tauri commands; target=_blank links open in the browser.
- The resource copy follows symlinks and `_internal` still holds candidate A's pywebview libraries: sizes are high.
