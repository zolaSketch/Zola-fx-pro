// Zack Pilot native shell (Rust + Tauri 2) for Windows.
// Responsibilities (the Python core in ../src does everything else):
//   * start/stop the Python core sidecar (`zack-pilot serve`) on a local port,
//   * own the system-tray icon (Open / STOP agent / Quit),
//   * register the global hotkey Ctrl+Shift+Space to raise the main window,
//   * show a transparent always-on-top overlay window mirroring the action feed.
// NOTE: this shell builds on a Windows machine with the Tauri prerequisites
// (see ../packaging/BUILD_WINDOWS.md). It was NOT compiled in the Linux
// sandbox where Zack Pilot's core was developed and tested.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::sync::Mutex;
use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    Manager, WindowEvent,
};
use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};
use tauri_plugin_shell::ShellExt;

struct CoreChild(Mutex<Option<tauri_plugin_shell::process::CommandChild>>);

fn start_core(app: &tauri::AppHandle) -> tauri::Result<()> {
    let state = app.state::<CoreChild>();
    let mut slot = state.0.lock().unwrap();
    if slot.is_none() {
        let child = app
            .shell()
            .sidecar("zack-pilot")?
            .args(["serve", "--port", "8765", "--no-browser"])
            .spawn()?
            .1;
        *slot = Some(child);
        // Give the local server a moment to start listening.
        std::thread::sleep(std::time::Duration::from_millis(900));
        if let Some(w) = app.get_webview_window("main") {
            let _ = w.show();
            let _ = w.set_focus();
        }
    }
    Ok(())
}

fn stop_core(app: &tauri::AppHandle) {
    let state = app.state::<CoreChild>();
    if let Some(child) = state.0.lock().unwrap().take() {
        let _ = child.kill();
    }
}

fn raise_main(app: &tauri::AppHandle) {
    if let Some(w) = app.get_webview_window("main") {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_shell::init())
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(|app, shortcut, event| {
                    if event.state() == ShortcutState::Pressed
                        && shortcut.code == Code::Space
                        && shortcut.mods.contains(Modifiers::CONTROL)
                        && shortcut.mods.contains(Modifiers::SHIFT)
                    {
                        raise_main(app);
                    }
                })
                .build(),
        )
        .manage(CoreChild(Mutex::new(None)))
        .setup(|app| {
            let handle = app.handle().clone();

            // Tray menu: Open / STOP agent / Quit
            let open_i = MenuItem::with_id(app, "open", "Open Zack Pilot", true, None::<&str>)?;
            let stop_i = MenuItem::with_id(app, "stop", "STOP agent", true, None::<&str>)?;
            let quit_i = MenuItem::with_id(app, "quit", "Quit Zack Pilot", true, None::<&str>)?;
            let menu = Menu::with_items(app, &[&open_i, &stop_i, &quit_i])?;
            let _tray = TrayIconBuilder::with_id("main-tray")
                .menu(&menu)
                .tooltip("Zack Pilot — live computer-use agent")
                .on_menu_event({
                    let handle = handle.clone();
                    move |_app, event| match event.id.as_ref() {
                        "open" => raise_main(&handle),
                        "stop" => {
                            // Tell the Python core to stop the current task.
                            let _ = handle.shell().sidecar("zack-pilot");
                            if let Ok(mut c) = std::net::TcpStream::connect("127.0.0.1:8765") {
                                use std::io::Write;
                                let _ = c.write_all(b"POST /api/stop HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 2\r\n\r\n{}");
                            }
                        }
                        "quit" => {
                            stop_core(&handle);
                            handle.exit(0);
                        }
                        _ => {}
                    }
                })
                .on_tray_icon_event(|tray, event| {
                    if let TrayIconEvent::Click {
                        button: MouseButton::Left,
                        button_state: MouseButtonState::Up,
                        ..
                    } = event
                    {
                        raise_main(tray.app_handle());
                    }
                })
                .build(app)?;

            // Global hotkey Ctrl+Shift+Space raises the window from any app.
            let shortcut: Shortcut = "ctrl+shift+space".parse()?;
            app.global_shortcut().register(shortcut)?;

            // Start the Python core sidecar (web UI on 127.0.0.1:8765).
            start_core(app.handle())?;
            Ok(())
        })
        .on_window_event(|window, event| {
            // Closing the main window hides it to the tray instead of quitting,
            // so Esc-Esc / STOP keep working while the agent runs in the background.
            if window.label() == "main" {
                if let WindowEvent::CloseRequested { api, .. } = event {
                    api.prevent_close();
                    let _ = window.hide();
                }
            }
        })
        .run(tauri::generate_context!())
        .expect("error while running Zack Pilot shell");
}
