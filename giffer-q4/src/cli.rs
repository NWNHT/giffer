use anyhow::{Result, anyhow};
use std::path::PathBuf;
use std::sync::mpsc::channel;

use crate::convert::{self, Event as ConvEvent, human_size};
use crate::media;
use crate::settings::{OutputFormat, Settings};

/// giffer-q4 convert <input> [--out PATH] [--format gif|mp4] [--scale N]
///                        [--fps N] [--quality N] [--target-mb N]
///                        [--no-auto-fit] [--no-loop]
pub fn run_convert(args: &[String]) -> Result<()> {
    let mut input: Option<PathBuf> = None;
    let mut out: Option<PathBuf> = None;
    let mut settings = Settings::default();

    let mut i = 0;
    while i < args.len() {
        let a = &args[i];
        let next = |i: &mut usize| -> Result<String> {
            *i += 1;
            args.get(*i)
                .cloned()
                .ok_or_else(|| anyhow!("missing value for {a}"))
        };
        match a.as_str() {
            "--out" | "-o" => out = Some(PathBuf::from(next(&mut i)?)),
            "--format" => {
                let v = next(&mut i)?;
                settings.format = match v.to_lowercase().as_str() {
                    "gif" => OutputFormat::Gif,
                    "mp4" | "mov" | "video" => OutputFormat::Mp4,
                    other => return Err(anyhow!("unknown format: {other}")),
                };
            }
            "--scale" => settings.scale_pct = next(&mut i)?.parse()?,
            "--fps" => settings.fps = next(&mut i)?.parse()?,
            "--quality" => settings.quality = next(&mut i)?.parse()?,
            "--target-mb" => settings.target_mb = next(&mut i)?.parse()?,
            "--no-auto-fit" => settings.auto_fit = false,
            "--no-loop" => settings.loop_output = false,
            "-h" | "--help" => {
                println!("usage: giffer-q4 convert <input> [options]");
                println!("  --out PATH        output file (default: <input>_giffer.<ext>)");
                println!("  --format gif|mp4  output format (default gif)");
                println!("  --scale N         resolution percent 5-100 (default 100)");
                println!("  --fps N           framerate 1-60 (default 15)");
                println!("  --quality N       quality 1-10 (default 8)");
                println!("  --target-mb N     max size in MB (default 5)");
                println!("  --no-auto-fit     do not shrink to hit target");
                println!("  --no-loop         GIF plays once instead of looping");
                return Ok(());
            }
            other => {
                if input.is_none() && !other.starts_with('-') {
                    input = Some(PathBuf::from(other));
                } else {
                    return Err(anyhow!("unexpected argument: {other}"));
                }
            }
        }
        i += 1;
    }

    let input = input.ok_or_else(|| anyhow!("no input file given"))?;
    if !input.exists() {
        return Err(anyhow!("input not found: {}", input.display()));
    }
    let settings = settings.clamp();

    let output = out.unwrap_or_else(|| {
        let stem = input
            .file_stem()
            .map(|s| s.to_string_lossy().to_string())
            .unwrap_or_else(|| "output".into());
        let parent = input.parent().unwrap_or(std::path::Path::new("."));
        parent.join(format!("{stem}_giffer.{}", settings.format.ext()))
    });

    eprintln!("probing {} …", input.display());
    let info = media::probe(&input)?;
    eprintln!(
        "input: {} — {}, {:.1} fps, {}, {}",
        info.resolution_label(),
        info.duration_label(),
        info.fps,
        human_size(info.size_bytes),
        if info.has_audio { "audio" } else { "no audio" },
    );

    let (tx, rx) = channel();
    let handle = convert::convert(
        convert::Request {
            input: input.clone(),
            output: output.clone(),
            settings: settings.clone(),
            info: info.clone(),
        },
        tx,
    );

    let mut last_pct = -1.0f64;
    let mut result: Option<u64> = None;
    let mut failure: Option<String> = None;
    loop {
        match rx.recv() {
            Ok(ConvEvent::Log(msg)) => eprintln!("[log] {msg}"),
            Ok(ConvEvent::Progress { fraction, note }) => {
                let pct = (fraction * 100.0) as i64;
                if pct / 5 != last_pct as i64 / 5 {
                    last_pct = fraction;
                    eprint!("\r{note}: {:>3.0}%", fraction * 100.0);
                    let _ = std::io::Write::flush(&mut std::io::stderr());
                }
            }
            Ok(ConvEvent::Iteration { n, scale_pct }) => {
                eprintln!("\nauto-fit retry #{n} at {scale_pct}% scale");
            }
            Ok(ConvEvent::Finished { size_bytes }) => {
                result = Some(size_bytes);
                break;
            }
            Ok(ConvEvent::Failed(msg)) => {
                failure = Some(msg);
                break;
            }
            Err(_) => break,
        }
    }
    eprintln!();
    let _ = handle.join();

    match (result, failure) {
        (Some(size), None) => {
            println!("saved {} → {}", human_size(size), output.display());
            let target = settings.target_mb as u64 * 1024 * 1024;
            if settings.auto_fit && size > target {
                eprintln!("warning: output exceeds {} MB target", settings.target_mb);
                std::process::exit(2);
            }
            Ok(())
        }
        (_, Some(msg)) => Err(anyhow!("{msg}")),
        _ => Err(anyhow!("conversion ended unexpectedly")),
    }
}
