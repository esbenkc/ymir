// Ymir desktop shell, candidate B: a Tauri window on the Python server, which runs as a bundled child process.
//
// Start: pick a port, start `<resources>/server/ymir serve`, wait until it listens, open the window on it.
// Exit: stop the server and wait for it. Everything is logged to YMIR_HOME/desktop.log.
#![cfg_attr(all(not(debug_assertions), target_os = "windows"), windows_subsystem = "windows")]

use std::fs::{self, OpenOptions};
use std::io::{self, Write};
use std::net::{Ipv4Addr, SocketAddr, TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant};

use tauri::webview::{NewWindowResponse, PageLoadEvent};
use tauri::{AppHandle, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_opener::OpenerExt;

const HOST: Ipv4Addr = Ipv4Addr::LOCALHOST;
const DEFAULT_PORT: u16 = 8080;
const WINDOW: &str = "main";

struct Shell {
    home: PathBuf,
    started: Instant,
    server: Mutex<Option<Child>>,
    loaded: AtomicBool,
}

impl Shell {
    fn log(&self, line: &str) {
        if let Ok(mut f) = open_log(&self.home) {
            let _ = writeln!(f, "{line}");
        }
    }

    /// Seconds since the process started.
    fn secs(&self) -> f64 {
        self.started.elapsed().as_secs_f64()
    }

    /// Stop the server and wait for it. Safe to call twice.
    fn stop(&self) {
        let Some(mut child) = self.server.lock().unwrap().take() else {
            return;
        };
        // The server is the leader of its own process group: ask the group to stop, give it 3 s, then kill what is
        // left of it. On Windows the job object (see tie_to_shell) takes the server's children when we exit.
        #[cfg(unix)]
        {
            let group = -(child.id() as libc::pid_t);
            unsafe { libc::kill(group, libc::SIGTERM) };
            let end = Instant::now() + Duration::from_secs(3);
            while Instant::now() < end && matches!(child.try_wait(), Ok(None)) {
                thread::sleep(Duration::from_millis(50));
            }
            unsafe { libc::kill(group, libc::SIGKILL) };
        }
        let _ = child.kill();
        let status = child.wait();
        let _ = fs::remove_file(self.home.join("desktop.json"));
        self.log(&format!("server stopped {:.2} ({status:?})", self.secs()));
    }
}

fn open_log(home: &Path) -> io::Result<fs::File> {
    OpenOptions::new().create(true).append(true).open(home.join("desktop.log"))
}

/// YMIR_HOME, default ~/.ymir (the same rule as the server).
fn ymir_home(app: &AppHandle) -> tauri::Result<PathBuf> {
    match std::env::var_os("YMIR_HOME") {
        Some(v) if !v.is_empty() => Ok(PathBuf::from(v)),
        _ => Ok(app.path().home_dir()?.join(".ymir")),
    }
}

fn port_free(port: u16) -> bool {
    let addr = SocketAddr::from((HOST, port));
    // The connect catches a listener on the wildcard address, which a bind to 127.0.0.1 can miss.
    TcpStream::connect_timeout(&addr, Duration::from_millis(200)).is_err() && TcpListener::bind(addr).is_ok()
}

/// YMIR_PORT (default 8080) when it is free, else any free port.
fn pick_port() -> io::Result<u16> {
    let want = std::env::var("YMIR_PORT").ok().and_then(|v| v.parse().ok()).unwrap_or(DEFAULT_PORT);
    if port_free(want) {
        return Ok(want);
    }
    Ok(TcpListener::bind((HOST, 0))?.local_addr()?.port())
}

fn spawn_server(dir: &Path, home: &Path, port: u16) -> io::Result<Child> {
    let log = open_log(home)?;
    let mut cmd = Command::new(dir.join(if cfg!(windows) { "ymir.exe" } else { "ymir" }));
    cmd.arg("serve")
        .arg("--host")
        .arg(HOST.to_string())
        .arg("--port")
        .arg(port.to_string())
        .env("YMIR_HOST", HOST.to_string())
        .env("YMIR_PORT", port.to_string())
        .stdin(Stdio::null())
        .stdout(log.try_clone()?)
        .stderr(log);
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        cmd.process_group(0);
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }
    cmd.spawn()
}

/// Put the server in a job object that kills its processes when the last handle to the job closes. We never close
/// ours, so that happens when this process ends, however it ends. Processes the server starts join the job too.
#[cfg(windows)]
fn tie_to_shell(child: &Child) -> Result<(), win32job::JobError> {
    use std::os::windows::io::AsRawHandle;
    let mut info = win32job::ExtendedLimitInfo::new();
    info.limit_kill_on_job_close();
    let job = win32job::Job::create_with_limit_info(&info)?;
    job.assign_process(child.as_raw_handle() as isize)?;
    let _ = job.into_handle();
    Ok(())
}

fn wait_listening(shell: &Shell, port: u16, limit: Duration) -> Result<(), String> {
    let addr = SocketAddr::from((HOST, port));
    let end = Instant::now() + limit;
    loop {
        if TcpStream::connect_timeout(&addr, Duration::from_millis(250)).is_ok() {
            return Ok(());
        }
        if let Some(child) = shell.server.lock().unwrap().as_mut() {
            if let Ok(Some(status)) = child.try_wait() {
                return Err(format!("the server stopped before it listened ({status})"));
            }
        }
        if Instant::now() >= end {
            return Err(format!("the server did not listen on port {port} within {} s", limit.as_secs()));
        }
        thread::sleep(Duration::from_millis(50));
    }
}

fn write_info(home: &Path, port: u16, url: &str) -> io::Result<()> {
    let tmp = home.join("desktop.tmp");
    fs::write(&tmp, format!("{{\"pid\": {}, \"port\": {port}, \"url\": \"{url}\"}}\n", std::process::id()))?;
    fs::rename(tmp, home.join("desktop.json"))
}

fn open_window(app: &AppHandle, url: &str) -> tauri::Result<()> {
    let browser = app.clone();
    WebviewWindowBuilder::new(app, WINDOW, WebviewUrl::External(url.parse().expect("a loopback url")))
        .title("Ymir")
        .inner_size(1280.0, 832.0)
        .min_inner_size(640.0, 480.0)
        .on_page_load(|window, payload| {
            let shell = window.state::<Shell>();
            if matches!(payload.event(), PageLoadEvent::Finished) && !shell.loaded.swap(true, Ordering::SeqCst) {
                shell.log(&format!("window loaded {:.2}", shell.secs()));
            }
        })
        // Links with target=_blank and window.open go to the system browser, never to a second web view.
        .on_new_window(move |url, _features| {
            let _ = browser.opener().open_url(url.as_str(), None::<&str>);
            NewWindowResponse::Deny
        })
        .build()?;
    Ok(())
}

/// Runs on its own thread: the 20 s wait must not block the event loop, and on Windows a window is not created
/// from inside an event handler.
fn start_window(app: AppHandle, port: u16) {
    let shell = app.state::<Shell>();
    let url = format!("http://{HOST}:{port}/");
    let opened = wait_listening(&shell, port, Duration::from_secs(20)).and_then(|()| {
        shell.log(&format!("server listening {:.2}", shell.secs()));
        write_info(&shell.home, port, &url).map_err(|e| format!("desktop.json: {e}"))?;
        open_window(&app, &url).map_err(|e| format!("window: {e}"))
    });
    match opened {
        Ok(()) => shell.log(&format!("window created {:.2}", shell.secs())),
        Err(e) => {
            shell.log(&format!("no window: {e}"));
            app.exit(1); // RunEvent::Exit stops the server
        }
    }
}

fn main() {
    let started = Instant::now();
    let app = tauri::Builder::default()
        // First, so a second start hands over to the first one before anything else runs.
        .plugin(tauri_plugin_single_instance::init(|app, _args, _cwd| {
            if let Some(window) = app.get_webview_window(WINDOW) {
                let _ = window.unminimize();
                let _ = window.show();
                let _ = window.set_focus();
            }
        }))
        // Used from Rust only (on_new_window); the click script would need commands the page does not get.
        .plugin(tauri_plugin_opener::Builder::new().open_js_links_on_click(false).build())
        .setup(move |app| {
            let home = ymir_home(app.handle())?;
            fs::create_dir_all(&home)?;
            let shell = Shell { home, started, server: Mutex::new(None), loaded: AtomicBool::new(false) };
            let dir = app.path().resource_dir()?.join("server");
            let port = pick_port()?;
            shell.log(&format!("shell {} pid {} port {port} server {}", env!("CARGO_PKG_VERSION"), std::process::id(),
                               dir.display()));
            let child = spawn_server(&dir, &shell.home, port).map_err(|e| {
                shell.log(&format!("cannot start the server: {e}"));
                e
            })?;
            #[cfg(windows)]
            {
                if let Err(e) = tie_to_shell(&child) {
                    shell.log(&format!("no job object, the server may outlive a killed shell: {e}"));
                }
            }
            *shell.server.lock().unwrap() = Some(child);
            app.manage(shell);
            let handle = app.handle().clone();
            thread::spawn(move || start_window(handle, port));
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("cannot build the app");
    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            if let Some(shell) = handle.try_state::<Shell>() {
                shell.stop();
            }
        }
    });
}
