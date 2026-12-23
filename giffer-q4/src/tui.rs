use anyhow::Result;
use ratatui::{
    Frame, Terminal,
    backend::CrosstermBackend,
    layout::{Constraint, Layout, Rect},
    style::{Color, Modifier, Style, Stylize},
    text::{Line, Span},
    widgets::{Block, Borders, Clear, Gauge, List, ListItem, Paragraph, Wrap},
};
use ratatui::crossterm::event::{self, Event, KeyCode, KeyEvent, KeyModifiers};
use ratatui::crossterm::{execute, terminal};
use std::io::Stdout;
use std::path::{Path, PathBuf};
use std::sync::mpsc::{Receiver, Sender, channel};

use crate::convert::{self, Event as ConvEvent, human_size};
use crate::media::{self, MediaInfo};
use crate::settings::{OutputFormat, ProfileStore, Settings};

// ---------------------------------------------------------------- state

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Focus {
    Input,
    Output,
    Scale,
    Fps,
    Quality,
    Target,
    Loop,
    Format,
    AutoFit,
    Convert,
}

const FOCUS_ORDER: [Focus; 10] = [
    Focus::Input,
    Focus::Output,
    Focus::Scale,
    Focus::Fps,
    Focus::Quality,
    Focus::Target,
    Focus::Loop,
    Focus::Format,
    Focus::AutoFit,
    Focus::Convert,
];

#[derive(Debug)]
struct TextBuf {
    text: String,
    cursor: usize, // char index
}

impl TextBuf {
    fn new() -> Self {
        TextBuf { text: String::new(), cursor: 0 }
    }
    fn chars(&self) -> Vec<char> {
        self.text.chars().collect()
    }
    #[allow(dead_code)]
    fn clamp_cursor(&mut self) {
        self.cursor = self.cursor.min(self.text.chars().count());
    }
    fn insert(&mut self, c: char) {
        let idx = self.char_to_byte(self.cursor);
        self.text.insert(idx, c);
        self.cursor += 1;
    }
    fn backspace(&mut self) {
        if self.cursor > 0 {
            self.cursor -= 1;
            let idx = self.char_to_byte(self.cursor);
            self.text.remove(idx);
        }
    }
    fn delete_fwd(&mut self) {
        let idx = self.char_to_byte(self.cursor);
        if idx < self.text.len() {
            self.text.remove(idx);
        }
    }
    fn left(&mut self) {
        self.cursor = self.cursor.saturating_sub(1);
    }
    fn right(&mut self) {
        self.cursor = (self.cursor + 1).min(self.text.chars().count());
    }
    fn char_to_byte(&self, ci: usize) -> usize {
        self.text
            .char_indices()
            .nth(ci)
            .map(|(b, _)| b)
            .unwrap_or(self.text.len())
    }
}

enum Status {
    Idle,
    Working { fraction: f64, note: String },
    Done { size: u64, path: PathBuf },
    Error(String),
}

enum Modal {
    None,
    Help,
    Profiles,
    NameInput, // saving a profile, waiting for a name
}

struct App {
    input: TextBuf,
    output: TextBuf,
    settings: Settings,
    info: Option<MediaInfo>,
    focus: Focus,
    status: Status,
    logs: Vec<String>,
    modal: Modal,
    profile_sel: usize,
    name_buf: TextBuf,
    stores: ProfileStore,
    rx: Receiver<ConvEvent>,
    tx: Sender<ConvEvent>,
    busy: bool,
    should_quit: bool,
}

impl App {
    fn new(initial_input: Option<String>) -> Self {
        let (tx, rx) = channel();
        let mut app = App {
            input: TextBuf::new(),
            output: TextBuf::new(),
            settings: Settings::default(),
            info: None,
            focus: Focus::Input,
            status: Status::Idle,
            logs: vec!["Welcome to Giffer-Q4. Set an input path below, then press o to convert.".into()],
            modal: Modal::None,
            profile_sel: 0,
            name_buf: TextBuf::new(),
            stores: ProfileStore::load(),
            rx,
            tx,
            busy: false,
            should_quit: false,
        };
        if let Some(p) = initial_input {
            app.input.text = p;
            app.input.cursor = app.input.text.chars().count();
            app.focus = Focus::Scale; // don't leave the cursor in the text field
            app.probe_now();
        }
        app
    }

    fn log(&mut self, msg: impl Into<String>) {
        self.logs.push(msg.into());
        if self.logs.len() > 500 {
            self.logs.drain(0..100);
        }
    }

    fn input_path(&self) -> Option<PathBuf> {
        let t = self.input.text.trim();
        if t.is_empty() {
            None
        } else {
            Some(PathBuf::from(t))
        }
    }

    fn output_path(&self) -> PathBuf {
        let t = self.output.text.trim();
        if !t.is_empty() {
            return PathBuf::from(t);
        }
        // default: <input stem>_giffer.<ext> next to the input
        match self.input_path() {
            Some(p) => {
                let stem = p
                    .file_stem()
                    .map(|s| s.to_string_lossy().to_string())
                    .unwrap_or_else(|| "output".into());
                let parent = p.parent().unwrap_or(Path::new("."));
                parent.join(format!("{stem}_giffer.{}", self.settings.format.ext()))
            }
            None => PathBuf::from(format!("output.{}", self.settings.format.ext())),
        }
    }

    fn probe_now(&mut self) {
        let Some(path) = self.input_path() else { return };
        match media::probe(&path) {
            Ok(info) => {
                self.info = Some(info.clone());
                self.log(format!(
                    "loaded {}: {} — {}, {:.1} fps, {}, {}",
                    path.display(),
                    info.resolution_label(),
                    info.duration_label(),
                    info.fps,
                    human_size(info.size_bytes),
                    if info.has_audio { "audio" } else { "no audio" },
                ));
                self.status = Status::Idle;
            }
            Err(e) => {
                self.info = None;
                self.status = Status::Error(format!("{e:#}"));
                self.log(format!("probe failed: {e:#}"));
            }
        }
    }

    fn start_convert(&mut self) {
        if self.busy {
            return;
        }
        let Some(input) = self.input_path() else {
            self.status = Status::Error("no input file set".into());
            return;
        };
        if !input.exists() {
            self.status = Status::Error(format!("input not found: {}", input.display()));
            return;
        }

        // (re)probe if the path changed
        match &self.info {
            Some(info) if info.path == input => {}
            _ => {
                match media::probe(&input) {
                    Ok(info) => self.info = Some(info),
                    Err(e) => {
                        self.status = Status::Error(format!("{e:#}"));
                        return;
                    }
                }
            }
        }

        let output = self.output_path();
        // reflect the resolved output path in the field
        self.output.text = output.display().to_string();
        self.output.cursor = self.output.text.chars().count();

        let req = convert::Request {
            input,
            output: output.clone(),
            settings: self.settings.clone(),
            info: self.info.clone().unwrap(),
        };

        self.busy = true;
        self.status = Status::Working { fraction: 0.0, note: "starting…".into() };
        self.log(format!(
            "converting → {} ({}{}, {} fps, quality {}/10, target {} MB{})",
            output.display(),
            self.settings.format.label(),
            if self.settings.format == OutputFormat::Gif {
                format!(", loop: {}", if self.settings.loop_output { "on" } else { "off" })
            } else {
                String::new()
            },
            self.settings.fps,
            self.settings.quality,
            self.settings.target_mb,
            if self.settings.auto_fit { ", auto-fit" } else { "" },
        ));

        let tx = self.tx.clone();
        convert::convert(req, tx);
    }

    fn apply_preset(&mut self, s: Settings) {
        self.settings = s.clamp();
        self.log("settings updated");
    }
}

// ---------------------------------------------------------------- key handling

fn handle_key(app: &mut App, key: KeyEvent) {
    if key.modifiers.contains(KeyModifiers::CONTROL) && key.code == KeyCode::Char('c') {
        app.should_quit = true;
        return;
    }

    // modal key routing
    match app.modal {
        Modal::Help => {
            if matches!(key.code, KeyCode::Esc | KeyCode::Char('h') | KeyCode::Char('?') | KeyCode::Char('q')) {
                app.modal = Modal::None;
            }
            return;
        }
        Modal::NameInput => {
            match key.code {
                KeyCode::Esc => app.modal = Modal::Profiles,
                KeyCode::Char(c) => app.name_buf.insert(c),
                KeyCode::Backspace => app.name_buf.backspace(),
                KeyCode::Delete => app.name_buf.delete_fwd(),
                KeyCode::Left => app.name_buf.left(),
                KeyCode::Right => app.name_buf.right(),
                KeyCode::Enter => {
                    let name = app.name_buf.text.trim().to_string();
                    if name.is_empty() {
                        app.log("profile name cannot be empty");
                    } else {
                        let settings = app.settings.clone();
                        app.stores.upsert(&name, settings);
                        match app.stores.save() {
                            Ok(()) => app.log(format!("saved profile '{name}'")),
                            Err(e) => app.log(format!("could not save profiles: {e}")),
                        }
                        app.name_buf = TextBuf::new();
                        app.modal = Modal::Profiles;
                    }
                }
                _ => {}
            }
            return;
        }
        Modal::Profiles => {
            let n = app.stores.profiles.len();
            match key.code {
                KeyCode::Esc => app.modal = Modal::None,
                KeyCode::Up | KeyCode::Char('k') => {
                    if n > 0 {
                        app.profile_sel = app.profile_sel.saturating_sub(1);
                    }
                }
                KeyCode::Down | KeyCode::Char('j') => {
                    if n > 0 {
                        app.profile_sel = (app.profile_sel + 1).min(n - 1);
                    }
                }
                KeyCode::Enter => {
                    if let Some(p) = app.stores.profiles.get(app.profile_sel) {
                        let s = p.settings.clone();
                        let name = p.name.clone();
                        app.apply_preset(s);
                        app.log(format!("loaded profile '{name}'"));
                        app.modal = Modal::None;
                    }
                }
                KeyCode::Char('s') => {
                    app.name_buf = TextBuf::new();
                    app.modal = Modal::NameInput;
                }
                KeyCode::Char('d') | KeyCode::Delete => {
                    if let Some(p) = app.stores.profiles.get(app.profile_sel) {
                        let name = p.name.clone();
                        if app.stores.remove(&name) {
                            let _ = app.stores.save();
                            app.log(format!("deleted profile '{name}'"));
                            app.profile_sel = app.profile_sel.saturating_sub(1).min(app.stores.profiles.len().saturating_sub(1));
                        }
                    }
                }
                _ => {}
            }
            return;
        }
        Modal::None => {}
    }

    if app.should_quit {
        return;
    }

    // quit
    if matches!(key.code, KeyCode::Char('q')) && !is_text_focus(app.focus) && !app.busy {
        app.should_quit = true;
        return;
    }
    if app.busy && !matches!(key.code, KeyCode::Char('q') | KeyCode::Esc) {
        return; // only allow quitting while busy
    }

    match key.code {
        KeyCode::Tab => cycle_focus(app, 1),
        KeyCode::BackTab => cycle_focus(app, -1),
        KeyCode::Char('?') => app.modal = Modal::Help,
        KeyCode::Char('h') if !is_text_focus(app.focus) => app.modal = Modal::Help,
        KeyCode::Char('P') => {
            app.profile_sel = app.profile_sel.min(app.stores.profiles.len().saturating_sub(1));
            app.modal = Modal::Profiles;
        }
        KeyCode::Char('o') if !is_text_focus(app.focus) => app.start_convert(),
        KeyCode::Char('r') if !is_text_focus(app.focus) => reveal_output(app),
        KeyCode::Char('f') if !is_text_focus(app.focus) => {
            app.settings.format = app.settings.format.cycle();
            // keep the output extension in sync
            sync_output_ext(app);
            app.log(format!("output format: {}", app.settings.format.label()));
        }
        KeyCode::Char('a') if !is_text_focus(app.focus) => {
            app.settings.auto_fit = !app.settings.auto_fit;
            app.log(format!("auto-fit: {}", on_off(app.settings.auto_fit)));
        }
        KeyCode::Char('l') if !is_text_focus(app.focus) && app.settings.format == OutputFormat::Gif => {
            app.settings.loop_output = !app.settings.loop_output;
            app.log(format!("loop: {}", on_off(app.settings.loop_output)));
        }
        _ => {
            if is_text_focus(app.focus) {
                handle_text_key(app, &key);
            } else {
                match key.code {
                    KeyCode::Left | KeyCode::Down => adjust(app, -1),
                    KeyCode::Right | KeyCode::Up => adjust(app, 1),
                    KeyCode::PageDown => adjust(app, -5),
                    KeyCode::PageUp => adjust(app, 5),
                    KeyCode::Char(' ') | KeyCode::Enter => activate(app),
                    _ => {}
                }
            }
        }
    }
}

fn is_text_focus(f: Focus) -> bool {
    matches!(f, Focus::Input | Focus::Output)
}

fn on_off(b: bool) -> &'static str {
    if b { "on" } else { "off" }
}

fn cycle_focus(app: &mut App, dir: i32) {
    let n = FOCUS_ORDER.len();
    let cur = FOCUS_ORDER.iter().position(|f| *f == app.focus).unwrap_or(0);
    let next = (cur as i32 + dir).rem_euclid(n as i32) as usize;
    app.focus = FOCUS_ORDER[next];
}

fn activate(app: &mut App) {
    match app.focus {
        Focus::Loop => {
            app.settings.loop_output = !app.settings.loop_output;
            app.log(format!("loop: {}", on_off(app.settings.loop_output)));
        }
        Focus::Format => {
            app.settings.format = app.settings.format.cycle();
            sync_output_ext(app);
            app.log(format!("output format: {}", app.settings.format.label()));
        }
        Focus::AutoFit => {
            app.settings.auto_fit = !app.settings.auto_fit;
            app.log(format!("auto-fit: {}", on_off(app.settings.auto_fit)));
        }
        Focus::Convert => app.start_convert(),
        Focus::Input => app.probe_now(),
        Focus::Output => {}
        _ => {}
    }
}

fn adjust(app: &mut App, dir: i32) {
    let s = &mut app.settings;
    match app.focus {
        Focus::Scale => {
            s.scale_pct = ((s.scale_pct as i64 + dir as i64 * 5).clamp(5, 100)) as u32;
        }
        Focus::Fps => {
            s.fps = ((s.fps as i64 + dir as i64).clamp(1, 60)) as u32;
        }
        Focus::Quality => {
            s.quality = ((s.quality as i64 + dir as i64).clamp(1, 10)) as u32;
        }
        Focus::Target => {
            s.target_mb = ((s.target_mb as i64 + dir as i64).clamp(1, 128)) as u32;
        }
        _ => {}
    }
}

fn sync_output_ext(app: &mut App) {
    let t = app.output.text.trim().to_string();
    if !t.is_empty() {
        let p = PathBuf::from(&t);
        if let (Some(_stem), Some(_old)) = (p.file_stem(), p.extension()) {
            let new = p.with_extension(app.settings.format.ext());
            app.output.text = new.display().to_string();
            app.output.cursor = app.output.text.chars().count();
        }
    }
}

fn handle_text_key(app: &mut App, key: &KeyEvent) {
    let buf = match app.focus {
        Focus::Input => &mut app.input,
        Focus::Output => &mut app.output,
        _ => return,
    };
    match key.code {
        KeyCode::Char(c) => {
            buf.insert(c);
            // live-probe when typing an input path
            if app.focus == Focus::Input {
                // debounce-ish: probe on every change is fine for ffprobe
                // but only when the path exists
                let p = buf.text.trim().to_string();
                if Path::new(&p).exists() {
                    app.probe_now();
                } else {
                    app.info = None;
                }
            }
        }
        KeyCode::Backspace => buf.backspace(),
        KeyCode::Delete => buf.delete_fwd(),
        KeyCode::Left => buf.left(),
        KeyCode::Right => buf.right(),
        KeyCode::Home => buf.cursor = 0,
        KeyCode::End => buf.cursor = buf.text.chars().count(),
        KeyCode::Enter => {
            if app.focus == Focus::Input {
                app.probe_now();
            }
        }
        _ => {}
    }
}

fn reveal_output(app: &mut App) {
    let path = match &app.status {
        Status::Done { path, .. } => path.clone(),
        _ => app.output_path(),
    };
    let target = path.parent().unwrap_or(Path::new("."));
    let res = if cfg!(target_os = "macos") {
        std::process::Command::new("open").arg("-R").arg(&path).status()
    } else if cfg!(target_os = "windows") {
        std::process::Command::new("explorer")
            .arg(format!("/select,{}", path.display()))
            .status()
    } else {
        std::process::Command::new("xdg-open").arg(target).status()
    };
    match res {
        Ok(_) => app.log("opened output location in file manager"),
        Err(e) => app.log(format!("could not open file manager: {e}")),
    }
}

// ---------------------------------------------------------------- conversion events

fn drain_events(app: &mut App) {
    while let Ok(ev) = app.rx.try_recv() {
        match ev {
            ConvEvent::Log(msg) => app.log(msg),
            ConvEvent::Progress { fraction, note } => {
                if app.busy {
                    app.status = Status::Working { fraction, note };
                }
            }
            ConvEvent::Iteration { n, scale_pct } => {
                app.log(format!("auto-fit retry #{n} at {scale_pct}% scale"));
            }
            ConvEvent::Finished { size_bytes } => {
                app.busy = false;
                let path = app.output_path();
                app.log(format!("done: {} → {}", human_size(size_bytes), path.display()));
                if size_bytes > (app.settings.target_mb as u64) * 1024 * 1024 && app.settings.auto_fit {
                    app.status = Status::Error(format!(
                        "output is {} — above the {} MB target (see log)",
                        human_size(size_bytes),
                        app.settings.target_mb
                    ));
                } else {
                    app.status = Status::Done { size: size_bytes, path };
                }
            }
            ConvEvent::Failed(msg) => {
                app.busy = false;
                app.log(format!("FAILED: {msg}"));
                app.status = Status::Error(msg);
            }
        }
    }
}

// ---------------------------------------------------------------- rendering

pub fn run(initial_input: Option<String>) -> Result<()> {
    let mut stdout = std::io::stdout();
    terminal::enable_raw_mode()?;
    execute!(stdout, terminal::EnterAlternateScreen)?;

    // restore terminal on panic
    let hook = std::panic::take_hook();
    std::panic::set_hook(Box::new(move |info| {
        let _ = terminal::disable_raw_mode();
        let _ = execute!(std::io::stdout(), terminal::LeaveAlternateScreen);
        hook(info);
    }));

    let backend = CrosstermBackend::new(stdout);
    let mut terminal = Terminal::new(backend)?;
    let mut app = App::new(initial_input);

    let result = event_loop(&mut terminal, &mut app);

    terminal::disable_raw_mode()?;
    execute!(terminal.backend_mut(), terminal::LeaveAlternateScreen)?;
    terminal.show_cursor()?;
    result
}

fn event_loop(
    terminal: &mut Terminal<CrosstermBackend<Stdout>>,
    app: &mut App,
) -> Result<()> {
    loop {
        terminal.draw(|f| draw(f, app))?;
        drain_events(app);

        if app.should_quit {
            return Ok(());
        }

        if event::poll(std::time::Duration::from_millis(60))? {
            if let Event::Key(key) = event::read()? {
                handle_key(app, key);
            }
        }
    }
}

fn draw(f: &mut Frame, app: &mut App) {
    let size = f.area();
    let outer = Layout::vertical([
        Constraint::Length(3),
        Constraint::Min(6),
        Constraint::Length(1),
    ])
    .split(size);

    draw_header(f, app, outer[0]);

    let cols = Layout::horizontal([Constraint::Percentage(46), Constraint::Percentage(54)])
        .split(outer[1]);
    draw_settings(f, app, cols[0]);
    draw_log(f, app, cols[1]);

    draw_footer(f, app, outer[2]);

    match app.modal {
        Modal::Help => draw_help(f),
        Modal::Profiles => draw_profiles(f, app),
        Modal::NameInput => draw_name_input(f, app),
        Modal::None => {}
    }
}

fn draw_header(f: &mut Frame, app: &App, area: Rect) {
    let mut spans = vec![Span::styled(" GIFTER-Q4 ", Style::default().fg(Color::Cyan).add_modifier(Modifier::BOLD))];

    match &app.info {
        Some(info) => {
            spans.push(Span::raw(format!(
                "{}  ·  {}  ·  {}  ·  {:.1} fps  ·  {}  ·  {}",
                app.input.text.trim(),
                info.resolution_label(),
                info.duration_label(),
                info.fps,
                human_size(info.size_bytes),
                if info.has_audio { "has audio" } else { "no audio" },
            )));
        }
        None => spans.push(Span::styled(
            "no file loaded — set an input path below",
            Style::default().fg(Color::DarkGray),
        )),
    }

    let status = match &app.status {
        Status::Idle => Span::styled("ready", Style::default().fg(Color::Green)),
        Status::Working { .. } => Span::styled("working…", Style::default().fg(Color::Yellow)),
        Status::Done { size, .. } => Span::styled(
            format!("saved · {}", human_size(*size)),
            Style::default().fg(Color::Green).add_modifier(Modifier::BOLD),
        ),
        Status::Error(e) => Span::styled(
            format!("error: {}", e.chars().take(60).collect::<String>()),
            Style::default().fg(Color::Red),
        ),
    };
    spans.push(Span::raw("  "));
    spans.push(status);

    let p = Paragraph::new(Line::from(spans))
        .block(
            Block::default()
                .borders(Borders::ALL)
                .title(" input ")
                .border_style(Style::default().fg(Color::DarkGray)),
        )
        .wrap(Wrap { trim: true });
    f.render_widget(p, area);
}

fn bar(ratio: f64, width: usize) -> String {
    let filled = ((ratio * width as f64).round() as usize).min(width);
    format!("{}{}", "█".repeat(filled), "░".repeat(width - filled))
}

fn draw_settings(f: &mut Frame, app: &mut App, area: Rect) {
    let s = &app.settings;
    let focus = app.focus;
    let dim = Style::default().fg(Color::DarkGray);
    let hot = Style::default().fg(Color::Yellow).add_modifier(Modifier::BOLD);

    let mut lines: Vec<Line> = Vec::new();

    // --- text fields
    lines.push(text_field_line("Input ", &app.input, focus == Focus::Input));
    lines.push(text_field_line("Output", &app.output, focus == Focus::Output));
    lines.push(Line::from(""));

    // --- sliders
    lines.push(slider_line(
        "Resolution",
        format!("{:>3}%", s.scale_pct),
        s.scale_pct as f64 / 100.0,
        focus == Focus::Scale,
        "←/→ ±5%",
    ));
    lines.push(slider_line(
        "Frame rate",
        format!("{:>3} fps", s.fps),
        s.fps as f64 / 60.0,
        focus == Focus::Fps,
        "←/→ ±1 fps",
    ));
    lines.push(slider_line(
        "Quality",
        format!("{:>2}/10", s.quality),
        s.quality as f64 / 10.0,
        focus == Focus::Quality,
        &quality_hint(s),
    ));
    lines.push(slider_line(
        "Max size",
        format!("{:>3} MB", s.target_mb),
        s.target_mb as f64 / 128.0,
        focus == Focus::Target,
        "←/→ ±1 MB",
    ));
    lines.push(Line::from(""));

    // --- toggles
    lines.push(toggle_line(
        "Loop output",
        s.loop_output,
        focus == Focus::Loop,
        if s.format == OutputFormat::Gif {
            " (GIF only)"
        } else {
            ""
        },
    ));
    lines.push(toggle_line(
        "Auto-fit to max size",
        s.auto_fit,
        focus == Focus::AutoFit,
        "",
    ));

    // --- format + convert
    let fmt_style = if focus == Focus::Format { hot } else { Style::default() };
    lines.push(Line::from(vec![
        Span::styled(" Format   ", dim),
        Span::styled(
            format!("[ {} ]", s.format.label()),
            fmt_style,
        ),
        Span::styled("   (f to cycle)", dim),
    ]));
    lines.push(Line::from(""));

    let conv_style = if focus == Focus::Convert {
        hot
    } else if app.busy {
        dim
    } else {
        Style::default().fg(Color::Green).add_modifier(Modifier::BOLD)
    };
    let conv_label = if app.busy { " … working … " } else { " ▶ CONVERT (o) " };
    lines.push(Line::from(vec![
        Span::styled("             ", dim),
        Span::styled(conv_label, conv_style),
    ]));

    let p = Paragraph::new(lines)
        .block(
            Block::default()
                .borders(Borders::ALL)
                .title(" settings ")
                .border_style(Style::default().fg(Color::DarkGray)),
        )
        .wrap(Wrap { trim: false });
    f.render_widget(p, area);
}

fn text_field_line(label: &str, buf: &TextBuf, focused: bool) -> Line<'static> {
    let mut spans = vec![Span::styled(
        format!("{label}: "),
        Style::default().fg(Color::DarkGray),
    )];
    let chars = buf.chars();
    if chars.is_empty() {
        spans.push(Span::styled(
            "(type a file path)",
            Style::default().fg(Color::DarkGray).italic(),
        ));
        if focused {
            spans.push(Span::styled(" ", Style::default().bg(Color::Yellow)));
        }
        return Line::from(spans);
    }
    let cursor = buf.cursor.min(chars.len());
    let before: String = chars[..cursor].iter().collect();
    let at_cursor: String = chars.get(cursor).copied().map(|c| c.to_string()).unwrap_or_default();
    let after: String = chars[cursor.saturating_add(1).min(chars.len())..].iter().collect();
    spans.push(Span::raw(before));
    if focused {
        spans.push(Span::styled(
            at_cursor,
            Style::default().bg(Color::Yellow).fg(Color::Black),
        ));
    } else {
        spans.push(Span::raw(at_cursor));
    }
    spans.push(Span::raw(after));
    if focused {
        // cursor at end marker
        if buf.cursor >= buf.text.chars().count() {
            spans.push(Span::styled(" ", Style::default().bg(Color::Yellow)));
        }
    }
    Line::from(spans)
}

fn slider_line(
    label: &str,
    value: String,
    ratio: f64,
    focused: bool,
    hint: &str,
) -> Line<'static> {
    let label_style = if focused {
        Style::default().fg(Color::Yellow).add_modifier(Modifier::BOLD)
    } else {
        Style::default().fg(Color::DarkGray)
    };
    let bar_style = if focused {
        Style::default().fg(Color::Yellow)
    } else {
        Style::default().fg(Color::Cyan)
    };
    Line::from(vec![
        Span::styled(format!("{label:<12}"), label_style),
        Span::styled(bar(ratio, 18), bar_style),
        Span::styled(format!(" {value}"), Style::default().add_modifier(Modifier::BOLD)),
        Span::styled(format!("  {hint}"), Style::default().fg(Color::DarkGray)),
    ])
}

fn toggle_line(label: &str, on: bool, focused: bool, suffix: &str) -> Line<'static> {
    let box_style = if focused {
        Style::default().fg(Color::Yellow).add_modifier(Modifier::BOLD)
    } else {
        Style::default().fg(Color::Green)
    };
    let check = if on { "[✓]" } else { "[ ]" };
    Line::from(vec![
        Span::styled(" ", Style::default()),
        Span::styled(check, box_style),
        Span::styled(format!(" {label}{suffix}"), Style::default()),
        Span::styled(
            if focused { "  ← space/enter" } else { "" },
            Style::default().fg(Color::DarkGray),
        ),
    ])
}

fn quality_hint(s: &Settings) -> String {
    match s.format {
        OutputFormat::Gif => {
            if s.quality <= 2 {
                "no dither, few colors".into()
            } else if s.quality <= 6 {
                "bayer dither".into()
            } else {
                "floyd–steinberg dither".into()
            }
        }
        OutputFormat::Mp4 => {
            if s.auto_fit {
                "bitrate capped to fit".into()
            } else {
                format!("CRF {}", crate::convert::crf_public(s.quality))
            }
        }
    }
}

fn draw_log(f: &mut Frame, app: &mut App, area: Rect) {
    let block = Block::default()
        .borders(Borders::ALL)
        .title(" progress & log ")
        .border_style(Style::default().fg(Color::DarkGray));
    let inner = block.inner(area);
    f.render_widget(block, area);

    let mut y = inner.y;
    // status / gauge row
    match &app.status {
        Status::Working { fraction, note } => {
            let gauge = Gauge::default()
                .block(Block::default().borders(Borders::BOTTOM))
                .gauge_style(Style::default().fg(Color::Yellow))
                .ratio(*fraction)
                .label(format!("{note}  {:.0}%", fraction * 100.0));
            let gauge_area = Rect { height: 3, ..inner };
            f.render_widget(gauge, gauge_area);
            y += 3;
        }
        Status::Done { size, path } => {
            let msg = format!("✓ saved {} → {}", human_size(*size), path.display());
            let p = Paragraph::new(Line::from(Span::styled(
                msg,
                Style::default().fg(Color::Green).add_modifier(Modifier::BOLD),
            )));
            let a = Rect { height: 1, ..inner };
            f.render_widget(p, a);
            y += 1;
        }
        Status::Error(msg) => {
            let p = Paragraph::new(Line::from(Span::styled(
                format!("✗ {msg}"),
                Style::default().fg(Color::Red),
            )));
            let a = Rect { height: 1, ..inner };
            f.render_widget(p, a);
            y += 1;
        }
        Status::Idle => {
            let p = Paragraph::new(Line::from(Span::styled(
                "idle — press o to convert",
                Style::default().fg(Color::DarkGray),
            )));
            let a = Rect { height: 1, ..inner };
            f.render_widget(p, a);
            y += 1;
        }
    }

    let log_area = Rect {
        y,
        height: inner.height.saturating_sub(y - inner.y),
        ..inner
    };
    let max_lines = log_area.height as usize;
    let start = app.logs.len().saturating_sub(max_lines);
    let items: Vec<Line> = app.logs[start..]
        .iter()
        .map(|l| Line::from(Span::raw(l.clone())))
        .collect();
    let p = Paragraph::new(items).wrap(Wrap { trim: false });
    f.render_widget(p, log_area);
}

fn draw_footer(f: &mut Frame, app: &App, area: Rect) {
    let hints = if app.busy {
        "working… (Ctrl+C to force quit)".to_string()
    } else {
        "tab focus · ←→ adjust · space toggle · f format · a auto-fit · l loop · o convert · P profiles · r reveal · ? help · q quit".to_string()
    };
    f.render_widget(
        Paragraph::new(Line::from(Span::styled(
            format!(" {hints} "),
            Style::default().fg(Color::DarkGray),
        ))),
        area,
    );
}

fn centered_rect(width_pct: u16, height: u16, r: Rect) -> Rect {
    let vert = Layout::vertical([
        Constraint::Fill(1),
        Constraint::Length(height),
        Constraint::Fill(1),
    ])
    .split(r);
    let horiz = Layout::horizontal([
        Constraint::Fill(1),
        Constraint::Percentage(width_pct),
        Constraint::Fill(1),
    ])
    .split(vert[1]);
    horiz[1]
}

fn draw_help(f: &mut Frame) {
    let area = centered_rect(70, 24, f.area());
    f.render_widget(Clear, area);
    let text = vec![
        Line::from(Span::styled(
            "Giffer-Q4 help",
            Style::default().fg(Color::Cyan).add_modifier(Modifier::BOLD),
        )),
        Line::from(""),
        Line::from("Navigation"),
        Line::from("  Tab / Shift+Tab   move between controls"),
        Line::from("  ← → ↑ ↓           adjust sliders, move in text fields"),
        Line::from("  Space / Enter     toggle checkbox, run CONVERT"),
        Line::from(""),
        Line::from("Shortcuts"),
        Line::from("  o                 convert with current settings"),
        Line::from("  f                 cycle output format (GIF / MP4)"),
        Line::from("  a                 toggle auto-fit (shrink until under target)"),
        Line::from("  l                 toggle GIF looping (GIF only)"),
        Line::from("  P                 profiles menu (save/load presets)"),
        Line::from("  r                 reveal output in file manager"),
        Line::from("  ? or h            this help"),
        Line::from("  q / Ctrl+C        quit"),
        Line::from(""),
        Line::from("How quality works"),
        Line::from("  GIF:     quality sets palette colors (2–255) and dithering."),
        Line::from("           Auto-fit retries at lower resolution until under target."),
        Line::from("  MP4:     quality maps to H.264 CRF (17 best … 35 worst)."),
        Line::from("           Auto-fit caps the bitrate to hit the target size."),
        Line::from(""),
        Line::from("Requires ffmpeg + ffprobe on your PATH."),
        Line::from(Span::styled(
            "press any of h / ? / esc / q to close",
            Style::default().fg(Color::DarkGray),
        )),
    ];
    f.render_widget(
        Paragraph::new(text)
            .block(
                Block::default()
                    .borders(Borders::ALL)
                    .title(" help ")
                    .border_style(Style::default().fg(Color::Cyan)),
            )
            .wrap(Wrap { trim: false }),
        area,
    );
}

fn draw_profiles(f: &mut Frame, app: &App) {
    let area = centered_rect(60, 14, f.area());
    f.render_widget(Clear, area);
    let items: Vec<ListItem> = if app.stores.profiles.is_empty() {
        vec![ListItem::new(Line::from(Span::styled(
            "  no profiles yet — press s to save the current settings",
            Style::default().fg(Color::DarkGray),
        )))]
    } else {
        app.stores
            .profiles
            .iter()
            .enumerate()
            .map(|(i, p)| {
                let s = &p.settings;
                let mut line = Line::from(format!(
                    "  {} — {}% · {}fps · q{}/10 · {} MB · {}",
                    p.name,
                    s.scale_pct,
                    s.fps,
                    s.quality,
                    s.target_mb,
                    s.format.label(),
                ));
                if i == app.profile_sel {
                    line = Line::from(format!("▸ {}", line))
                        .style(Style::default().fg(Color::Yellow).add_modifier(Modifier::BOLD));
                }
                ListItem::new(line)
            })
            .collect()
    };
    f.render_widget(
        List::new(items).block(
            Block::default()
                .borders(Borders::ALL)
                .title(" profiles ")
                .border_style(Style::default().fg(Color::Cyan)),
        ),
        area,
    );
}

fn draw_name_input(f: &mut Frame, app: &App) {
    let area = centered_rect(50, 5, f.area());
    f.render_widget(Clear, area);
    let mut spans = vec![Span::styled(
        "name: ",
        Style::default().fg(Color::DarkGray),
    )];
    spans.push(Span::raw(app.name_buf.text.clone()));
    spans.push(Span::styled("█", Style::default().fg(Color::Yellow)));
    f.render_widget(
        Paragraph::new(Line::from(spans)).block(
            Block::default()
                .borders(Borders::ALL)
                .title(" save profile — enter to confirm, esc to cancel ")
                .border_style(Style::default().fg(Color::Cyan)),
        ),
        area,
    );
}
