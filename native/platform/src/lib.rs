//! Local IPC for an already-running Capy WinForms glass host.
mod ffi;
#[cfg(windows)]
mod windows;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Command {
    Show(View),
    ExplicitHome,
    Hide,
    Prep,
    Quit,
    Warm,
}

/// Views accepted by the desktop launcher and the WebView overlay handoff.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum View { Home, Prefs, Meetings, Files, Clipboard, Plugins, Shield, Send, Find, Agent, Tools }

impl View {
    pub fn parse(name: &str) -> Option<Self> {
        Some(match name {
            "home" => Self::Home,
            "agent" => Self::Agent,
            "tools" => Self::Tools,
            "prefs" => Self::Prefs,
            "meetings" => Self::Meetings,
            "files" => Self::Files,
            "clipboard" => Self::Clipboard,
            "capyplugins" => Self::Plugins,
            "capyshield" => Self::Shield,
            "capysend" => Self::Send,
            "capyfind" => Self::Find,
            _ => return None,
        })
    }
}

impl Command {
    fn wire(self) -> &'static str {
        use View::*;
        match self {
            Self::Warm => "",
            Self::ExplicitHome => "show home",
            Self::Hide => "hide",
            Self::Prep => "prep",
            Self::Quit => "quit",
            Self::Show(Agent) => "show agent",
            Self::Show(Tools) => "show tools",
            Self::Show(Home) => "show",
            Self::Show(Prefs) => "show prefs",
            Self::Show(Meetings) => "show meetings",
            Self::Show(Files) => "show files",
            Self::Show(Clipboard) => "show clipboard",
            Self::Show(Plugins) => "show capyplugins",
            Self::Show(Shield) => "show capyshield",
            Self::Show(Send) => "show capysend",
            Self::Show(Find) => "show capyfind",
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Status {
    Absent,
    Host { responsive: bool, visible: Option<bool> },
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Error {
    Unsupported, InstallPath, Ambiguous, Absent, TargetChanged, DeliveryFailed, Rejected, Unverified,
}

impl Error {
    pub fn code(self) -> &'static str {
        match self {
            Self::Unsupported => "windows_required",
            Self::InstallPath => "install_path_unavailable",
            Self::Ambiguous => "ambiguous_host",
            Self::Absent => "host_absent",
            Self::TargetChanged => "target_changed",
            Self::DeliveryFailed => "delivery_unconfirmed",
            Self::Rejected => "command_rejected",
            Self::Unverified => "unverified_host",
        }
    }
}

/// Probe Win32 IPC and DWM visibility. WebView navigation and paint readiness are private to the host.
pub fn status() -> Result<Status, Error> {
    #[cfg(windows)]
    { windows::status() }
    #[cfg(not(windows))]
    { Err(Error::Unsupported) }
}

/// Queue one command. Acknowledgement means that the host accepted the message.
pub fn send(command: Command) -> Result<(), Error> {
    #[cfg(windows)]
    { windows::send(command) }
    #[cfg(not(windows))]
    { let _ = command.wire(); Err(Error::Unsupported) }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn launcher_views_use_the_host_vocabulary() {
        assert_eq!(Command::Hide.wire(), "hide");
        assert_eq!(Command::Show(View::Home).wire(), "show");
        for name in ["prefs", "meetings", "files", "clipboard", "capyplugins", "capyshield", "capysend", "capyfind"] {
            assert_eq!(Command::Show(View::parse(name).unwrap()).wire(), format!("show {name}"));
        }
        for invalid in ["", "Prefs", "capy:question", "https://example.invalid", "prefs#x", "quit", "files\0hide"] {
            assert_eq!(View::parse(invalid), None);
        }
    }
}
