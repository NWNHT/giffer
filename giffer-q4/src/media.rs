use anyhow::{Context, Result, anyhow};
use serde_json::Value;
use std::path::Path;
use std::process::{Command, Stdio};

#[derive(Debug, Clone)]
pub struct MediaInfo {
    pub path: std::path::PathBuf,
    pub width: u32,
    pub height: u32,
    pub fps: f64,
    pub duration: f64,
    pub size_bytes: u64,
    pub has_audio: bool,
}

impl MediaInfo {
    pub fn resolution_label(&self) -> String {
        format!("{}x{}", self.width, self.height)
    }
    pub fn duration_label(&self) -> String {
        if self.duration > 0.0 {
            format!("{:.1}s", self.duration)
        } else {
            "?".into()
        }
    }
}

#[cfg(windows)]
fn no_window(cmd: &mut Command) {
    use std::os::windows::process::CommandExt;
    cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
}
#[cfg(not(windows))]
fn no_window(_cmd: &mut Command) {}

pub fn probe(path: &Path) -> Result<MediaInfo> {
    let mut cmd = Command::new("ffprobe");
    no_window(&mut cmd);
    let out = cmd
        .arg("-v")
        .arg("error")
        .arg("-print_format")
        .arg("json")
        .arg("-show_format")
        .arg("-show_streams")
        .arg(path)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .output()
        .context("could not run ffprobe — is ffmpeg installed and on PATH?")?;

    if !out.status.success() {
        let err = String::from_utf8_lossy(&out.stderr);
        return Err(anyhow!("ffprobe failed: {}", err.trim()));
    }

    let v: Value = serde_json::from_slice(&out.stdout)?;

    let mut width = 0;
    let mut height = 0;
    let mut fps = 0.0;
    let mut duration = 0.0;
    let mut has_audio = false;

    if let Some(streams) = v.get("streams").and_then(|s| s.as_array()) {
        for s in streams {
            let ctype = s.get("codec_type").and_then(|t| t.as_str()).unwrap_or("");
            if ctype == "video" && width == 0 {
                width = s.get("width").and_then(|w| w.as_u64()).unwrap_or(0) as u32;
                height = s.get("height").and_then(|h| h.as_u64()).unwrap_or(0) as u32;
                if let Some(rr) = s.get("r_frame_rate").and_then(|r| r.as_str()) {
                    fps = parse_rate(rr);
                }
                if duration == 0.0 {
                    duration = s
                        .get("duration")
                        .and_then(|d| d.as_str())
                        .and_then(|d| d.parse::<f64>().ok())
                        .unwrap_or(0.0);
                }
            } else if ctype == "audio" {
                has_audio = true;
            }
        }
    }

    if duration == 0.0 {
        duration = v
            .get("format")
            .and_then(|f| f.get("duration"))
            .and_then(|d| d.as_str())
            .and_then(|d| d.parse::<f64>().ok())
            .unwrap_or(0.0);
    }

    let size_bytes = v
        .get("format")
        .and_then(|f| f.get("size"))
        .and_then(|s| s.as_str())
        .and_then(|s| s.parse::<u64>().ok())
        .unwrap_or(0);

    if width == 0 || height == 0 {
        return Err(anyhow!("no video stream found in {}", path.display()));
    }
    if fps <= 0.0 || fps.is_nan() {
        fps = 25.0; // sane fallback for display / bitrate math
    }

    Ok(MediaInfo {
        path: path.to_path_buf(),
        width,
        height,
        fps,
        duration,
        size_bytes,
        has_audio,
    })
}

fn parse_rate(rr: &str) -> f64 {
    let mut parts = rr.split('/');
    let num: f64 = parts.next().and_then(|s| s.parse().ok()).unwrap_or(0.0);
    let den: f64 = parts.next().and_then(|s| s.parse().ok()).unwrap_or(1.0);
    if den == 0.0 {
        0.0
    } else {
        num / den
    }
}
