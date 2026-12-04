use serde_json::{json, Value};
use std::collections::{BTreeSet, VecDeque};
use std::time::{Duration, Instant};

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Action {
    Open,
    Clipboard,
    Click,
    Captions,
    StartMeeting,
    StopMeeting,
    Meetings,
    Pause,
    Resume,
    Dnd(bool),
    Prefs,
    Report,
    Restart,
    Quit,
}

pub type Notice = (String, String);

pub struct Item {
    pub label: &'static str,
    pub action: Option<Action>,
    pub checked: bool,
    pub enabled: bool,
}

pub fn menu(s: &Value) -> Vec<Item> {
    use Action::*;
    let active = s["meeting"]["recording"] == true;
    let paused = s["paused"] == true;
    let dnd = s["dnd"] == true;
    let known = s["paused"].is_boolean();
    let item =
        |label, action, checked, enabled|
            Item { label, action, checked, enabled };
    vec![item("Open Capy Space", Some(Open), false, true),
        item("Clipboard", Some(Clipboard), false, true),
        item("Click to Do", Some(Click), false, true),
        item("Live captions", Some(Captions), false, true),
        item(if active {"Stop meeting notes"} else {"Start meeting notes"},
        Some(if active {StopMeeting} else {StartMeeting}), active, known),
        item("Meeting notes…", Some(Meetings), false, true),
        item("", None, false, false),
        item("Pause recording", Some(if paused {Resume} else {Pause}), paused,
        known), item("Do not disturb", Some(Dnd(!dnd)), dnd, known),
        item("Preferences && privacy", Some(Prefs), false, true),
        item("Report a problem…", Some(Report), false, true),
        item("Restart Capy Space", Some(Restart), false, true),
        item("", None, false, false),
        item("Quit Capy Space", Some(Quit), false, true),]
}

impl Action {
    pub fn post(self) -> Option<(&'static str, Value)> {
        Some(match self {
                Self::StartMeeting =>
                    ("/api/meetings/start", json!({"sources":"both"})),
                Self::StopMeeting => ("/api/meetings/stop", json!({})),
                Self::Pause => ("/api/pause", json!({})),
                Self::Resume => ("/api/resume", json!({})),
                Self::Dnd(value) => ("/api/prefs/all", json!({"dnd":value})),
                Self::Report =>
                    ("/api/report",
                        json!({"text":"(reported from the tray - see the logs)",
                                "page":"tray"})),
                _ => return None,
            })
    }
}

pub fn quiet(s: &Value) -> bool {
    s["dnd"] == true || s["quiet"] == true ||
        s["quiet"].as_str().is_some_and(|s| !s.is_empty())
}

pub fn presentation(s: &Value, stopped: bool) -> (&'static str, String) {
    let (icon, text) =
        if stopped {
            ("error", "stopped after repeated crashes".into())
        } else if s["paused"].as_bool().is_none() {
            ("starting", "starting…".into())
        } else if s["meeting"]["recording"] == true {
            ("meeting",
                format!("taking meeting notes · {} min",
                    s["meeting"]["elapsed"].as_f64().unwrap_or(0.) as u64 / 60))
        } else {
            let paused = s["paused"] == true;
            let state =
                if paused {
                    "paused"
                } else if s["skip_reason"] == "energy saver" {
                    "paused (energy saver)"
                } else { "recording" };
            let power =
                match s["power"]["mode"].as_str() {
                    Some("battery") => " · saving battery",
                    Some("saver") => " · energy saver",
                    _ => "",
                };
            let dnd =
                if s["dnd"] == true { " · do not disturb" } else { "" };
            (if paused { "paused" } else { "normal" },
                format!("{state} · {} snapshots{power}{dnd}",
                    s["frames"].as_u64().unwrap_or(0)))
        };
    (icon, format!("Capy Space - {text}"))
}

#[derive(Default)]
pub struct Events {
    busy: BTreeSet<String>,
    prompt: Value,
    ended: Value,
    check: Value,
    recording: Value,
    nudge: Option<u64>,
}

impl Events {
    pub fn update(&mut self, s: &Value) -> Vec<Notice> {
        let mut out = vec![];
        if !s["paused"].is_boolean() { return out; }
        let mt = &s["meeting"];
        let busy: BTreeSet<String> =
            mt["processing"].as_object().into_iter().flat_map(|v|
                        v.keys().cloned()).collect();
        let mut add = |t: &str, m: String| out.push((t.to_owned(), m));
        if self.busy.difference(&busy).next().is_some() {
            add("Meeting notes ready",
                "Open Capy Space → Meeting notes to read them.".into());
        }
        self.busy = busy;
        let p = &mt["call"]["prompt"];
        if !p["t"].is_null() && p["t"] != self.prompt {
            if p["shown"] != true {
                add("Call detected",
                    format!("{} is using your microphone. To take notes, choose Start meeting notes from this icon's menu.",
                        p["app"].as_str().unwrap_or("An app")));
            }
            self.prompt = p["t"].clone();
        }
        let end = &mt["call"]["ended"];
        if !end["t"].is_null() {
            if !self.ended.is_null() && self.ended != end["t"] {
                add("Call ended",
                    format!("Your {} call ended - writing the notes on the NPU…",end["app"].as_str().unwrap_or("")));
            }
            self.ended = end["t"].clone();
        } else if self.ended.is_null() { self.ended = json!(0); }
        let sc = &s["selfcheck"];
        if !sc["time"].is_null() {
            let n = sc["summary"]["fail"].as_u64().unwrap_or(0);
            if !self.check.is_null() && self.check != sc["time"] && n > 0 {
                add("Capy Space self-check",
                    format!("{n} check(s) failed - see Preferences & privacy → Self-check."));
            }
            self.check = sc["time"].clone();
        }
        let id =
            if mt["recording"] == true {
                mt["id"].clone()
            } else { Value::Null };
        if !id.is_null() && id != self.recording &&
                mt["call"]["mode"] == "auto" {
            if let Some(app) = mt["auto_app"].as_str() {
                add("Meeting notes",
                    format!("Taking notes for your {app} call. They stop when it ends."));
            }
        }
        self.recording = id;
        let mut nudges: Vec<_> =
            s["nudges"].as_array().into_iter().flatten().filter_map(|n|
                        Some((n["id"].as_u64()?, n["title"].as_str()?,
                                n["text"].as_str()?))).collect();
        nudges.sort_by_key(|n| n.0);
        let mut last =
            self.nudge.unwrap_or_else(|| nudges.last().map_or(0, |n| n.0));
        for (id, title, body) in nudges {
            if id > last { add(title, body.to_owned()); last = id; }
        }
        self.nudge = Some(last);
        if quiet(s) { out.clear(); }
        out
    }
}

#[derive(Default)]
pub struct Backoff {
    failures: VecDeque<Instant>,
}
impl Backoff {
    pub fn next(&mut self, now: Instant) -> Option<Duration> {
        self.failures.retain(|t|
                now.duration_since(*t) < Duration::from_secs(600));
        self.failures.push_back(now);
        [2, 5, 15, 30,
                            30].get(self.failures.len() -
                        1).copied().map(Duration::from_secs)
    }
}
