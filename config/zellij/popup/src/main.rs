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
    tab: Option<TabInfo>,
    project_bars: BTreeMap<usize, u32>,
    panes: PaneManifest,
    modal: Option<Modal>,
    generation: usize,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum LayoutDirection {
    Columns,
    Rows,
}

impl LayoutDirection {
    fn name(self) -> &'static str {
        match self { Self::Columns => "columns", Self::Rows => "rows" }
    }

    fn from_name(name: &str) -> Option<Self> {
        match name {
            "columns" => Some(Self::Columns),
            "rows" => Some(Self::Rows),
            _ => None,
        }
    }
}

fn adaptive_layout_direction(columns: usize, rows: usize) -> LayoutDirection {
    if rows.saturating_mul(2) > columns {
        LayoutDirection::Rows
    } else {
        LayoutDirection::Columns
    }
}

struct Modal {
    tab: usize,
    session: String,
    action: String,
    geometry: Option<(usize, usize, usize, usize)>,
    surface: Option<u32>,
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

fn take_width(text: &str, width: usize) -> String {
    let mut used = 0;
    let mut result = String::new();
    for character in text.chars() {
        let next = used + character.width().unwrap_or(0);
        if next > width { break; }
        used = next;
        result.push(character);
    }
    result
}

fn project_bar_text(path: &str, mode: &str, layout: Option<&str>, cols: usize) -> String {
    let layout_text = layout.map(|label| format!("  {label}")).unwrap_or_default();
    let mut status = format!("  {mode}{layout_text} ");
    if status.width() > cols { status = take_width(&status, cols); }
    let mut label = if cols >= 18 && " Project  ".width() + status.width() <= cols {
        " Project  "
    } else {
        ""
    };
    // Without an active layout mode, preserve the previous path-first
    // behavior when the whole bar cannot fit.
    if layout.is_none() && label.width() + path.width() + status.width() > cols {
        label = if cols >= 18 { " Project  " } else { "" };
        status.clear();
    }
    let path_width = cols.saturating_sub(label.width() + status.width());
    let path = compact_path(path, path_width);
    format!("{label}{path}{status}")
}

fn is_editor(pane: &PaneInfo) -> bool {
    !pane.is_plugin && !pane.exited && pane.terminal_command.as_deref()
        .is_some_and(|command| command.ends_with(" _edit"))
}

fn is_preview(pane: &PaneInfo) -> bool {
    !pane.is_plugin && pane.terminal_command.as_deref()
        .is_some_and(|command| command.contains(" _view "))
        && pane.title.starts_with("Preview · ")
}

fn is_tiled_placement_pane(pane: &PaneInfo) -> bool {
    !pane.is_plugin && !pane.is_floating && !pane.is_suppressed
        && !pane.exited && pane.is_selectable
}

impl Popup {
    fn current_tab_info(&self) -> Option<TabInfo> {
        let cached = self.tab.clone();
        cached.as_ref()
            .and_then(|tab| get_tab_info(tab.tab_id))
            .or(cached)
    }

    fn layout_direction(&self, target: &PaneInfo) -> LayoutDirection {
        if let Some(tab) = self.current_tab_info() {
            if let Some(direction) = tab.active_swap_layout_name.as_deref()
                .and_then(LayoutDirection::from_name)
            {
                return direction;
            }
            if target.pane_columns == 0 || target.pane_rows == 0 {
                return adaptive_layout_direction(tab.viewport_columns, tab.viewport_rows);
            }
        }
        adaptive_layout_direction(target.pane_columns, target.pane_rows)
    }

    fn notify_pane_zoom(&self) {
        prompt(PromptRequest::notify("Pane Zoom is active. Exit with l Z first.")
            .timeout(Duration::from_secs(5)));
    }

    fn restore_editor(&self, editor: &PaneInfo, focus: bool, direction: LayoutDirection) {
        let id = PaneId::Terminal(editor.id);
        let moves = self.panes.panes.values()
            .find(|panes| panes.iter().any(|pane| !pane.is_plugin && pane.id == editor.id))
            .map(|panes| panes.iter().filter(|pane| is_tiled_placement_pane(pane)).count())
            .unwrap_or(0);
        show_pane_with_id(id, false, focus);
        apply_tiled_swap_layout(direction.name());
        let move_direction = match direction {
            LayoutDirection::Columns => Direction::Left,
            LayoutDirection::Rows => Direction::Up,
        };
        for _ in 0..moves {
            move_pane_with_pane_id_in_direction(id, move_direction);
        }
    }

    fn toggle_editor(&mut self, origin: u32) {
        let Some(panes) = self.panes.panes.values().find(|panes| {
            panes.iter().any(|pane| !pane.is_plugin && pane.id == origin)
        }) else { return };
        let Some(editor) = panes.iter().find(|pane| is_editor(pane)) else { return };
        if panes.iter().any(|pane| !pane.is_plugin && pane.is_fullscreen) {
            self.notify_pane_zoom();
            return;
        }
        let direction = self.layout_direction(editor);
        let id = PaneId::Terminal(editor.id);
        if editor.is_suppressed {
            self.restore_editor(editor, true, direction);
        } else if panes.iter().any(|pane| is_preview(pane) && !pane.exited
            && !pane.is_suppressed && pane.is_selectable && !pane.is_floating)
        {
            hide_pane_with_id(id);
            apply_tiled_swap_layout(direction.name());
        }
    }

    fn zoom_pane(&mut self, origin: u32) {
        let focused = match get_focused_pane_info() {
            Ok((_, PaneId::Terminal(id))) => id,
            _ => origin,
        };
        let Some(panes) = self.panes.panes.values().find(|panes| {
            panes.iter().any(|pane| !pane.is_plugin && pane.id == focused)
        }) else { return };
        if panes.iter().any(|pane| !pane.is_plugin && pane.is_fullscreen) {
            toggle_focus_fullscreen();
            return;
        }
        if panes.iter().filter(|pane| is_tiled_placement_pane(pane)).count() <= 1 { return; }
        toggle_focus_fullscreen();
    }

    fn settle_preview_exits(&self) {
        for panes in self.panes.panes.values() {
            let exited = panes.iter().filter(|pane| is_preview(pane) && pane.exited);
            if exited.clone().next().is_none() { continue; }
            if let Some(editor) = panes.iter().find(|pane| is_editor(pane) && pane.is_suppressed) {
                if !panes.iter().any(|pane| is_preview(pane) && !pane.exited && !pane.is_suppressed) {
                    // A held pane keeps the tab alive until the editor is tiled again.
                    let direction = self.layout_direction(editor);
                    self.restore_editor(editor, false, direction);
                    continue;
                }
            }
            for pane in exited {
                close_terminal_pane(pane.id);
            }
        }
    }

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

    fn clear_modal(&mut self) {
        let modal = self.modal.take();
        if let Some(surface) = modal.and_then(|modal| modal.surface) {
            close_plugin_pane(surface);
        }
        self.close_child();
    }

    fn open(&mut self, command: RunCommandAction) {
        let Some(entry) = self.config.get("entry") else { return };
        let Some(tab) = self.tab.as_ref().map(|tab| tab.tab_id) else { return };
        let [marker, action, token, session] = command.args.as_slice() else { return };
        if command.command.as_os_str() != "/bin/true" || marker != "renorm-popup"
            || !matches!(action.as_str(), "folder" | "recent" | "close" | "stop" | "queued")
        {
            return;
        }
        let command = CommandToRun::new_with_args(entry, vec!["_manage", action, token, session]);
        self.clear_modal();
        self.pane = open_command_pane_background(command, BTreeMap::new());
        if self.pane.is_some() {
            self.modal = Some(Modal {
                tab, session: session.clone(), action: action.clone(), geometry: None, surface: None,
            });
            self.present();
        }
    }

    fn present(&mut self) {
        let Some(url) = self.config.get("url") else { return };
        let (Some(tab), Some(modal), Some(PaneId::Terminal(pane))) =
            (&self.tab, &mut self.modal, self.pane) else { return };
        let Some(&bar) = self.project_bars.get(&tab.position) else { return };
        if modal.geometry.is_some() && modal.surface.is_none() {
            return;
        }
        let (preferred_width, preferred_height) = match modal.action.as_str() {
            "folder" => (100, 32),
            "recent" => (90, 16),
            _ => (64, 12),
        };
        let cols = tab.viewport_columns;
        let rows = tab.viewport_rows;
        if rows == 0 || cols == 0 { return; }
        let width = preferred_width.min(if cols >= 20 { cols - 2 } else { cols });
        let height = preferred_height.min(if rows >= 10 { rows - 2 } else { rows });
        let top_bar = tab.display_area_rows.saturating_sub(rows);
        let row = top_bar + (rows - height) / 2;
        let col = (cols - width) / 2;
        let geometry = (row, col, width, height);
        if modal.geometry == Some(geometry) { return; }
        modal.geometry = Some(geometry);
        modal.surface = None;
        self.generation += 1;
        let owner = get_plugin_ids();
        // Zellij adds the requesting pane's content origin to popup positions.
        // Open from the existing project bar, which starts at the screen origin.
        pipe_message_to_plugin(MessageToPlugin {
            destination_plugin_id: Some(bar),
            message_name: "renorm-modal-present".into(),
            message_args: BTreeMap::from([
                ("surface".into(), self.generation.to_string()),
                ("broker".into(), owner.plugin_id.to_string()),
                ("client".into(), owner.client_id.to_string()),
                ("pane".into(), pane.to_string()),
                ("session".into(), modal.session.clone()),
                ("url".into(), url.clone()),
                ("row".into(), row.to_string()),
                ("col".into(), col.to_string()),
                ("width".into(), width.to_string()),
                ("height".into(), height.to_string()),
            ]),
            ..Default::default()
        });
    }

    fn open_from_project_bar(&self, broker: u32, mut config: BTreeMap<String, String>) {
        if config.get("broker") != Some(&broker.to_string()) { return; }
        let Some(url) = config.remove("url") else { return };
        let [Some(row), Some(col), Some(width), Some(height)] =
            ["row", "col", "width", "height"].map(|key| config.remove(key).and_then(|value| value.parse().ok()))
        else { return };
        open_plugin_popup_with_options(
            url, config, row, col, width, height,
            PopupOptions::default().capture_all_keys(true).outside_click(OutsideClick::Block),
        );
    }

    fn report_surface(&self, name: &str) {
        let Some(client) = self.config.get("client") else { return };
        if *client != get_plugin_ids().client_id.to_string() { return; }
        let Some(broker) = self.config.get("broker").and_then(|id| id.parse().ok()) else { return };
        pipe_message_to_plugin(MessageToPlugin {
            destination_plugin_id: Some(broker),
            message_name: name.into(),
            message_payload: self.config.get("surface").cloned(),
            message_args: BTreeMap::from([("client".into(), client.clone())]),
            ..Default::default()
        });
    }
}

fn pane_layout_indicator(cols: usize) -> &'static str {
    if cols >= 56 {
        "Pane Layout · hjkl/HJKL · wasd · c/r · q/Esc"
    } else if cols >= 40 {
        "Pane Layout · hjkl/HJKL · q/Esc"
    } else {
        "Pane Layout · q/Esc"
    }
}

fn hidden_zoom_indicator(cols: usize) -> &'static str {
    if cols >= 48 {
        "Editor Hidden · Pane Zoom · lZ/ln"
    } else if cols >= 40 {
        "Editor Hidden · Pane Zoom"
    } else {
        "Hidden · Zoom"
    }
}

fn layout_indicator(popup: &Popup, cols: usize) -> Option<&'static str> {
    let plugin = get_plugin_ids().plugin_id;
    let tab = popup.project_bars.iter()
        .find_map(|(tab, bar)| (*bar == plugin).then_some(*tab))?;
    let panes = popup.panes.panes.get(&tab)?.iter();
    let hidden = panes.clone().any(|pane| is_editor(pane) && pane.is_suppressed);
    let fullscreen = panes.clone().any(|pane| !pane.is_plugin && pane.is_fullscreen);
    if hidden && fullscreen {
        return Some(hidden_zoom_indicator(cols));
    }
    if hidden {
        return Some("Editor Hidden · ln");
    }
    if fullscreen {
        return Some("Pane Zoom · lZ");
    }
    if popup.hint_mode == "resize" {
        return Some(pane_layout_indicator(cols));
    }
    None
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
            subscribe(&[EventType::ModeUpdate, EventType::TabUpdate, EventType::PaneUpdate]);
        } else if self.config.contains_key("hint_text") {
            subscribe(&[EventType::ModeUpdate]);
        } else if self.config.contains_key("surface") {
            subscribe(&[
                EventType::PermissionRequestResult, EventType::BeforeClose,
                EventType::LiveViewStateChanged, EventType::Key,
            ]);
        } else {
            subscribe(&[EventType::UserAction, EventType::ModeUpdate, EventType::Timer,
                        EventType::TabUpdate, EventType::PaneUpdate,
                        EventType::CommandPaneExited, EventType::BeforeClose]);
        }
        request_permission(&[
            PermissionType::ChangeApplicationState, PermissionType::InterceptInput,
            PermissionType::RunCommands, PermissionType::OpenTerminalsOrPlugins,
            PermissionType::ReadApplicationState, PermissionType::WriteToStdin,
            PermissionType::ReadPaneContents,
            PermissionType::MessageAndLaunchOtherPlugins,
        ]);
    }

    fn pipe(&mut self, message: PipeMessage) -> bool {
        if matches!(&message.source, PipeSource::Cli(_)) && self.config.contains_key("entry")
            && message.args.get("client") == Some(&get_plugin_ids().client_id.to_string())
        {
            if let Some(id) = message.payload.as_deref().and_then(|id| id.parse::<u32>().ok()) {
                match message.name.as_str() {
                    "renorm-toggle-editor" => self.toggle_editor(id),
                    "renorm-close-pane" => close_terminal_pane(id),
                    "renorm-focus-pane" => {
                        let fullscreen = get_focused_pane_info().ok().is_some_and(|(_, focused)| {
                            self.panes.panes.values().flatten().any(|pane|
                                !pane.is_plugin && focused == PaneId::Terminal(pane.id) && pane.is_fullscreen)
                        });
                        let suppressed_editor = self.panes.panes.values().flatten()
                            .find(|pane| is_editor(pane) && pane.id == id && pane.is_suppressed)
                            .cloned();
                        if let Some(editor) = suppressed_editor {
                            let direction = self.layout_direction(&editor);
                            self.restore_editor(&editor, true, direction);
                        } else {
                            focus_terminal_pane(id, false, false);
                        }
                        if fullscreen { toggle_focus_fullscreen(); }
                    },
                    _ => (),
                }
            }
            return false;
        }
        if message.args.get("client") != Some(&get_plugin_ids().client_id.to_string()) {
            return false;
        }
        let PipeSource::Plugin(surface) = message.source else { return false };
        if self.project_path.is_some() && message.name == "renorm-modal-present" {
            self.open_from_project_bar(surface, message.args);
            return false;
        }
        let Some(generation) = message.payload.and_then(|value| value.parse::<usize>().ok()) else {
            return false;
        };
        if generation != self.generation || self.modal.is_none() {
            if message.name == "renorm-modal-ready" { close_plugin_pane(surface); }
            return false;
        }
        if let Some(modal) = &mut self.modal {
            if message.name == "renorm-modal-ready" && modal.surface.is_none() {
                modal.surface = Some(surface);
                self.present();
            } else if message.name == "renorm-modal-closed"
                && modal.surface.map_or(true, |active| active == surface)
            {
                self.clear_modal();
            }
        }
        false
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
            Event::UserAction(Action::RunInBackground { command }, client, origin, None)
                if client == get_plugin_ids().client_id =>
            {
                if command.command.as_os_str() == "/bin/true"
                    && command.args.as_slice() == ["renorm-toggle-editor"]
                {
                    if let Ok((_, PaneId::Terminal(pane))) = get_focused_pane_info() {
                        self.toggle_editor(pane);
                    } else if let Some(pane) = origin {
                        self.toggle_editor(pane);
                    }
                } else if command.command.as_os_str() == "/bin/true"
                    && command.args.as_slice() == ["renorm-zoom-pane"]
                {
                    if let Ok((_, PaneId::Terminal(pane))) = get_focused_pane_info() {
                        self.zoom_pane(pane);
                    } else if let Some(pane) = origin {
                        self.zoom_pane(pane);
                    }
                } else if command.command.as_os_str() == "/bin/true"
                    && command.args.len() == 2 && command.args[0] == "renorm-layout"
                {
                    if let Some(direction) = LayoutDirection::from_name(&command.args[1]) {
                        apply_tiled_swap_layout(direction.name());
                    }
                } else {
                    self.open(command);
                }
            }
            Event::TabUpdate(tabs) => {
                self.tab = tabs.into_iter().find(|tab| tab.active);
                if self.project_path.is_some() { return true; }
                if self.modal.as_ref().is_some_and(|modal| {
                    self.tab.as_ref().map(|tab| tab.tab_id) != Some(modal.tab)
                }) {
                    self.clear_modal();
                } else {
                    self.present();
                }
            }
            Event::PaneUpdate(manifest) => {
                self.project_bars = manifest.panes.iter().filter_map(|(tab, panes)| {
                    panes.iter().find(|pane| pane.is_plugin
                        && pane.plugin_url.as_deref() == Some("renorm-project-bar"))
                        .map(|pane| (*tab, pane.id))
                }).collect();
                self.panes = manifest;
                if self.project_path.is_some() { return true; }
                self.settle_preview_exits();
                self.present();
            }
            Event::PermissionRequestResult(PermissionStatus::Granted)
                if self.config.contains_key("surface") =>
            {
                self.pane = self.config.get("pane").and_then(|pane| pane.parse().ok()).map(PaneId::Terminal);
                self.report_surface("renorm-modal-ready");
                return true;
            }
            Event::PermissionRequestResult(PermissionStatus::Denied)
                if self.config.contains_key("surface") =>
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
                if self.modal.is_some() { self.clear_modal(); }
            }
            Event::BeforeClose if self.config.contains_key("surface") => {
                self.report_surface("renorm-modal-closed");
            }
            Event::BeforeClose => self.clear_modal(),
            _ => {}
        }
        false
    }

    fn render(&mut self, rows: usize, cols: usize) {
        if let Some(path) = &self.project_path {
            if rows == 0 || cols == 0 { return; }
            let upper = self.hint_mode.to_ascii_uppercase();
            let mode = if self.hint_mode == "entersearch" {
                "LAYOUT"
            } else if self.hint_mode == "resize" {
                ""
            } else if upper.is_empty() {
                "NORMAL"
            } else {
                &upper
            };
            print!("{}", project_bar_text(path, mode, layout_indicator(self, cols), cols));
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

#[cfg(test)]
mod tests {
    use super::*;

    fn assert_fits(text: &str, cols: usize) {
        assert!(text.width() <= cols, "{text:?} exceeds {cols}: {}", text.width());
    }

    #[test]
    fn narrow_project_bar_never_underflows_or_overflows() {
        for cols in 1..40 {
            let text = project_bar_text("/a/very/long/project/path", "NORMAL", None, cols);
            assert_fits(&text, cols);
            let text = project_bar_text("/a/very/long/project/path", "NORMAL", Some("Editor Hidden · ln"), cols);
            assert_fits(&text, cols);
            let text = project_bar_text("/a/very/long/project/path", "NORMAL", Some("Pane Zoom · lZ"), cols);
            assert_fits(&text, cols);
            let text = project_bar_text("/a/very/long/project/path", "", Some(pane_layout_indicator(cols)), cols);
            assert_fits(&text, cols);
        }
    }

    #[test]
    fn layout_indicator_has_priority_over_path() {
        let text = project_bar_text("/long/project/path", "NORMAL", Some("Pane Zoom · lZ"), 24);
        assert!(text.contains("Pane Zoom"), "{text:?}");
        assert!(text.width() <= 24);
        let text = project_bar_text("/long/project/path", "NORMAL", Some("Pane Zoom · lZ"), 12);
        assert!(text.contains("NORMAL"), "{text:?}");
        assert!(text.width() <= 12);
        let text = project_bar_text("/long/project/path", "", Some(pane_layout_indicator(56)), 56);
        assert!(text.contains("Pane Layout · hjkl/HJKL · wasd · c/r · q/Esc"), "{text:?}");
        assert!(text.width() <= 56);
        let text = project_bar_text("/long/project/path", "", Some(pane_layout_indicator(30)), 30);
        assert!(text.contains("Pane Layout · q/Esc"), "{text:?}");
        assert!(text.width() <= 30);
    }

    #[test]
    fn adaptive_layout_direction_follows_pane_aspect() {
        assert_eq!(adaptive_layout_direction(120, 30), LayoutDirection::Columns);
        assert_eq!(adaptive_layout_direction(30, 50), LayoutDirection::Rows);
        assert_eq!(adaptive_layout_direction(50, 30), LayoutDirection::Rows);
        assert_eq!(adaptive_layout_direction(60, 30), LayoutDirection::Columns);
        assert_eq!(adaptive_layout_direction(40, 40), LayoutDirection::Rows);
        assert_eq!(LayoutDirection::from_name("columns"), Some(LayoutDirection::Columns));
        assert_eq!(LayoutDirection::from_name("rows"), Some(LayoutDirection::Rows));
        assert_eq!(LayoutDirection::from_name("BASE"), None);
    }

    #[test]
    fn hidden_and_zoom_show_together_when_space_allows() {
        let text = project_bar_text("/long/project/path", "NORMAL", Some(hidden_zoom_indicator(48)), 48);
        assert!(text.contains("Editor Hidden · Pane Zoom"), "{text:?}");
        let text = project_bar_text("/long/project/path", "NORMAL", Some(hidden_zoom_indicator(40)), 40);
        assert!(text.contains("Editor Hidden · Pane Zoom"), "{text:?}");
        assert!(text.width() <= 40);
        let text = project_bar_text("/long/project/path", "NORMAL", Some(hidden_zoom_indicator(24)), 24);
        assert!(text.contains("Hidden · Zoom"), "{text:?}");
        assert!(text.width() <= 24);
    }
}
