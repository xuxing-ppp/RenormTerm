use std::collections::BTreeMap;
use std::time::{Duration, Instant};
use std::path::Path;
use unicode_width::{UnicodeWidthChar, UnicodeWidthStr};
use zellij_tile::prelude::actions::{Action, RunCommandAction};
use zellij_tile::prelude::*;

#[derive(Default)]
struct Popup {
    config: BTreeMap<String, String>,
    pane: Option<PaneId>,
    size: (usize, usize),
    hint_mode: String,
    hint_deadline: Option<Instant>,
    project_path: Option<String>,
}

register_plugin!(Popup);

fn compact_path(path: &str, width: usize) -> String {
    if path.width() <= width {
        return path.to_owned();
    }
    if width == 0 {
        return String::new();
    }
    let mut used = 1;
    let tail: Vec<_> = path.chars().rev().take_while(|character| {
        used += character.width().unwrap_or(0);
        used <= width
    }).collect();
    format!("…{}", tail.into_iter().rev().collect::<String>())
}

impl Popup {
    fn close_child(&mut self) {
        if let Some(pane) = self.pane.take() {
            close_pane_with_id(pane);
        }
    }

    fn show_hint(&self) {
        let Some(url) = self.config.get("url") else { return };
        let Some(text) = self.config.get(&format!("hint_{}", self.hint_mode)) else { return };
        let width = text.lines().map(|line| line.chars().count()).max().unwrap_or(1) + 2;
        let height = text.lines().count() + 2;
        let config = BTreeMap::from([
            ("hint_text".into(), text.clone()),
            ("hint_mode".into(), self.hint_mode.clone()),
        ]);
        open_plugin_popup_with_options(
            url.clone(), config, 0, 0, width, height,
            PopupOptions::default().focused(false).corner(PopupCorner::BottomRight)
                .outside_click(OutsideClick::Close),
        );
    }

    fn open(&self, command: RunCommandAction) {
        let Some(url) = self.config.get("url") else { return };
        let Some(entry) = self.config.get("entry") else { return };
        let [marker, action, token, session] = command.args.as_slice() else { return };
        if command.command.as_os_str() != "/bin/true" || marker != "renorm-popup"
            || !matches!(action.as_str(), "folder" | "recent" | "close" | "stop" | "queued")
        {
            return;
        }
        let config = BTreeMap::from([
            ("entry".into(), entry.clone()),
            ("action".into(), action.clone()),
            ("token".into(), token.clone()),
            ("session".into(), session.clone()),
        ]);
        let (width, height) = match action.as_str() {
            "folder" => (100, 32),
            "recent" => (90, 16),
            _ => (64, 12),
        };
        open_plugin_popup_with_options(
            url.clone(), config, 0, 0, width, height,
            PopupOptions::default().capture_all_keys(true).outside_click(OutsideClick::Block),
        );
    }
}

impl ZellijPlugin for Popup {
    fn load(&mut self, config: BTreeMap<String, String>) {
        self.config = config;
        if self.config.contains_key("project_bar") {
            let cwd = get_plugin_ids().initial_cwd;
            let path = self.config.get("home")
                .and_then(|home| cwd.strip_prefix(Path::new(home)).ok())
                .map(|relative| Path::new("~").join(relative)).unwrap_or(cwd);
            self.project_path = Some(path.to_string_lossy().chars().map(|character|
                if character.is_control() { '�' } else { character }).collect());
            set_selectable(false);
            subscribe(&[EventType::ModeUpdate]);
        } else if self.config.contains_key("hint_text") {
            subscribe(&[EventType::ModeUpdate]);
        } else if !self.config.contains_key("action") {
            subscribe(&[EventType::UserAction, EventType::ModeUpdate, EventType::Timer]);
        } else {
            subscribe(&[
                EventType::PermissionRequestResult, EventType::CommandPaneExited,
                EventType::BeforeClose, EventType::LiveViewStateChanged, EventType::Key,
            ]);
        }
        request_permission(&[
            PermissionType::ChangeApplicationState, PermissionType::InterceptInput,
            PermissionType::RunCommands, PermissionType::OpenTerminalsOrPlugins,
            PermissionType::ReadApplicationState, PermissionType::WriteToStdin,
            PermissionType::ReadPaneContents,
        ]);
    }

    fn update(&mut self, event: Event) -> bool {
        match event {
            Event::ModeUpdate(info) => {
                let mode = format!("{:?}", info.mode).to_ascii_lowercase();
                if self.project_path.is_some() {
                    if self.hint_mode == mode { return false; }
                    self.hint_mode = mode;
                    return true;
                }
                if let Some(expected) = self.config.get("hint_mode") {
                    if expected != &mode { close_self(); }
                } else if self.hint_mode != mode {
                    self.hint_mode = mode;
                    self.hint_deadline = None;
                    if self.config.contains_key(&format!("hint_{}", self.hint_mode)) {
                        let delay = self.config.get("hint_delay")
                            .and_then(|delay| delay.parse::<u64>().ok()).unwrap_or(250);
                        let delay = Duration::from_millis(delay);
                        self.hint_deadline = Some(Instant::now() + delay);
                        set_timeout(delay.as_secs_f64());
                    }
                }
            }
            Event::Timer(_) if self.hint_deadline.is_some() => {
                if let Some(deadline) = self.hint_deadline {
                    let now = Instant::now();
                    if now < deadline {
                        set_timeout((deadline - now).as_secs_f64());
                    } else {
                        self.hint_deadline = None;
                        self.show_hint();
                    }
                }
            }
            Event::UserAction(Action::RunInBackground { command }, client, _, None)
                if client == get_plugin_ids().client_id =>
            {
                self.open(command);
            }
            Event::PermissionRequestResult(PermissionStatus::Granted)
                if self.config.contains_key("action") && self.pane.is_none() =>
            {
                let args = vec![
                    "_manage", &self.config["action"], &self.config["token"], &self.config["session"],
                ];
                self.pane = open_command_pane_background(
                    CommandToRun::new_with_args(&self.config["entry"], args), BTreeMap::new(),
                );
                if self.pane.is_none() {
                    close_self();
                }
                return true;
            }
            Event::PermissionRequestResult(PermissionStatus::Denied)
                if self.config.contains_key("action") =>
            {
                close_self();
            }
            Event::LiveViewStateChanged { source_size: Some(_), input_captured: false, input_released_by: None, .. } => {
                set_live_view_input(true);
            }
            Event::Key(key) => {
                if let Some(pane) = self.pane {
                    send_key_to_session_pane(&self.config["session"], pane, key);
                } else if key.bare_key == BareKey::Esc {
                    close_self();
                }
            }
            Event::CommandPaneExited(id, ..) if self.pane == Some(PaneId::Terminal(id)) => {
                self.close_child();
                close_self();
            }
            Event::BeforeClose => self.close_child(),
            _ => {}
        }
        false
    }

    fn render(&mut self, rows: usize, cols: usize) {
        if let Some(path) = &self.project_path {
            if rows == 0 || cols == 0 { return; }
            let mode = self.hint_mode.to_ascii_uppercase();
            let mode = if mode.is_empty() { "NORMAL" } else { &mode };
            let status = format!("  {mode} ");
            let label = if cols >= 18 { " Project  " } else { "" };
            let status = if label.width() + path.width() + status.width() <= cols {
                status.as_str()
            } else {
                ""
            };
            let path = compact_path(path, cols - label.width() - status.width());
            print!("{label}{path}{status}");
            return;
        }
        if let Some(text) = self.config.get("hint_text") {
            for line in text.lines().take(rows) {
                println!(" {}", line.chars().take(cols.saturating_sub(1)).collect::<String>());
            }
            return;
        }
        let Some(pane) = self.pane else {
            println!("Opening…");
            return;
        };
        if rows > 0 && cols > 0 && self.size != (rows, cols) {
            self.size = (rows, cols);
            let mut view = LiveView::new(PaneAddress::local(&self.config["session"], pane), 0, 0, cols, rows);
            view.resize_allowed = Some(true);
            set_live_view(Some(view));
        }
    }
}
