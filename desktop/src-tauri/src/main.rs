#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::{
    env, fs,
    io::{Read, Write},
    net::{SocketAddr, TcpListener, TcpStream},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    sync::{
        atomic::{AtomicBool, AtomicI32, Ordering},
        Arc, Mutex,
    },
    time::{Duration, Instant},
};

use tauri::{
    menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    Emitter, Manager, RunEvent, WebviewUrl, WebviewWindowBuilder, WindowEvent,
};

const BACKEND_START_TIMEOUT: Duration = Duration::from_secs(120);
const SUPERVISOR_POLL: Duration = Duration::from_millis(500);

/// Auf KDE Wayland wird das Widget als Layer-Shell-Overlay angezeigt. Dann
/// liegt es auch ueber Vollbildfenstern und wird beim Anzeigen nicht aktiv.
static WIDGET_LAYER_SHELL: AtomicBool = AtomicBool::new(false);
/// Aktuelle Abstaende des Widgets zu rechter und unterer Bildschirmkante.
/// Werden beim Ziehen veraendert und beim erneuten Oeffnen beibehalten.
static WIDGET_RIGHT_MARGIN: AtomicI32 = AtomicI32::new(24);
static WIDGET_BOTTOM_MARGIN: AtomicI32 = AtomicI32::new(64);

#[cfg(target_os = "linux")]
mod layer_shell {
    use std::ffi::{c_char, c_int, c_void, CString};
    use std::sync::atomic::Ordering;
    use std::sync::OnceLock;

    extern "C" {
        fn dlopen(filename: *const c_char, flag: c_int) -> *mut c_void;
        fn dlsym(handle: *mut c_void, symbol: *const c_char) -> *mut c_void;
    }

    struct Api {
        init_for_window: unsafe extern "C" fn(*mut c_void),
        set_layer: unsafe extern "C" fn(*mut c_void, c_int),
        set_anchor: unsafe extern "C" fn(*mut c_void, c_int, c_int),
        set_margin: unsafe extern "C" fn(*mut c_void, c_int, c_int),
        set_keyboard_mode: unsafe extern "C" fn(*mut c_void, c_int),
        set_namespace: unsafe extern "C" fn(*mut c_void, *const c_char),
        is_supported: unsafe extern "C" fn() -> c_int,
    }

    unsafe fn load_sym<T: Copy>(handle: *mut c_void, name: &[u8]) -> Option<T> {
        let ptr = dlsym(handle, name.as_ptr() as *const c_char);
        if ptr.is_null() {
            return None;
        }
        Some(std::mem::transmute_copy(&ptr))
    }

    fn api() -> Option<&'static Api> {
        static API: OnceLock<Option<Api>> = OnceLock::new();
        API.get_or_init(|| unsafe {
            let handle = dlopen(
                b"libgtk-layer-shell.so.0\0".as_ptr() as *const c_char,
                2, // RTLD_NOW
            );
            if handle.is_null() {
                return None;
            }
            let api = Api {
                init_for_window: load_sym(handle, b"gtk_layer_init_for_window\0")?,
                set_layer: load_sym(handle, b"gtk_layer_set_layer\0")?,
                set_anchor: load_sym(handle, b"gtk_layer_set_anchor\0")?,
                set_margin: load_sym(handle, b"gtk_layer_set_margin\0")?,
                set_keyboard_mode: load_sym(handle, b"gtk_layer_set_keyboard_mode\0")?,
                set_namespace: load_sym(handle, b"gtk_layer_set_namespace\0")?,
                is_supported: load_sym(handle, b"gtk_layer_is_supported\0")?,
            };
            if (api.is_supported)() == 0 {
                return None;
            }
            Some(api)
        })
        .as_ref()
    }

    /// Macht das unsichtbare Widget-Fenster zu einem Layer-Shell-Overlay
    /// unten rechts. Muss vor dem ersten Anzeigen (Realisieren) laufen.
    pub fn setup(window: &tauri::WebviewWindow) -> bool {
        let Some(api) = api() else {
            return false;
        };
        let Ok(gtk_window) = window.gtk_window() else {
            return false;
        };
        use gtk::prelude::WidgetExt;
        use gtk::glib::object::ObjectType;
        // Layer-Shell ignoriert die normale Fenstergroesse und nimmt die
        // natuerliche Groesse des Inhalts. Deshalb feste Groesse anfordern,
        // sonst bleibt das WebView-Widget unsichtbar (0x0).
        gtk_window.set_size_request(360, 220);
        let ptr = gtk_window.as_ptr() as *mut c_void;
        unsafe {
            (api.init_for_window)(ptr);
            let namespace = CString::new("jarvis-widget").unwrap_or_default();
            (api.set_namespace)(ptr, namespace.as_ptr());
            // Layer 3 = Overlay (auch ueber aktiven Vollbildfenstern).
            (api.set_layer)(ptr, 3);
            // Kein Tastaturfokus: KWin wuerde sonst beim Anzeigen das aktive
            // Fenster (z. B. ein Vollbildspiel) minimieren. Schliessen per
            // erneutem Tray-Klick, X-Knopf oder Esc im Fallback ohne Layer-Shell.
            (api.set_keyboard_mode)(ptr, 0);
            // Unten rechts ueber der Plasma-Leiste.
            (api.set_anchor)(ptr, 1, 1); // RIGHT
            (api.set_anchor)(ptr, 3, 1); // BOTTOM
            (api.set_anchor)(ptr, 0, 0); // LEFT aus
            (api.set_anchor)(ptr, 2, 0); // TOP aus
            (api.set_margin)(
                ptr,
                1,
                crate::WIDGET_RIGHT_MARGIN.load(Ordering::Relaxed),
            );
            (api.set_margin)(
                ptr,
                3,
                crate::WIDGET_BOTTOM_MARGIN.load(Ordering::Relaxed),
            );
        }
        true
    }

    /// Verschiebt das Layer-Shell-Widget ueber neue Abstaende zu rechts/unten.
    pub fn set_margins(window: &tauri::WebviewWindow, right: i32, bottom: i32) {
        use gtk::glib::object::ObjectType;

        let Some(api) = api() else {
            return;
        };
        let Ok(gtk_window) = window.gtk_window() else {
            return;
        };
        let ptr = gtk_window.as_ptr() as *mut c_void;
        unsafe {
            (api.set_margin)(ptr, 1, right);
            (api.set_margin)(ptr, 3, bottom);
        }
    }
}

#[cfg(not(target_os = "linux"))]
mod layer_shell {
    pub fn setup(_window: &tauri::WebviewWindow) -> bool {
        false
    }

    pub fn set_margins(_window: &tauri::WebviewWindow, _right: i32, _bottom: i32) {}
}

/// Loopback-Port fuer den Einzelinstanz-Check der Tauri-Huelle
/// (bewusst getrennt von 8537/8538/1234).
const SINGLE_INSTANCE_PORT: u16 = 18537;

struct BackendState(Mutex<Option<Child>>);

/// Menuepunkte, die der Poll-Thread alle 2 s aktualisiert.
struct TrayMenuState {
    status: MenuItem<tauri::Wry>,
    voice: CheckMenuItem<tauri::Wry>,
    /// Merkt sich, ob das Hauptfenster wegen einer offenen Bestaetigung
    /// bereits passiv gezeigt wurde (kein wiederholtes Fokussieren).
    confirm_shown: AtomicBool,
}

/// Text fuer das Startfenster: warum das Backend (noch) nicht antwortet.
struct BackendDiag(Mutex<String>);

fn set_diag(app: &tauri::AppHandle, text: impl Into<String>) {
    let text = text.into();
    let state = app.state::<BackendDiag>();
    let mut slot = state.0.lock().unwrap();
    if *slot == text {
        return;
    }
    println!("{text}");
    *slot = text;
}

/// Log des Backend-Prozesses. Vorher gingen stdout/stderr nach /dev/null,
/// dadurch war ein gescheiterter Start unsichtbar.
fn backend_log_path() -> PathBuf {
    project_root()
        .join("JarvisData")
        .join("logs")
        .join("backend-start.log")
}

fn backend_output_streams() -> (Stdio, Stdio) {
    let path = backend_log_path();
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    match fs::OpenOptions::new().create(true).append(true).open(&path) {
        Ok(file) => match file.try_clone() {
            Ok(copy) => (Stdio::from(copy), Stdio::from(file)),
            Err(_) => (Stdio::from(file), Stdio::null()),
        },
        Err(_) => (Stdio::null(), Stdio::null()),
    }
}

/// Prueft, ob ein Interpreter ueberhaupt startet. Ein halb kopiertes venv
/// (z.B. Symlink-Platzhalter auf einem NTFS-Laufwerk) faellt hier durch.
fn python_works(python: &Path) -> bool {
    Command::new(python)
        .args(["-c", "import sys"])
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .status()
        .map(|status| status.success())
        .unwrap_or(false)
}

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

fn spawn_headless(path: &Path, cwd: &Path) -> Result<Child, String> {
    let mut command = Command::new(path);
    command
        .arg("--headless")
        .current_dir(cwd)
        .env("JARVIS_HEADLESS", "1")
        .stdin(Stdio::null());
    let (stdout, stderr) = backend_output_streams();
    command.stdout(stdout).stderr(stderr);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    #[cfg(unix)]
    {
        // Eigene Prozessgruppe: stop_backend beendet damit auch die Kinder
        // (llama-server, Whisper, multiprocessing-Helfer) und nicht nur den
        // Starter. Sonst bleibt z.B. llama-server mit VRAM belegt zurueck.
        use std::os::unix::process::CommandExt;
        command.process_group(0);
    }
    command
        .spawn()
        .map_err(|error| format!("{}: {error}", path.display()))
}

/// Startet einen Python-Interpreter als headless Backend.
fn spawn_python_binary(python: impl AsRef<Path>, root: &Path) -> Result<Child, String> {
    let python = python.as_ref();
    let mut command = Command::new(python);
    command
        .arg("main.py")
        .arg("--headless")
        .current_dir(root)
        .env("JARVIS_HEADLESS", "1")
        .stdin(Stdio::null());
    let (stdout, stderr) = backend_output_streams();
    command.stdout(stdout).stderr(stderr);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000);
    }
    #[cfg(unix)]
    {
        // Eigene Prozessgruppe, siehe spawn_headless.
        use std::os::unix::process::CommandExt;
        command.process_group(0);
    }
    command
        .spawn()
        .map_err(|error| format!("{}: {error}", python.display()))
}

fn spawn_python(root: &Path) -> Result<Child, String> {
    let mut candidates = Vec::new();
    if let Some(path) = env::var_os("JARVIS_PYTHON") {
        candidates.push(PathBuf::from(path));
    }
    // Windows nutzt venv/Scripts, Linux venv/bin (setup_linux.sh: venv-linux).
    for relative in [
        "venv/Scripts/python.exe",
        ".venv/Scripts/python.exe",
        "venv-linux/bin/python3",
        "venv-linux/bin/python",
        "venv/bin/python3",
        "venv/bin/python",
        ".venv/bin/python3",
        ".venv/bin/python",
    ] {
        candidates.push(root.join(relative));
    }

    let mut errors: Vec<String> = Vec::new();
    for python in candidates {
        // Defekte venv-Interpreter ueberspringen (Start scheitert sofort).
        if !python.is_file() || !python_works(&python) {
            continue;
        }
        match spawn_python_binary(&python, root) {
            Ok(child) => return Ok(child),
            Err(error) => errors.push(error),
        }
    }

    // Kein venv gefunden: System-Python aus dem PATH (Linux).
    if root.join("main.py").is_file() {
        for name in ["python3", "python"] {
            match spawn_python_binary(name, root) {
                Ok(child) => return Ok(child),
                Err(error) => errors.push(error),
            }
        }
    }

    if errors.is_empty() {
        Err(format!(
            "kein startfaehiger Python gefunden (venv fehlt oder ist defekt): {}",
            root.display()
        ))
    } else {
        Err(errors.join("; "))
    }
}

/// Startet die echte alte PySide-Desktop-App als optionalen Fallback
/// (JARVIS_DESKTOP_UI=native). Standard ist die Tauri-Oberflaeche.
fn launch_native() -> bool {
    let root = project_root();
    let mut candidates: Vec<PathBuf> = Vec::new();

    if let Some(path) = env::var_os("JARVIS_NATIVE_EXE") {
        candidates.push(PathBuf::from(path));
    }
    let current_exe = env::current_exe().ok();
    if let Some(directory) = current_exe.as_deref().and_then(Path::parent) {
        candidates.push(directory.join("Jarvis.exe"));
        candidates.push(directory.join("Jarvis"));
    }
    candidates.push(root.join("dist/Jarvis/Jarvis.exe"));
    candidates.push(root.join("dist-linux/Jarvis"));
    candidates.push(root.join("dist-linux/Jarvis-tauri"));

    for exe in candidates {
        // Nicht die Tauri-Huelle selbst starten: sonst Endlosschleife.
        if !exe.is_file() || current_exe.as_deref() == Some(exe.as_path()) {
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
        root.join("venv-linux/bin/python3"),
        root.join("venv-linux/bin/python"),
        root.join("venv/bin/python3"),
        root.join("venv/bin/python"),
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

fn spawn_backend() -> Result<Child, String> {
    let root = project_root();
    let mut errors: Vec<String> = Vec::new();

    if let Some(path) = env::var_os("JARVIS_BACKEND_EXE") {
        let path = PathBuf::from(path);
        if path.is_file() {
            match spawn_headless(&path, &root) {
                Ok(child) => return Ok(child),
                Err(error) => errors.push(error),
            }
        }
    }

    // Fertige Installation: Backend liegt neben der Tauri-EXE.
    if let Ok(current) = env::current_exe() {
        if let Some(directory) = current.parent() {
            for name in ["jarvis-backend.exe", "Jarvis.exe", "jarvis-backend", "Jarvis"] {
                let path = directory.join(name);
                // Nicht die Tauri-EXE selbst als Backend starten: sonst
                // startet Jarvis.exe immer wieder neue Fenster.
                if path == current || !path.is_file() {
                    continue;
                }
                match spawn_headless(&path, directory) {
                    Ok(child) => return Ok(child),
                    Err(error) => errors.push(error),
                }
            }
        }
    }

    match spawn_python(&root) {
        Ok(child) => Ok(child),
        Err(error) => {
            errors.push(error);
            Err(errors.join("; "))
        }
    }
}

fn stop_backend(child: &mut Child) {
    let pid = child.id();
    // Der Python-Starter startet unter Windows einen zweiten Prozess. Ohne
    // Prozessbaum-Kill bliebe der nach dem Schliessen von Tauri zurueck.
    #[cfg(windows)]
    {
        let _ = Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
    }
    // Linux: Das Backend laeuft in einer eigenen Prozessgruppe (siehe
    // spawn_headless/spawn_python_binary). Ein blosses child.kill() beendet
    // nur den Starter; llama-server, Whisper oder der multiprocessing-Helfer
    // blieben zurueck und hielten VRAM bzw. den Port. Erst SIGTERM an die
    // Gruppe (sanftes Aufraeumen), nach kurzer Frist SIGKILL.
    #[cfg(unix)]
    {
        let group = format!("-{pid}");
        let _ = Command::new("kill")
            .args(["-s", "TERM", "--", &group])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        let deadline = Instant::now() + Duration::from_secs(3);
        while Instant::now() < deadline {
            match child.try_wait() {
                Ok(None) => std::thread::sleep(Duration::from_millis(100)),
                _ => break,
            }
        }
        let _ = Command::new("kill")
            .args(["-s", "KILL", "--", &group])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .status();
        let _ = child.kill();
    }
    #[cfg(not(unix))]
    {
        let _ = child.kill();
    }
    let _ = child.wait();
}

#[tauri::command]
fn backend_status() -> Option<&'static str> {
    backend_url()
}

/// Statuszeile fuer das Startfenster ("Backend startet ..." / Fehlertext).
#[tauri::command]
fn backend_diag(state: tauri::State<'_, BackendDiag>) -> String {
    state.0.lock().map(|text| text.clone()).unwrap_or_default()
}

/// Laeuft der von uns gestartete Backend-Prozess noch? Raeumt beendete
/// Prozesse aus dem Zustand, damit der Waechter neu starten kann.
fn child_alive(app: &tauri::AppHandle) -> bool {
    let state = app.state::<BackendState>();
    let mut slot = state.0.lock().unwrap();
    if let Some(child) = slot.as_mut() {
        match child.try_wait() {
            Ok(None) => return true,
            Ok(Some(status)) => println!("Jarvis-Backend beendet ({status})"),
            Err(_) => {}
        }
        *slot = None;
    }
    false
}

/// Haelt das Backend dauerhaft am Leben: startet es, wenn keines antwortet,
/// und startet es nach einem Absturz erneut. Laeuft bis die App endet.
fn supervise_backend(app: tauri::AppHandle) {
    let mut attempt: u32 = 0;
    let mut next_try = Instant::now();

    loop {
        if backend_url().is_some() {
            attempt = 0;
            set_diag(&app, "Bereit");
            std::thread::sleep(Duration::from_secs(2));
            child_alive(&app);
            continue;
        }

        // Start laeuft noch? Dann warten.
        if child_alive(&app) {
            std::thread::sleep(SUPERVISOR_POLL);
            continue;
        }

        if Instant::now() < next_try {
            std::thread::sleep(SUPERVISOR_POLL);
            continue;
        }

        attempt += 1;
        match spawn_backend() {
            Ok(child) => {
                set_diag(&app, format!("Backend startet (Versuch {attempt}) ..."));
                *app.state::<BackendState>().0.lock().unwrap() = Some(child);
                let deadline = Instant::now() + BACKEND_START_TIMEOUT;
                while Instant::now() < deadline {
                    if backend_url().is_some() || !child_alive(&app) {
                        break;
                    }
                    std::thread::sleep(SUPERVISOR_POLL);
                }
            }
            Err(message) => set_diag(&app, format!("Backend startet nicht: {message}")),
        }

        if backend_url().is_none() {
            // Nach mehreren Fehlversuchen langsamer wiederholen, aber nie
            // aufgeben: Jarvis soll immer ein Backend haben.
            next_try = Instant::now()
                + if attempt >= 3 {
                    set_diag(
                        &app,
                        format!(
                            "Backend startet nicht. Log: {}",
                            backend_log_path().display()
                        ),
                    );
                    Duration::from_secs(10)
                } else {
                    Duration::from_secs(2)
                };
        }
    }
}

/// Holt das (per X nur ausgeblendete) Hauptfenster zurueck in den Vordergrund.
fn show_main_window(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

fn single_instance_addr() -> SocketAddr {
    ([127, 0, 0, 1], SINGLE_INSTANCE_PORT).into()
}

/// Meldet einer laufenden Tauri-Huelle, ihr Fenster zu zeigen. Liefert nur
/// dann `true`, wenn dort wirklich Jarvis antwortet - nicht ein fremdes
/// Programm, das zufaellig denselben Port belegt.
fn notify_running_instance() -> bool {
    let Ok(mut stream) = TcpStream::connect_timeout(
        &single_instance_addr(),
        Duration::from_millis(700),
    ) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_millis(1200)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(500)));
    if stream.write_all(b"show\n").is_err() {
        return false;
    }
    let mut reply = [0_u8; 16];
    match stream.read(&mut reply) {
        Ok(n) if n > 0 => String::from_utf8_lossy(&reply[..n]).trim() == "jarvis",
        _ => false,
    }
}

/// Nimmt "show"-Anfragen spaeterer Starts entgegen. Der Listener laeuft
/// bereits vor dem Tauri-Fenster, damit ein zweiter Start sofort erkannt
/// wird und kein zweites WebView/Backend entsteht. Anfragen, die vor dem
/// Fenster eintreffen, werden als `pending_show` gemerkt und im Setup
/// angezeigt.
fn spawn_instance_listener(
    listener: TcpListener,
    app_slot: Arc<Mutex<Option<tauri::AppHandle>>>,
    pending_show: Arc<AtomicBool>,
) {
    std::thread::spawn(move || {
        for incoming in listener.incoming() {
            let Ok(mut stream) = incoming else { break };
            let _ = stream.set_read_timeout(Some(Duration::from_millis(300)));
            let _ = stream.set_write_timeout(Some(Duration::from_millis(300)));
            let mut buf = [0_u8; 32];
            let _ = stream.read(&mut buf);
            let _ = stream.write_all(b"jarvis\n");
            let app = app_slot.lock().ok().and_then(|slot| slot.clone());
            match app {
                Some(app_handle) => {
                    let target = app_handle.clone();
                    let _ = app_handle.run_on_main_thread(move || {
                        show_main_window(&target);
                    });
                }
                None => pending_show.store(true, Ordering::SeqCst),
            }
        }
    });
}

/// Ein kleiner HTTP-Aufruf direkt an das lokale Backend. Die Tauri-Huelle
/// hat keinen HTTP-Client; ein TCP-Stream reicht fuer die zwei Endpunkte.
fn http_json(port: u16, method: &str, path: &str, body: Option<&str>) -> Option<String> {
    let address = format!("127.0.0.1:{port}").parse().ok()?;
    let mut stream =
        TcpStream::connect_timeout(&address, Duration::from_millis(500)).ok()?;
    let _ = stream.set_read_timeout(Some(Duration::from_millis(900)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(900)));
    let body = body.unwrap_or("");
    let request = format!(
        "{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: {}\r\n\r\n{body}",
        body.len()
    );
    if stream.write_all(request.as_bytes()).is_err() {
        return None;
    }
    let mut response = String::new();
    if stream.read_to_string(&mut response).is_err() {
        return None;
    }
    let (_, payload) = response.split_once("\r\n\r\n")?;
    Some(payload.trim().to_string())
}

fn fetch_json(port: u16, path: &str) -> Option<String> {
    http_json(port, "GET", path, None)
}

/// Welcher der beiden moeglichen Backend-Ports antwortet? 8538 ist der
/// Tauri-/HTTPS-Port, 8537 der klassische Web-Port.
fn api_port() -> Option<u16> {
    [8538_u16, 8537_u16].into_iter().find(|port| {
        fetch_json(*port, "/api/health")
            .map(|payload| payload.contains("\"ok\"") && payload.contains("true"))
            .unwrap_or(false)
    })
}

/// Entfernt Leerraum ausserhalb von JSON-Strings. Die Flask-Antwort ist
/// kompakt, aber ein anderer Backend-Build darf trotzdem lesbar sein.
fn compact_json(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut in_string = false;
    let mut escaped = false;
    for ch in text.chars() {
        if in_string {
            out.push(ch);
            if escaped {
                escaped = false;
            } else if ch == '\\' {
                escaped = true;
            } else if ch == '"' {
                in_string = false;
            }
            continue;
        }
        if ch == '"' {
            in_string = true;
            out.push(ch);
        } else if !ch.is_whitespace() {
            out.push(ch);
        }
    }
    out
}

fn json_bool(text: &str, key: &str, default: bool) -> bool {
    let compact = compact_json(text);
    let needle = format!("\"{key}\":");
    if let Some(pos) = compact.find(&needle) {
        let rest = &compact[pos + needle.len()..];
        if rest.starts_with("true") {
            return true;
        }
        if rest.starts_with("false") {
            return false;
        }
    }
    default
}

fn json_string(text: &str, key: &str) -> Option<String> {
    let compact = compact_json(text);
    let needle = format!("\"{key}\":\"");
    let pos = compact.find(&needle)?;
    let rest = &compact[pos + needle.len()..];
    let end = rest.find('"')?;
    Some(rest[..end].to_string())
}

/// Liest alle 2 s den Sprachzustand und schreibt Statuszeile, Haekchen und
/// Tooltip. Bei offener Bestaetigung holt sie das Fenster nach vorn.
fn refresh_tray_status(app: &tauri::AppHandle) {
    let Some(port) = api_port() else {
        if let Some(menu_state) = app.try_state::<TrayMenuState>() {
            let _ = menu_state.status.set_text("Jarvis: Kern startet ...");
            let _ = menu_state.voice.set_checked(false);
        }
        if let Some(tray) = app.tray_by_id("jarvis-tray") {
            let _ = tray.set_tooltip(Some("Jarvis startet ..."));
        }
        return;
    };

    let voice = fetch_json(port, "/api/desktop/voice").unwrap_or_default();
    let state = fetch_json(port, "/api/desktop/state").unwrap_or_default();
    let enabled = json_bool(&voice, "enabled", false);
    let voice_state = json_string(&voice, "state").unwrap_or_else(|| "off".into());
    let confirm = json_bool(&state, "confirm", false);
    let mic_ok = json_bool(&state, "signal_ok", true);
    let mic_label = json_string(&state, "label").unwrap_or_default();

    if confirm {
        // Bestaetigung offen: Fenster EINMAL passiv zeigen, aber niemals
        // set_focus() aus der Poll-Schleife aufrufen. Sonst wird alle 2 s
        // der Tastaturfokus aus dem gerade benutzten Fenster geraubt.
        if let Some(menu_state) = app.try_state::<TrayMenuState>() {
            if !menu_state.confirm_shown.swap(true, Ordering::SeqCst) {
                if let Some(window) = app.get_webview_window("main") {
                    if !window.is_visible().unwrap_or(false)
                        || window.is_minimized().unwrap_or(false)
                    {
                        let _ = window.show();
                        let _ = window.unminimize();
                    }
                }
            }
        }
    } else if let Some(menu_state) = app.try_state::<TrayMenuState>() {
        menu_state.confirm_shown.store(false, Ordering::SeqCst);
    }

    let status = if confirm {
        "Best\u{e4}tigung offen"
    } else if !enabled {
        "Sprachsteuerung: aus"
    } else if mic_label.is_empty() {
        "Sprachsteuerung: startet ..."
    } else if !mic_ok {
        "Mikro: kein Signal"
    } else if voice_state == "listening" {
        "Sprachsteuerung: h\u{f6}rt zu"
    } else if voice_state == "transcribing" {
        "Sprachsteuerung: versteht ..."
    } else {
        "Sprachsteuerung: an (Hey Jarvis)"
    };

    if let Some(menu_state) = app.try_state::<TrayMenuState>() {
        let _ = menu_state.status.set_text(status);
        // "an" umfasst auch eine kurze Einzelaufnahme; der Status nennt sie.
        let _ = menu_state.voice.set_checked(enabled);
    }
    if let Some(tray) = app.tray_by_id("jarvis-tray") {
        let tooltip = format!("{status} \u{2013} Rechtsklick f\u{fc}r Men\u{fc}");
        let _ = tray.set_tooltip(Some(tooltip.as_str()));
    }
}

/// Schaltet den Dauerbetrieb um (nicht die kurze Einzelaufnahme).
fn toggle_voice(app: &tauri::AppHandle) {
    let app = app.clone();
    std::thread::spawn(move || {
        if let Some(port) = api_port() {
            let voice = fetch_json(port, "/api/desktop/voice").unwrap_or_default();
            let enabled = json_bool(&voice, "enabled", false);
            let body = format!("{{\"enabled\":{}}}", !enabled);
            let _ = http_json(port, "POST", "/api/desktop/voice", Some(&body));
            std::thread::sleep(Duration::from_millis(400));
        }
        refresh_tray_status(&app);
    });
}

fn request_listen(app: &tauri::AppHandle) {
    let app = app.clone();
    std::thread::spawn(move || {
        if let Some(port) = api_port() {
            let _ = http_json(port, "POST", "/api/desktop/listen", Some("{}"));
            std::thread::sleep(Duration::from_millis(200));
        }
        refresh_tray_status(&app);
    });
}

fn post_command(app: &tauri::AppHandle, path: &'static str) {
    let app = app.clone();
    std::thread::spawn(move || {
        if let Some(port) = api_port() {
            let _ = http_json(port, "POST", path, Some("{}"));
            std::thread::sleep(Duration::from_millis(200));
        }
        refresh_tray_status(&app);
    });
}

/// Kleines Status-Widget am Tray: zeigen/verstecken, ohne Fokus zu klauen.
fn toggle_widget(app: &tauri::AppHandle) {
    let Some(window) = app.get_webview_window("widget") else {
        return;
    };
    if window.is_visible().unwrap_or(false) {
        let _ = window.hide();
        return;
    }
    if WIDGET_LAYER_SHELL.load(Ordering::Relaxed) {
        // Layer-Shell-Fenster nehmen beim Anzeigen keinen Fokus.
        let _ = window.set_focusable(false);
        let _ = window.show();
        let _ = window.eval("window.__jarvisRefresh && window.__jarvisRefresh()");
        return;
    }
    // Fallback ohne Layer-Shell: KWin fokussiert neue Wayland-Fenster beim
    // Anzeigen, auch mit accept_focus(false). Deshalb vorheriges Fenster
    // merken, Widget zeigen, Fokus sofort per KWin zurueckgeben.
    let app = app.clone();
    std::thread::spawn(move || {
        let Some(window) = app.get_webview_window("widget") else {
            return;
        };
        let port = api_port();
        if let Some(port) = port {
            let _ = http_json(port, "POST", "/api/desktop/focus/remember", Some("{}"));
        }
        // Nicht fokussierbar: Tippen in anderen Fenstern bleibt moeglich.
        let _ = window.set_focusable(false);
        let _ = window.show();
        let _ = window.eval("window.__jarvisRefresh && window.__jarvisRefresh()");
        if let Some(port) = port {
            let _ = http_json(port, "POST", "/api/desktop/focus/restore", Some("{}"));
        }
    });
}

fn hide_widget(app: &tauri::AppHandle) {
    if let Some(window) = app.get_webview_window("widget") {
        let _ = window.hide();
    }
}

/// Liefert Status + Aktivitaet fuer das Widget als JSON-Text.
#[tauri::command]
fn tray_widget_state() -> String {
    let Some(port) = api_port() else {
        return r#"{"ok":false,"error":"Backend startet noch"}"#.to_string();
    };
    let null = || "null".to_string();
    let state = fetch_json(port, "/api/desktop/state")
        .filter(|s| !s.is_empty())
        .unwrap_or_else(null);
    let activity = fetch_json(port, "/api/desktop/activity")
        .filter(|s| !s.is_empty())
        .unwrap_or_else(null);
    let voice = fetch_json(port, "/api/desktop/voice")
        .filter(|s| !s.is_empty())
        .unwrap_or_else(null);
    format!(
        "{{\"ok\":true,\"state\":{state},\"activity\":{activity},\"voice\":{voice}}}"
    )
}

#[tauri::command]
fn tray_widget_action(action: String, key: Option<String>) -> String {
    let Some(port) = api_port() else {
        return r#"{"ok":false,"error":"Backend startet noch"}"#.to_string();
    };
    let key: String = key
        .unwrap_or_default()
        .chars()
        .filter(|c| c.is_ascii_hexdigit())
        .collect();
    let (path, body) = match action.as_str() {
        "confirm_yes" => (
            "/api/confirm",
            format!("{{\"key\":\"{key}\",\"approve\":true}}"),
        ),
        "confirm_no" => (
            "/api/confirm",
            format!("{{\"key\":\"{key}\",\"approve\":false}}"),
        ),
        "listen" => ("/api/desktop/listen", "{}".to_string()),
        "stop" => ("/api/desktop/stop", "{}".to_string()),
        _ => {
            return format!(
                "{{\"ok\":false,\"error\":\"Unbekannte Aktion: {}\"}}",
                action
            )
        }
    };
    http_json(port, "POST", path, Some(&body))
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| r#"{"ok":false,"error":"Keine Antwort vom Backend"}"#.to_string())
}

/// Verschiebt das Tray-Widget um (dx, dy) logische Pixel und begrenzt es
/// auf den aktuellen Bildschirm. Auf KDE Wayland laeuft das ueber die
/// Layer-Shell-Abstaende (rechts/unten), sonst ueber die Fensterposition.
#[cfg(target_os = "linux")]
fn widget_monitor_size(window: &tauri::WebviewWindow) -> (f64, f64) {
    let monitor = window
        .current_monitor()
        .ok()
        .flatten()
        .or_else(|| window.primary_monitor().ok().flatten());
    if let Some(m) = monitor {
        let scale = m.scale_factor();
        let size = m.size();
        if scale > 0.0 {
            return (
                size.width as f64 / scale,
                size.height as f64 / scale,
            );
        }
    }
    (1920.0, 1080.0)
}

#[tauri::command]
fn move_tray_widget(
    app: tauri::AppHandle,
    dx: f64,
    dy: f64,
) -> Result<(), String> {
    if !dx.is_finite() || !dy.is_finite() {
        return Ok(());
    }
    let window = app
        .get_webview_window("widget")
        .ok_or_else(|| "Widget nicht gefunden".to_string())?;
    let step_x = dx.round() as i32;
    let step_y = dy.round() as i32;
    if step_x == 0 && step_y == 0 {
        return Ok(());
    }
    if WIDGET_LAYER_SHELL.load(Ordering::Relaxed) {
        #[cfg(target_os = "linux")]
        {
            let (sw, sh) = widget_monitor_size(&window);
            // Anker sind RIGHT/BOTTOM: nach rechts ziehen verkleinert den
            // rechten Abstand, nach unten ziehen den unteren Abstand.
            let max_right = (sw - 360.0).max(0.0).round() as i32;
            let max_bottom = (sh - 220.0).max(0.0).round() as i32;
            let current_right = WIDGET_RIGHT_MARGIN.load(Ordering::Relaxed);
            let current_bottom = WIDGET_BOTTOM_MARGIN.load(Ordering::Relaxed);
            let new_right = (current_right - step_x).clamp(0, max_right);
            let new_bottom = (current_bottom - step_y).clamp(0, max_bottom);
            WIDGET_RIGHT_MARGIN.store(new_right, Ordering::Relaxed);
            WIDGET_BOTTOM_MARGIN.store(new_bottom, Ordering::Relaxed);
            layer_shell::set_margins(&window, new_right, new_bottom);
        }
    } else {
        let pos = window.outer_position().map_err(|e| e.to_string())?;
        let next = tauri::PhysicalPosition::new(pos.x + step_x, pos.y + step_y);
        window.set_position(next).map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[tauri::command]
fn open_main_from_widget(app: tauri::AppHandle) {
    hide_widget(&app);
    show_main_window(&app);
}

#[tauri::command]
fn hide_tray_widget(app: tauri::AppHandle) {
    hide_widget(&app);
}

// ---------------------------------------------------------------------------
// Pop-out-Fenster: Handy-Bildschirm und Handy-Kamera (frei verschiebbar)
// ---------------------------------------------------------------------------

fn popout_kind(kind: &str) -> Option<&'static str> {
    match kind {
        "screen" => Some("screen"),
        "camera" => Some("camera"),
        _ => None,
    }
}

fn popout_kind_from_label(label: &str) -> Option<&'static str> {
    match label {
        "phone-popout-screen" => Some("screen"),
        "phone-popout-camera" => Some("camera"),
        _ => None,
    }
}

fn popout_label(kind: &str) -> String {
    format!("phone-popout-{kind}")
}

fn popout_title(kind: &str) -> &'static str {
    if kind == "camera" {
        "Handy-Kamera"
    } else {
        "Handy-Bildschirm"
    }
}

fn popout_min_size(kind: &str) -> (f64, f64) {
    if kind == "camera" {
        (320.0, 260.0)
    } else {
        (360.0, 260.0)
    }
}

fn popout_default_size(kind: &str) -> (f64, f64) {
    if kind == "camera" {
        (640.0, 480.0)
    } else {
        (900.0, 560.0)
    }
}

/// Eigene Datei in JarvisData/data/ (config.json bleibt unberuehrt).
fn popout_geometry_path() -> PathBuf {
    project_root()
        .join("JarvisData")
        .join("data")
        .join("phone-popouts.cfg")
}

/// KDE Plasma Wayland erlaubt Programmen nicht, ihre Fensterposition selbst
/// zu setzen. Dort wird nur die Groesse gespeichert und wiederhergestellt.
fn is_wayland() -> bool {
    if env::var("XDG_SESSION_TYPE")
        .map(|v| v.eq_ignore_ascii_case("wayland"))
        .unwrap_or(false)
    {
        return true;
    }
    env::var_os("WAYLAND_DISPLAY")
        .map(|v| !v.is_empty())
        .unwrap_or(false)
}

fn load_popout_geometry(kind: &str) -> (Option<(f64, f64)>, Option<(f64, f64)>) {
    let path = popout_geometry_path();
    let Ok(text) = fs::read_to_string(&path) else {
        return (None, None);
    };
    let mut size = None;
    let mut pos = None;
    let size_key = format!("{kind}.size");
    let pos_key = format!("{kind}.pos");
    for line in text.lines() {
        let Some((key, val)) = line.split_once('=') else {
            continue;
        };
        let key = key.trim();
        let val = val.trim();
        if key == size_key {
            if let Some((w, h)) = val.split_once('x') {
                if let (Ok(w), Ok(h)) = (w.trim().parse::<f64>(), h.trim().parse::<f64>()) {
                    if w >= 100.0 && h >= 100.0 {
                        size = Some((w, h));
                    }
                }
            }
        } else if key == pos_key && !is_wayland() {
            if let Some((x, y)) = val.split_once(',') {
                if let (Ok(x), Ok(y)) = (x.trim().parse::<f64>(), y.trim().parse::<f64>()) {
                    pos = Some((x, y));
                }
            }
        }
    }
    (size, pos)
}

fn write_popout_geometry(kind: &str, size: Option<(f64, f64)>, pos: Option<(f64, f64)>) {
    let mut updates: Vec<(String, String)> = Vec::new();
    if let Some((w, h)) = size {
        updates.push((
            format!("{kind}.size"),
            format!("{}x{}", w.round() as i64, h.round() as i64),
        ));
    }
    if let Some((x, y)) = pos {
        updates.push((
            format!("{kind}.pos"),
            format!("{},{}", x.round() as i64, y.round() as i64),
        ));
    }
    if updates.is_empty() {
        return;
    }
    let path = popout_geometry_path();
    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }
    let mut lines: Vec<(String, String)> = Vec::new();
    if let Ok(text) = fs::read_to_string(&path) {
        for line in text.lines() {
            if let Some((key, val)) = line.split_once('=') {
                let key = key.trim().to_string();
                if !key.is_empty() {
                    lines.push((key, val.trim().to_string()));
                }
            }
        }
    }
    for (key, val) in updates {
        if let Some(existing) = lines.iter_mut().find(|(k, _)| *k == key) {
            existing.1 = val;
        } else {
            lines.push((key, val));
        }
    }
    let out = lines
        .iter()
        .map(|(k, v)| format!("{k}={v}"))
        .collect::<Vec<_>>()
        .join("\n")
        + "\n";
    let _ = fs::write(&path, out);
}

fn save_popout_geometry_window(kind: &str, window: &tauri::Window) {
    let scale = window.scale_factor().unwrap_or(1.0);
    if scale <= 0.0 {
        return;
    }
    let size = window.inner_size().ok().map(|s| {
        (
            s.width as f64 / scale,
            s.height as f64 / scale,
        )
    });
    let pos = if is_wayland() {
        None
    } else {
        window
            .outer_position()
            .ok()
            .map(|p| (p.x as f64 / scale, p.y as f64 / scale))
    };
    write_popout_geometry(kind, size, pos);
}

fn save_popout_geometry_webview(kind: &str, window: &tauri::WebviewWindow) {
    let scale = window.scale_factor().unwrap_or(1.0);
    if scale <= 0.0 {
        return;
    }
    let size = window.inner_size().ok().map(|s| {
        (
            s.width as f64 / scale,
            s.height as f64 / scale,
        )
    });
    let pos = if is_wayland() {
        None
    } else {
        window
            .outer_position()
            .ok()
            .map(|p| (p.x as f64 / scale, p.y as f64 / scale))
    };
    write_popout_geometry(kind, size, pos);
}

fn destroy_popout(app: &tauri::AppHandle, kind: &str) -> bool {
    if let Some(win) = app.get_webview_window(&popout_label(kind)) {
        save_popout_geometry_webview(kind, &win);
        let _ = win.destroy();
        true
    } else {
        false
    }
}

#[tauri::command]
fn open_phone_popout(app: tauri::AppHandle, kind: String) -> Result<(), String> {
    let Some(kind) = popout_kind(&kind) else {
        return Err("Unbekanntes Fenster".to_string());
    };
    let label = popout_label(kind);
    if let Some(win) = app.get_webview_window(&label) {
        let _ = win.show();
        let _ = win.unminimize();
        let _ = win.set_focus();
        return Ok(());
    }
    let Some(base) = backend_url() else {
        return Err("Backend nicht erreichbar".to_string());
    };
    let base = base.trim_end_matches("/?ui=plasma");
    let url = format!("{base}/static/phone-popout.html?kind={kind}");
    let parsed = tauri::Url::parse(&url).map_err(|e| e.to_string())?;
    let (default_w, default_h) = popout_default_size(kind);
    let (min_w, min_h) = popout_min_size(kind);
    let (saved_size, saved_pos) = load_popout_geometry(kind);
    let (w, h) = saved_size.unwrap_or((default_w, default_h));
    let win = WebviewWindowBuilder::new(&app, &label, WebviewUrl::External(parsed))
        .title(popout_title(kind))
        .inner_size(w, h)
        .min_inner_size(min_w, min_h)
        .resizable(true)
        .decorations(true)
        .build()
        .map_err(|e| e.to_string())?;
    if let Some((x, y)) = saved_pos {
        if !is_wayland() {
            let _ = win.set_position(tauri::Position::Logical(
                tauri::LogicalPosition::new(x, y),
            ));
        }
    }
    let save_win = win.clone();
    let last_save = Arc::new(Mutex::new(Instant::now() - Duration::from_millis(500)));
    win.on_window_event(move |event| match event {
        WindowEvent::Resized(_) | WindowEvent::Moved(_) => {
            let Ok(mut last) = last_save.lock() else {
                return;
            };
            if last.elapsed() >= Duration::from_millis(250) {
                *last = Instant::now();
                save_popout_geometry_webview(kind, &save_win);
            }
        }
        WindowEvent::CloseRequested { .. } => {
            save_popout_geometry_webview(kind, &save_win);
        }
        _ => {}
    });
    Ok(())
}

/// Vom Hauptfenster: Fenster schliessen, ohne ein "Beenden"-Ereignis zu senden.
#[tauri::command]
fn close_phone_popout(app: tauri::AppHandle, kind: String) -> Result<(), String> {
    let Some(kind) = popout_kind(&kind) else {
        return Ok(());
    };
    destroy_popout(&app, kind);
    Ok(())
}

/// Aus dem Pop-out ("Beenden"): Anzeige stoppen, Freigabe am Handy laeuft
/// weiter. Das Hauptfenster bekommt das Ereignis fuer den Neu-Oeffnen-Knopf.
#[tauri::command]
fn popout_close(app: tauri::AppHandle, kind: String) -> Result<(), String> {
    let Some(kind) = popout_kind(&kind) else {
        return Ok(());
    };
    if destroy_popout(&app, kind) {
        let _ = app.emit("phone-popout-closed", kind);
    }
    Ok(())
}

/// Aus dem Pop-out ("Zurueck ins Hauptfenster"): Fenster schliessen und im
/// Hauptfenster andocken.
#[tauri::command]
fn popout_dock(app: tauri::AppHandle, kind: String) -> Result<(), String> {
    let Some(kind) = popout_kind(&kind) else {
        return Ok(());
    };
    if destroy_popout(&app, kind) {
        let _ = app.emit("phone-popout-dock", kind);
    }
    Ok(())
}

#[tauri::command]
fn popout_set_always_on_top(
    app: tauri::AppHandle,
    kind: String,
    on: bool,
) -> Result<bool, String> {
    let kind = popout_kind(&kind).ok_or_else(|| "Unbekanntes Fenster".to_string())?;
    let win = app
        .get_webview_window(&popout_label(kind))
        .ok_or_else(|| "Fenster nicht offen".to_string())?;
    win.set_always_on_top(on).map_err(|e| e.to_string())?;
    Ok(on)
}

#[tauri::command]
fn popout_toggle_fullscreen(
    app: tauri::AppHandle,
    kind: String,
) -> Result<bool, String> {
    let kind = popout_kind(&kind).ok_or_else(|| "Unbekanntes Fenster".to_string())?;
    let win = app
        .get_webview_window(&popout_label(kind))
        .ok_or_else(|| "Fenster nicht offen".to_string())?;
    let next = !win.is_fullscreen().unwrap_or(false);
    win.set_fullscreen(next).map_err(|e| e.to_string())?;
    Ok(next)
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

    // Einzelinstanz-Schutz VOR dem Erzeugen von WebView und Fenster: Ein
    // zweiter Start (z.B. erneuter Klick auf das Desktop-Symbol) soll das
    // bestehende Fenster zeigen und sich sofort beenden. Vorher blieb die
    // zweite Tauri-Huelle mit eigenem WebKit-Prozess und Backend-Versuch
    // haengen und verbrauchte dauerhaft CPU.
    let allow_multi = env::var("JARVIS_ALLOW_MULTI").ok().as_deref() == Some("1");
    let mut instance_listener: Option<TcpListener> = None;
    if !allow_multi {
        match TcpListener::bind(single_instance_addr()) {
            Ok(listener) => instance_listener = Some(listener),
            Err(error) if error.kind() == std::io::ErrorKind::AddrInUse => {
                if notify_running_instance() {
                    println!("Jarvis laeuft bereits - vorhandenes Fenster wird angezeigt.");
                    return;
                }
                eprintln!(
                    "Einzelinstanz-Port belegt, aber keine Jarvis-Antwort - starte trotzdem."
                );
            }
            Err(error) => {
                eprintln!("Einzelinstanz-Port nicht belegbar ({error}) - starte ohne Schutz.");
            }
        }
    }
    let instance_app: Arc<Mutex<Option<tauri::AppHandle>>> = Arc::new(Mutex::new(None));
    let pending_show = Arc::new(AtomicBool::new(false));
    if let Some(listener) = instance_listener {
        spawn_instance_listener(listener, instance_app.clone(), pending_show.clone());
    }

    tauri::Builder::default()
        .manage(BackendState(Mutex::new(None)))
        .manage(BackendDiag(Mutex::new(String::from(
            "Backend wird vorbereitet ...",
        ))))
        .invoke_handler(tauri::generate_handler![
            backend_status,
            backend_diag,
            tray_widget_state,
            tray_widget_action,
            open_main_from_widget,
            hide_tray_widget,
            move_tray_widget,
            open_phone_popout,
            close_phone_popout,
            popout_close,
            popout_dock,
            popout_set_always_on_top,
            popout_toggle_fullscreen
        ])
        .setup(move |app| {
            // Fenster-Icon explizit setzen: sonst zeigt Windows in der
            // Taskleiste das generische Exe-Icon statt des Jarvis-Orbs.
            if let Some(win) = app.get_webview_window("main") {
                if let Ok(icon) =
                    tauri::image::Image::from_bytes(include_bytes!("../icons/icon.png"))
                {
                    let _ = win.set_icon(icon);
                }
            }
            // Kleines, immer sichtbares Status-Widget (startet unsichtbar).
            match WebviewWindowBuilder::new(
                app,
                "widget",
                WebviewUrl::App("widget.html".into()),
            )
            .title("Jarvis Status")
            .inner_size(360.0, 220.0)
            .min_inner_size(360.0, 220.0)
            .max_inner_size(360.0, 220.0)
            .resizable(false)
            .decorations(false)
            .always_on_top(true)
            .skip_taskbar(true)
            .visible(false)
            .focused(false)
            .shadow(false)
            .build()
            {
                Ok(win) => {
                    let layer_ok = layer_shell::setup(&win);
                    WIDGET_LAYER_SHELL.store(layer_ok, Ordering::Relaxed);
                    if !layer_ok {
                        eprintln!("Widget: Layer-Shell nicht verfuegbar, nutze normalen Fokus-Fallback");
                    }
                    let _ = win.set_focusable(false);
                }
                Err(err) => eprintln!("Widget-Fenster konnte nicht erstellt werden: {err}"),
            }
            // System-Tray als Bedienzentrale: Statuszeile, "Jetzt zuhoeren",
            // Sprachschalter, Stopp, Oeffnen, Beenden. Das X blendet nur aus.
            let status = MenuItem::with_id(
                app,
                "tray-status",
                "Sprachsteuerung: aus",
                false,
                None::<&str>,
            )?;
            let act_listen = MenuItem::with_id(
                app, "listen", "Jetzt zuh\u{f6}ren", true, None::<&str>,
            )?;
            let act_voice = CheckMenuItem::with_id(
                app,
                "voice",
                "Sprachsteuerung an/aus",
                true,
                false,
                None::<&str>,
            )?;
            let act_stop = MenuItem::with_id(
                app, "stop", "Antwort stoppen", true, None::<&str>,
            )?;
            let act_show = MenuItem::with_id(
                app,
                "show",
                "Jarvis \u{f6}ffnen",
                true,
                None::<&str>,
            )?;
            let act_widget = MenuItem::with_id(
                app,
                "widget",
                "Widget \u{f6}ffnen",
                true,
                None::<&str>,
            )?;
            let separator = PredefinedMenuItem::separator(app)?;
            let separator2 = PredefinedMenuItem::separator(app)?;
            let act_quit = MenuItem::with_id(app, "quit", "Beenden", true, None::<&str>)?;
            let tray_menu = Menu::with_items(
                app,
                &[
                    &status,
                    &act_listen,
                    &act_voice,
                    &act_stop,
                    &separator,
                    &act_show,
                    &act_widget,
                    &separator2,
                    &act_quit,
                ],
            )?;
            app.manage(TrayMenuState {
                status: status.clone(),
                voice: act_voice.clone(),
                confirm_shown: AtomicBool::new(false),
            });
            let tray_icon =
                tauri::image::Image::from_bytes(include_bytes!("../icons/icon.png"))?;
            let tray_click_app = app.handle().clone();
            TrayIconBuilder::with_id("jarvis-tray")
                .icon(tray_icon)
                .tooltip("Jarvis \u{2013} Linksklick: Widget, Rechtsklick: Men\u{fc}")
                .menu(&tray_menu)
                .show_menu_on_left_click(false)
                .on_tray_icon_event(move |_tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        toggle_widget(&tray_click_app);
                    }
                })
                .on_menu_event(|app, event| match event.id().as_ref() {
                    "show" => {
                        println!("Tray: Jarvis oeffnen");
                        hide_widget(app);
                        show_main_window(app);
                    }
                    "widget" => {
                        println!("Tray: Widget umschalten");
                        toggle_widget(app);
                    }
                    "listen" => {
                        println!("Tray: Jetzt zuhoeren");
                        request_listen(app);
                    }
                    "voice" => {
                        println!("Tray: Sprachsteuerung umschalten");
                        toggle_voice(app);
                    }
                    "stop" => {
                        println!("Tray: Antwort stoppen");
                        post_command(app, "/api/desktop/stop");
                    }
                    "quit" => {
                        // Beendet die App; RunEvent::Exit stoppt das Backend.
                        println!("Tray: Beenden");
                        app.exit(0);
                    }
                    _ => {}
                })
                .build(app)?;

            let handle = app.handle().clone();
            std::thread::spawn(move || supervise_backend(handle));
            let tray_handle = app.handle().clone();
            std::thread::spawn(move || loop {
                refresh_tray_status(&tray_handle);
                std::thread::sleep(Duration::from_secs(2));
            });

            // Ab jetzt kann der Einzelinstanz-Listener das Fenster zeigen.
            // Kam die Anfrage schon waehrend des Starts, holen wir es hier
            // direkt nach vorn.
            if !allow_multi {
                if let Ok(mut slot) = instance_app.lock() {
                    *slot = Some(app.handle().clone());
                }
                if pending_show.swap(false, Ordering::SeqCst) {
                    show_main_window(app.handle());
                }
            }
            Ok(())
        })
        .on_window_event(|window, event| {
            if let WindowEvent::CloseRequested { api, .. } = event {
                let label = window.label().to_string();
                if let Some(kind) = popout_kind_from_label(&label) {
                    // X beim Pop-out = "Beenden": Groesse merken, Fenster
                    // zerstoeren (leert Anzeige/Puffer), Freigabe am Handy
                    // laeuft weiter. Das Hauptfenster zeigt den Neu-Oeffnen-Knopf.
                    api.prevent_close();
                    save_popout_geometry_window(kind, window);
                    let app = window.app_handle().clone();
                    let _ = window.destroy();
                    let _ = app.emit("phone-popout-closed", kind);
                    return;
                }
                // X = nur ausblenden, Jarvis laeuft im Tray weiter.
                api.prevent_close();
                let _ = window.hide();
                println!("Fenster ausgeblendet - Jarvis laeuft im Tray weiter");
            }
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
