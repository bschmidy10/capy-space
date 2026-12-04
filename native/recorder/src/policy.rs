use crate::{Result, Skip};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Power { Full, Battery, Saver, }
#[derive(Clone, PartialEq)]
pub struct Policy {
    pub interval_seconds: u64,
    pub idle_seconds: u64,
    pub pause_on_saver: bool,
    pub min_change: f64,
    pub min_text_change: f64,
    pub max_width: u32,
    pub quality: u8,
    pub redact_secrets: bool,
    pub exclude_processes: Vec<String>,
    pub exclude_titles: Vec<String>,
    pub exclude_sites: Vec<String>,
    pub exclude_private: bool,
}
#[derive(Clone)]
pub struct State {
    pub grant: Option<[u8; 16]>,
    pub epoch: u64,
    pub paused: bool,
    /// Must be measured in the same unlocked input session as the subject.
    pub idle_seconds: u64,
    pub power: Power,
    pub policy: Policy,
}
impl State {
    pub fn admit(&self) -> Result<()> {
        if self.grant.is_none() { return Err(Skip::Locked); }
        if self.paused { return Err(Skip::Paused); }
        self.policy.validate()?;
        if self.power == Power::Saver && self.policy.pause_on_saver {
            return Err(Skip::Battery);
        }
        if self.idle_seconds > self.policy.idle_seconds {
            return Err(Skip::Idle);
        }
        Ok(())
    }
}

#[derive(Clone, PartialEq, Eq, Hash)]
pub enum Page {
    Native,

    /// No evidence, unsupported browser, WebView or privacy mode unavailable.
    Unknown,

    /// Authoritative browser chrome, canonical ASCII DNS host and decoded path.
    /// document identifies the top-level navigation, including same-URL reloads.
    Browser(BrowserPage),
}
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct BrowserPage {
    host: String,
    path: String,
    private: bool,
    navigation: u64,
    origin: String,
}
impl Page {
    /// Supply current top-level provider evidence for this HWND, from browser
    /// chrome and the active browser document. Never use page text as either signal.
    /// Require complete absolute addresses and an explicit profile/private verdict.
    pub fn browser(chrome: &str, document: &str, private: Option<bool>,
        navigation: u64) -> Result<Self> {
        if navigation == 0 || chrome != document || chrome.len() > 8192 ||
                chrome.chars().any(|c|
                        c.is_control() || c.is_whitespace() || c == '\\') {
            return Err(Skip::Unknown);
        }
        let (scheme, rest) = chrome.split_once("://").ok_or(Skip::Unknown)?;
        if !matches!(scheme,"https"|"http") { return Err(Skip::Unknown); }
        let end = rest.find(['/', '?', '#']).unwrap_or(rest.len());
        let authority = &rest[..end];
        let mut parts = authority.split(':');
        let host = parts.next().unwrap_or("");
        let host = host.strip_suffix('.').unwrap_or(host);
        if !domain(host) { return Err(Skip::Unknown); }
        if let Some(port) = parts.next() {
            if !port.bytes().all(|b| b.is_ascii_digit()) ||
                        port.parse::<u16>().ok().is_none_or(|p| p == 0) ||
                    parts.next().is_some() {
                return Err(Skip::Unknown);
            }
        }
        let suffix = &rest[end..];
        let path =
            if suffix.starts_with('/') {
                suffix.to_owned()
            } else { format!("/{suffix}") };
        if path.contains('%') ||
                path.split(['/', '?', '#']).any(|p| matches!(p,"."|"..")) {
            return Err(Skip::Unknown);
        }
        Ok(Self::Browser(BrowserPage {
                    host: host.to_ascii_lowercase(),
                    path,
                    private: private.ok_or(Skip::Unknown)?,
                    navigation,
                    origin: format!("{scheme}://{authority}"),
                }))
    }
}
#[derive(Clone, PartialEq, Eq, Hash)]
pub struct Subject {
    pub hwnd: usize,
    pub pid: u32,
    pub tid: u32,
    pub process_birth: u64,
    pub app: String,
    pub title: String,
    pub page: Page,
    /// The host identifies its own and assistant surfaces even in shared executables.
    pub assistant: bool,
}

const BROWSERS: &[&str] =
    &["msedge.exe", "chrome.exe", "brave.exe", "vivaldi.exe", "opera.exe",
                "opera_gx.exe", "arc.exe", "firefox.exe", "thorium.exe",
                "chromium.exe", "msedgewebview2.exe", "iexplore.exe",
                "waterfox.exe", "librewolf.exe", "floorp.exe", "zen.exe"];
const ASSISTANTS: &[&str] =
    &["capy.exe", "capy-hub.exe", "capy-overlay.exe", "capy-tray.exe",
                "myrecall.exe", "codex.exe", "claude.exe", "chatgpt.exe",
                "copilot.exe"];
const ALWAYS_PRIVATE: &[&str] =
    &["lockapp.exe", "credentialuibroker.exe", "consent.exe", "logonui.exe"];
const OWN_TITLES: &[&str] =
    &["capy space", "capy here", "myrecall", "chatgpt", "claude", "codex",
                "copilot"];

fn domain(host: &str) -> bool {
    host.len() <= 253 &&
        host.split('.').all(|s|
                !s.is_empty() && s.len() <= 63 && !s.starts_with('-') &&
                        !s.ends_with('-') &&
                    s.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'-'))
}

fn site_matches(host: &str, path: &str, raw: &str) -> Result<bool> {
    let rule = raw.trim().to_lowercase();
    let rule =
        rule.strip_prefix("https://").or_else(||
                    rule.strip_prefix("http://")).unwrap_or(&rule);
    let (domain_rule, prefix) =
        rule.trim_matches('/').split_once('/').unwrap_or((rule.trim_matches('/'),
                ""));
    let domain_rule =
        domain_rule.trim_end_matches('.').strip_prefix("www.").unwrap_or(domain_rule.trim_end_matches('.'));
    if !domain(domain_rule) { return Err(Skip::Unknown); }
    let host = host.strip_prefix("www.").unwrap_or(host);
    Ok((host == domain_rule || host.ends_with(&format!(".{domain_rule}"))) &&
            (prefix.is_empty() ||
                    path.trim_start_matches('/').to_lowercase().starts_with(prefix)))
}
impl Policy {
    pub(crate) fn validate(&self) -> Result<()> {
        if !(1..=60).contains(&self.interval_seconds) ||
                                self.idle_seconds == 0 ||
                            !(0.0..=255.).contains(&self.min_change) ||
                        !(0.0..=1.).contains(&self.min_text_change) ||
                    !(1..=8192).contains(&self.max_width) || self.quality > 100
            {
            return Err(Skip::Unknown);
        }
        Ok(())
    }
    pub(crate) fn admit_process(&self, app: &str, assistant: bool)
        -> Result<()> {
        if app.is_empty() || app.contains(['\\', '/', ':']) {
            return Err(Skip::Unknown);
        }
        let app = app.to_lowercase();
        if assistant || ASSISTANTS.contains(&app.as_str()) ||
                    ALWAYS_PRIVATE.contains(&app.as_str()) ||
                self.exclude_processes.iter().any(|v| v.to_lowercase() == app)
            {
            return Err(Skip::Excluded);
        }
        Ok(())
    }
    pub(crate) fn admit_title(&self, title: &str) -> Result<()> {
        if title.trim().is_empty() { return Err(Skip::Unknown); }
        let title = title.to_lowercase();
        if OWN_TITLES.iter().any(|word| title.contains(word)) ||
                    self.exclude_titles.iter().any(|v|
                            !v.is_empty() && title.contains(&v.to_lowercase())) ||
                self.exclude_private &&
                    ["inprivate", "incognito", "private browsing",
                                    "private window"].iter().any(|v| title.contains(v)) {
            return Err(Skip::Excluded);
        }
        Ok(())
    }
    pub fn admit(&self, s: &Subject) -> Result<()> {
        if s.hwnd == 0 || s.pid == 0 || s.tid == 0 || s.process_birth == 0 {
            return Err(Skip::Unknown);
        }
        self.admit_process(&s.app, s.assistant)?;
        self.admit_title(&s.title)?;
        let app = s.app.to_lowercase();
        match &s.page {
            Page::Native if !BROWSERS.contains(&app.as_str()) => Ok(()),
            Page::Browser(page) => {
                let BrowserPage { host, path, private, navigation: document,
                        .. } = page;
                if self.exclude_private && *private {
                    return Err(Skip::Excluded);
                }
                if *document == 0 || !domain(host) || !path.starts_with('/')
                            || path.contains(['\\', '%', '\0']) ||
                        path.split('/').any(|p| matches!(p,"."|"..")) {
                    return Err(Skip::Unknown);
                }
                let host = host.to_ascii_lowercase();
                for entry in &self.exclude_sites {
                    if !entry.trim().is_empty() &&
                            site_matches(&host, path, entry)? {
                        return Err(Skip::Excluded);
                    }
                }
                Ok(())
            }
            _ => Err(Skip::Unknown),
        }
    }
}
