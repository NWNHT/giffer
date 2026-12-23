use anyhow::{Context, Result, anyhow};
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Command, Stdio};
use std::sync::mpsc::Sender;
use std::time::Duration;

use crate::media::MediaInfo;
use crate::settings::{OutputFormat, Settings};

#[derive(Debug, Clone)]
pub enum Event {
    Log(String),
    /// fraction is 0.0..=1.0 for the current pass
    Progress { fraction: f64, note: String },
    /// auto-fit retry attempt
    Iteration { n: u32, scale_pct: u32 },
    Finished { size_bytes: u64 },
    Failed(String),
}

pub struct Request {
    pub input: PathBuf,
    pub output: PathBuf,
    pub settings: Settings,
    pub info: MediaInfo,
}

pub fn human_size(b: u64) -> String {
    let b = b as f64;
    if b < 1024.0 {
        format!("{b:.0} B")
    } else if b < 1024.0 * 1024.0 {
        format!("{:.1} KB", b / 1024.0)
    } else if b < 1024.0 * 1024.0 * 1024.0 {
        format!("{:.2} MB", b / (1024.0 * 1024.0))
    } else {
        format!("{:.2} GB", b / (1024.0 * 1024.0 * 1024.0))
    }
}

#[cfg(windows)]
fn no_window(cmd: &mut Command) {
    use std::os::windows::process::CommandExt;
    cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
}
#[cfg(not(windows))]
fn no_window(_cmd: &mut Command) {}

/// Spawn the conversion on a background thread. Returns the join handle.
pub fn convert(req: Request, tx: Sender<Event>) -> std::thread::JoinHandle<()> {
    std::thread::spawn(move || {
        if let Err(e) = run(req, &tx) {
            let _ = tx.send(Event::Failed(format!("{e:#}")));
        }
    })
}

fn run(req: Request, tx: &Sender<Event>) -> Result<()> {
    let s = &req.settings;
    if let Some(parent) = req.output.parent() {
        if !parent.as_os_str().is_empty() {
            fs::create_dir_all(parent)
                .with_context(|| format!("cannot create {}", parent.display()))?;
        }
    }

    match s.format {
        OutputFormat::Gif => convert_gif(&req, tx),
        OutputFormat::Mp4 => convert_mp4(&req, tx),
    }
}

// ---------------------------------------------------------------- GIF

fn gif_colors(q: u32) -> u32 {
    const TABLE: [u32; 10] = [2, 4, 8, 16, 32, 48, 64, 128, 192, 255];
    TABLE[(q as usize).saturating_sub(1).min(9)]
}

fn gif_dither(q: u32) -> String {
    match q {
        1..=2 => "none".into(),
        3..=6 => format!("bayer:bayer_scale={}", q - 2),
        _ => "floyd_steinberg".into(),
    }
}

fn convert_gif(req: &Request, tx: &Sender<Event>) -> Result<()> {
    let s = &req.settings;
    let info = &req.info;
    let target_bytes = (s.target_mb as u64) * 1024 * 1024;

    let mut scale = s.scale_pct;
    let palette = temp_palette_path();
    let mut attempt = 0u32;

    loop {
        attempt += 1;
        if attempt > 1 {
            let _ = tx.send(Event::Iteration {
                n: attempt,
                scale_pct: scale,
            });
        }

        let w = scaled_width(info.width, scale);
        let pre = format!("fps={},scale={}:-2:flags=lanczos", s.fps, w);
        let colors = gif_colors(s.quality);

        // Pass 1: palette
        let _ = tx.send(Event::Progress {
            fraction: 0.0,
            note: format!("palette pass (attempt {attempt}, {scale}%)").into(),
        });
        let pass1 = [
            "-hide_banner".to_string(),
            "-nostdin".into(),
            "-y".into(),
            "-i".into(),
            req.input.display().to_string(),
            "-vf".into(),
            format!("{pre},palettegen=max_colors={colors}:stats_mode=diff"),
            palette.display().to_string(),
        ];
        run_ffmpeg(&pass1, tx, info.duration, 0.0, 0.35, "palette")?;

        // Pass 2: encode
        let _ = tx.send(Event::Progress {
            fraction: 0.35,
            note: format!("encoding GIF (attempt {attempt}, {scale}%)").into(),
        });
        let loop_arg = if s.loop_output { "0" } else { "-1" };
        let lavfi = format!(
            "[0:v]{pre}[x];[x][1:v]paletteuse=dither={}",
            gif_dither(s.quality)
        );
        let pass2 = [
            "-hide_banner".to_string(),
            "-nostdin".into(),
            "-y".into(),
            "-i".into(),
            req.input.display().to_string(),
            "-i".into(),
            palette.display().to_string(),
            "-lavfi".into(),
            lavfi,
            "-loop".into(),
            loop_arg.into(),
            req.output.display().to_string(),
        ];
        run_ffmpeg(&pass2, tx, info.duration, 0.35, 1.0, "encoding")?;

        let _ = fs::remove_file(&palette);

        let size = fs::metadata(&req.output)
            .with_context(|| format!("output missing: {}", req.output.display()))?
            .len();

        let _ = tx.send(Event::Log(format!(
            "attempt {attempt}: {} at {scale}% ({} colors)",
            human_size(size),
            colors
        )));

        if !s.auto_fit || size <= target_bytes || scale <= 5 {
            let _ = tx.send(Event::Finished { size_bytes: size });
            return Ok(());
        }

        // shrink: area scales ~ quadratically with linear scale
        let next = (scale as f64 * (target_bytes as f64 / size as f64).sqrt() * 0.92)
            .round()
            .max(5.0) as u32;
        scale = if next >= scale { scale.saturating_sub(5) } else { next };
        scale = scale.clamp(5, 100);

        let _ = tx.send(Event::Log(format!(
            "still above {} MB target — retrying at {scale}%",
            s.target_mb
        )));
    }
}

// ---------------------------------------------------------------- MP4

fn crf_for_quality(q: u32) -> u32 {
    // q1 -> crf 35 (worst), q10 -> crf 17 (near-lossless)
    (35 - (q.saturating_sub(1)) * 2).clamp(17, 35)
}

/// Public alias used by the UI to display the CRF for a quality value.
pub fn crf_public(q: u32) -> u32 {
    crf_for_quality(q)
}

fn convert_mp4(req: &Request, tx: &Sender<Event>) -> Result<()> {
    let s = &req.settings;
    let info = &req.info;
    let crf = crf_for_quality(s.quality);

    let w = scaled_width(info.width, s.scale_pct);
    let vf = format!("fps={},scale={}:-2:flags=lanczos", s.fps, w);

    let mut args: Vec<String> = vec![
        "-hide_banner".into(),
        "-nostdin".into(),
        "-y".into(),
        "-i".into(),
        req.input.display().to_string(),
        "-vf".into(),
        vf,
        "-c:v".into(),
        "libx264".into(),
        "-preset".into(),
        "medium".into(),
    ];

    if s.auto_fit && info.duration > 0.05 {
        // Tight CBR-ish rate control so the output lands under the target.
        let target_bits = (s.target_mb as f64) * 8.0 * 1024.0 * 1024.0;
        let audio_bps = if info.has_audio { 96_000.0 } else { 0.0 };
        let total_bps = target_bits / info.duration;
        let vbps = ((total_bps - audio_bps) / 1.10).max(64_000.0);
        let k = (vbps / 1000.0) as u32;
        args.extend_from_slice(&[
            "-b:v".into(),
            format!("{k}k"),
            "-maxrate".into(),
            format!("{k}k"),
            "-bufsize".into(),
            format!("{k}k"),
        ]);
        let _ = tx.send(Event::Log(format!(
            "auto-fit: video bitrate set to ~{k} kb/s to stay under {} MB",
            s.target_mb
        )));
    } else {
        args.push("-crf".into());
        args.push(crf.to_string());
        if s.auto_fit {
            let _ = tx.send(Event::Log(
                "warning: unknown duration — cannot compute bitrate cap, using CRF only".into(),
            ));
        }
    }

    if info.has_audio {
        args.extend_from_slice(&[
            "-c:a".into(),
            "aac".into(),
            "-b:a".into(),
            "96k".into(),
        ]);
    } else {
        args.push("-an".into());
    }

    args.push("-movflags".into());
    args.push("+faststart".into());
    args.push(req.output.display().to_string());

    let mode = if s.auto_fit && info.duration > 0.05 {
        "target bitrate".to_string()
    } else {
        format!("CRF {crf}")
    };
    let _ = tx.send(Event::Progress {
        fraction: 0.0,
        note: format!("encoding MP4 ({mode}, {}% scale)", s.scale_pct).into(),
    });
    run_ffmpeg(&args, tx, info.duration, 0.0, 1.0, "encoding")?;

    let size = fs::metadata(&req.output)
        .with_context(|| format!("output missing: {}", req.output.display()))?
        .len();

    if s.auto_fit && size > (s.target_mb as u64) * 1024 * 1024 {
        let _ = tx.send(Event::Log(format!(
            "note: output is {} — slightly over target. Try lowering scale/fps or quality.",
            human_size(size)
        )));
    }
    let _ = tx.send(Event::Finished { size_bytes: size });
    Ok(())
}

// ---------------------------------------------------------------- shared

fn scaled_width(src_w: u32, pct: u32) -> u32 {
    let w = (src_w as u64 * pct as u64 / 100) as u32;
    (w.max(16) / 2) * 2 // even, min 16
}

fn temp_palette_path() -> PathBuf {
    std::env::temp_dir().join(format!("giffer-q4-{}-palette.png", std::process::id()))
}

/// Run ffmpeg with `-progress pipe:1`, streaming progress to the UI.
/// `base`/`span` map ffmpeg progress onto an overall 0..1 range.
fn run_ffmpeg(
    args: &[String],
    tx: &Sender<Event>,
    duration: f64,
    base: f64,
    span: f64,
    note: &str,
) -> Result<()> {
    let mut cmd = Command::new("ffmpeg");
    no_window(&mut cmd);
    let mut child = cmd
        .args(args)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .stdin(Stdio::null())
        .spawn()
        .context("could not run ffmpeg — is it installed and on PATH?")?;

    let stderr_file = std::env::temp_dir().join(format!("giffer-q4-{}-err.log", std::process::id()));

    // drain stderr in background to avoid pipe deadlock
    let stderr_child = child.stderr.take();
    let err_path = stderr_file.clone();
    let err_handle = std::thread::spawn(move || {
        let mut buf = Vec::new();
        if let Some(mut e) = stderr_child {
            use std::io::Read;
            let _ = e.read_to_end(&mut buf);
        }
        let _ = fs::write(&err_path, &buf);
    });

    let stdout = child.stdout.take().context("no stdout from ffmpeg")?;
    let reader = BufReader::new(stdout);
    let mut last_frac = -1.0f64;

    for line in reader.lines() {
        let Ok(line) = line else { break };
        if let Some(rest) = line.strip_prefix("out_time_us=") {
            if let Ok(us) = rest.trim().parse::<f64>() {
                if duration > 0.0 {
                    let frac = (us / 1_000_000.0 / duration).clamp(0.0, 1.0);
                    if (frac - last_frac).abs() > 0.005 || frac >= 1.0 {
                        last_frac = frac;
                        let _ = tx.send(Event::Progress {
                            fraction: base + span * frac,
                            note: note.to_string(),
                        });
                    }
                }
            }
        }
    }

    let status = child.wait()?;
    let _ = err_handle.join();

    if !status.success() {
        let tail = fs::read_to_string(&stderr_file)
            .map(|s| {
                let lines: Vec<&str> = s.lines().collect();
                let start = lines.len().saturating_sub(6);
                lines[start..].join("\n")
            })
            .unwrap_or_else(|_| "no stderr captured".into());
        let _ = fs::remove_file(&stderr_file);
        return Err(anyhow!("ffmpeg failed:\n{tail}"));
    }
    let _ = fs::remove_file(&stderr_file);
    Ok(())
}

/// Small helper so callers can wait briefly for a clean shutdown.
pub fn _sleep(ms: u64) {
    std::thread::sleep(Duration::from_millis(ms));
}
