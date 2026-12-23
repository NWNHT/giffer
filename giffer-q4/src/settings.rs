use serde::{Deserialize, Serialize};
use std::fs;
use std::path::PathBuf;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum OutputFormat {
    Gif,
    Mp4,
}

impl OutputFormat {
    pub fn ext(&self) -> &'static str {
        match self {
            OutputFormat::Gif => "gif",
            OutputFormat::Mp4 => "mp4",
        }
    }
    pub fn label(&self) -> &'static str {
        match self {
            OutputFormat::Gif => "GIF",
            OutputFormat::Mp4 => "MP4",
        }
    }
    pub fn cycle(&self) -> OutputFormat {
        match self {
            OutputFormat::Gif => OutputFormat::Mp4,
            OutputFormat::Mp4 => OutputFormat::Gif,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Settings {
    /// Resolution as a percentage of the source (5..=100, step 5)
    pub scale_pct: u32,
    /// Output framerate in fps (1..=60)
    pub fps: u32,
    /// Quality 1..=10 (GIF: colors+dither, MP4: CRF)
    pub quality: u32,
    /// Target maximum file size in megabytes (1..=128)
    pub target_mb: u32,
    /// Automatically shrink output until it fits under target_mb
    pub auto_fit: bool,
    /// Loop the GIF forever (unchecked = play once)
    pub loop_output: bool,
    pub format: OutputFormat,
}

impl Default for Settings {
    fn default() -> Self {
        Settings {
            scale_pct: 100,
            fps: 15,
            quality: 8,
            target_mb: 5,
            auto_fit: true,
            loop_output: true,
            format: OutputFormat::Gif,
        }
        .clamp()
    }
}

impl Settings {
    pub fn clamp(mut self) -> Self {
        self.scale_pct = self.scale_pct.clamp(5, 100);
        self.fps = self.fps.clamp(1, 60);
        self.quality = self.quality.clamp(1, 10);
        self.target_mb = self.target_mb.clamp(1, 128);
        self
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Profile {
    pub name: String,
    pub settings: Settings,
}

#[derive(Debug, Default, Serialize, Deserialize)]
pub struct ProfileStore {
    pub profiles: Vec<Profile>,
}

impl ProfileStore {
    pub fn path() -> PathBuf {
        dirs::config_dir()
            .unwrap_or_else(|| PathBuf::from("."))
            .join("giffer-q4")
            .join("profiles.json")
    }

    pub fn load() -> Self {
        fs::read_to_string(Self::path())
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default()
    }

    pub fn save(&self) -> anyhow::Result<()> {
        let path = Self::path();
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        fs::write(&path, serde_json::to_string_pretty(self)?)?;
        Ok(())
    }

    pub fn upsert(&mut self, name: &str, settings: Settings) {
        if let Some(p) = self.profiles.iter_mut().find(|p| p.name == name) {
            p.settings = settings;
        } else {
            self.profiles.push(Profile {
                name: name.to_string(),
                settings,
            });
        }
        self.profiles.sort_by(|a, b| a.name.to_lowercase().cmp(&b.name.to_lowercase()));
    }

    pub fn remove(&mut self, name: &str) -> bool {
        let before = self.profiles.len();
        self.profiles.retain(|p| p.name != name);
        self.profiles.len() < before
    }
}
