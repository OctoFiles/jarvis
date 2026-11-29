#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::{
    env,
    io::{Read, Write},
    net::TcpStream,
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::Mutex,
    time::{Duration, Instant},
};

use tauri::{Manager, RunEvent};

const BACKEND_START_TIMEOUT: Duration = Duration::from_secs(120);

struct BackendState(Mutex<Option<Child>>);

/// Prueft einen lokalen HTTP-Port. HTTPS-Ports antworten hier nicht und
/// werden uebersprungen; fuer die Desktop-Huelle zaehlt der HTTP-Zugang.
fn probe_http(port: u16) -> bool {
    let Ok(mut stream) =
        TcpStream::connect_timeout(&([127, 0, 0, 1], port).into(), Duration::from_millis(350))
    else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(700)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(700)));
    if stream
        .write_all(b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n")
        .is_err()
    {
        return false;
    }
    let mut buf = [0_u8; 64];
    let Ok(n) = stream.read(&mut buf) else {
        return false;
    };
    let head = String::from_utf8_lossy(&buf[..n]);
    head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200")
}

fn backend_url() -> Option<&'static str> {
    if probe_http(8538) {
        Some("http://127.0.0.1:8538/?ui=plasma")
    } else if probe_http(8537) {
        Some("http://127.0.0.1:8537/?ui=plasma")
    } else {
        None
    }
}

/// Prueft, ob ein Ordner wie die Jarvis-Projektwurzel aussieht.
fn looks_like_root(dir: &Path) -> bool {
    dir.join("main.py").is_file() && dir.join("jarvis").is_dir()
}

/// Projektwurzel zur Laufzeit bestimmen, damit die EXE unabhaengig vom
/// Build-Pfad startet: JARVIS_ROOT, dann EXE-Verzeichnis und dessen Eltern,
/// dann das Arbeitsverzeichnis. Zuletzt der Pfad aus der Build-Zeit (Dev).
fn project_root() -> PathBuf {
    if let Some(root) = env::var_os("JARVIS_ROOT") {
        let root = PathBuf::from(root);
        if looks_like_root(&root) {
            return root;
        }
    }

    let start = env::current_exe()
        .ok()
        .and_then(|exe| exe.parent().map(Path::to_path_buf))
        .or_else(|| env::current_dir().ok());
    if let Some(start) = start {
        let mut dir = Some(start);
        for _ in 0..5 {
            let Some(candidate) = dir else { break };
            if looks_like_root(&candidate) {
                return candidate;
            }
            dir = candidate.parent().map(Path::to_path_buf);
        }
    }

    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .ancestors()
        .nth(2)
        .expect("Projektwurzel")
        .to_path_buf()
}

fn spawn_headless(path: &Path, cwd: &Path) -> Option<Child> {
    let mut command = Command::new(path);
    command
        .arg("--headless")
        .current_dir(cwd)
        .env("JARVIS_HEADLESS", "1")
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    match command.spawn() {
        Ok(child) => Some(child),
        Err(error) => {
            eprintln!(
                "Jarvis-Backend konnte nicht starten ({}): {error}",
                path.display()
            );
            None
        }
    }
}

fn spawn_python(root: &Path) -> Option<Child> {
    let mut candidates = Vec::new();
    if let Some(path) = env::var_os("JARVIS_PYTHON") {
        candidates.push(PathBuf::from(path));
    }
    candidates.push(root.join("venv/Scripts/python.exe"));
    candidates.push(root.join(".venv/Scripts/python.exe"));

    for python in candidates {
        if !python.is_file() {
            continue;
        }
        let mut command = Command::new(&python);
        command
            .arg("main.py")
            .arg("--headless")
            .current_dir(root)
            .env("JARVIS_HEADLESS", "1")
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x0800_0000);
        }
        if let Ok(child) = command.spawn() {
            return Some(child);
        }
    }
    None
}

/// Startet die echte alte PySide-Desktop-App als optionalen Fallback
/// (JARVIS_DESKTOP_UI=native). Standard ist die Tauri-Oberflaeche.
fn launch_native() -> bool {
    let root = project_root();
    let mut candidates: Vec<PathBuf> = Vec::new();

    if let Some(path) = env::var_os("JARVIS_NATIVE_EXE") {
        candidates.push(PathBuf::from(path));
    }
    if let Ok(current) = env::current_exe() {
        if let Some(directory) = current.parent() {
            candidates.push(directory.join("Jarvis.exe"));
        }
    }
    candidates.push(root.join("dist/Jarvis/Jarvis.exe"));

    for exe in candidates {
        if !exe.is_file() {
            continue;
        }
        let cwd = exe.parent().unwrap_or(&root);
        let mut command = Command::new(&exe);
        command
            .current_dir(cwd)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x0800_0000);
        }
        if command.spawn().is_ok() {
            return true;
        }
    }

    // Entwicklungsstart ohne gebaute EXE.
    for python in [
        root.join("venv/Scripts/python.exe"),
        root.join(".venv/Scripts/python.exe"),
    ] {
        if !python.is_file() {
            continue;
        }
        let mut command = Command::new(&python);
        command
            .arg("main.py")
            .current_dir(&root)
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null());
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            command.creation_flags(0x0800_0000);
        }
        if command.spawn().is_ok() {
            return true;
        }
    }
    false
}

fn spawn_backend() -> Option<Child> {
    let root = project_root();

    if let Some(path) = env::var_os("JARVIS_BACKEND_EXE") {
        let path = PathBuf::from(path);
        if path.is_file() {
            if let Some(child) = spawn_headless(&path, &root) {
                return Some(child);
            }
        }
    }

    // Fertige Installation: Backend liegt neben der Tauri-EXE.
    if let Ok(current) = env::current_exe() {
        if let Some(directory) = current.parent() {
            for name in ["jarvis-backend.exe", "Jarvis.exe"] {
                let path = directory.join(name);
                // Nicht die Tauri-EXE selbst als Backend starten: sonst
                // startet Jarvis.exe immer wieder neue Fenster.
                if path == current || !path.is_file() {
                    continue;
                }
                if let Some(child) = spawn_headless(&path, directory) {
                    return Some(child);
                }
            }
        }
    }

    spawn_python(&root)
}

fn stop_backend(child: &mut Child) {
    // Der Python-Starter startet unter Windows einen zweiten Prozess. Ohne
    // Prozessbaum-Kill bliebe der nach dem Schliessen von Tauri zurueck.
    #[cfg(windows)]
    {
        let _ = Command::new("taskkill")
            .args(["/PID", &child.id().to_string(), "/T", "/F"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
    #[cfg(not(windows))]
    {
        let _ = child.kill();
    }
    let _ = child.wait();
}

#[tauri::command]
fn backend_status() -> Option<&'static str> {
    backend_url()
}

fn main() {
    // Standard ist die Tauri-Oberflaeche. Nur mit JARVIS_DESKTOP_UI=native
    // wird stattdessen die alte Qt-App als Fenster gestartet.
    let requested_ui = env::var("JARVIS_DESKTOP_UI").unwrap_or_default();
    if requested_ui == "native" {
        if backend_url().is_some() || launch_native() {
            return;
        }
    }

    tauri::Builder::default()
        .manage(BackendState(Mutex::new(None)))
        .invoke_handler(tauri::generate_handler![backend_status])
        .setup(|app| {
            // Fenster-Icon explizit setzen: sonst zeigt Windows in der
            // Taskleiste das generische Exe-Icon statt des Jarvis-Orbs.
            if let Some(win) = app.get_webview_window("main") {
                if let Ok(icon) =
                    tauri::image::Image::from_bytes(include_bytes!("../icons/icon.png"))
                {
                    let _ = win.set_icon(icon);
                }
            }
            let handle = app.handle().clone();
            std::thread::spawn(move || {
                let mut child = None;
                if backend_url().is_none() {
                    child = spawn_backend();
                    let deadline = Instant::now() + BACKEND_START_TIMEOUT;
                    while Instant::now() < deadline && backend_url().is_none() {
                        std::thread::sleep(Duration::from_millis(500));
                    }
                }
                match backend_url() {
                    Some(url) => println!("Jarvis-Backend erreichbar: {url}"),
                    None => {
                        eprintln!("Jarvis-Backend nach {BACKEND_START_TIMEOUT:?} nicht erreichbar")
                    }
                }
                *handle.state::<BackendState>().0.lock().unwrap() = child;
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("Tauri-App konnte nicht gestartet werden")
        .run(|app_handle, event| {
            if matches!(event, RunEvent::Exit) {
                if let Some(mut child) = app_handle.state::<BackendState>().0.lock().unwrap().take()
                {
                    stop_backend(&mut child);
                }
            }
        });
}
