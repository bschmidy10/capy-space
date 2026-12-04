//! Commands accepted from startup arguments and marshalled WM_COPYDATA bytes.
#[derive(Clone, Debug, Eq, PartialEq)]
pub(crate) enum Command { Warm, Prep, Show(String), Toggle(String), Hide, Quit }

impl Command {
    pub(crate) fn parse(text: &str) -> Option<Self> {
        Some(match text {
            "" => Self::Warm, "prep" => Self::Prep, "hide" => Self::Hide, "quit" => Self::Quit,
            "show" => Self::Show(String::new()), "toggle" => Self::Toggle(String::new()),
            _ => {
                let (verb, name) = text.split_once(' ')?;
                if !matches!(verb, "show" | "toggle") { return None; }
                if !matches!(name, "home" | "tools" | "agent" | "prefs" | "meetings" | "files" |
                                     "clipboard" | "capysend" | "capyfind" | "capyplugins" | "capyshield") {
                    return None;
                }
                if verb == "toggle" { Self::Toggle(name.to_owned()) } else { Self::Show(name.to_owned()) }
            }
        })
    }

    pub(crate) fn wire(&self) -> String {
        match self {
            Self::Warm => "".into(), Self::Prep => "prep".into(), Self::Hide => "hide".into(),
            Self::Quit => "quit".into(), Self::Show(v) if v.is_empty() => "show".into(),
            Self::Show(v) => format!("show {v}"),
            Self::Toggle(v) if v.is_empty() => "toggle".into(),
            Self::Toggle(v) => format!("toggle {v}"),
        }
    }
}

#[repr(C)]
pub(crate) struct CopyData {
    pub tag: usize,
    pub len: u32,
    pub data: *const u16,
}

// The OS marshals the packet into this process for the lifetime of WM_COPYDATA.
pub(crate) unsafe fn decode(packet: *const CopyData) -> Option<Command> {
    if !packet.is_aligned() { return None; }
    let p = packet.as_ref()?;
    if p.tag != 0 || p.data.is_null() || !p.data.is_aligned() || p.len < 2 || p.len > 128 || p.len % 2 != 0 { return None; }
    let units = std::slice::from_raw_parts(p.data, p.len as usize / 2);
    let (terminator, text) = units.split_last()?;
    if *terminator != 0 || text.contains(&0) { return None; }
    Command::parse(&String::from_utf16(text).ok()?)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exact_framing_and_actions() {
        for (wire, expected) in [("show agent\0", true), ("prep\0", true), ("\0", true),
                                 ("quit", false), ("show\0quit\0", false), ("show --url=x\0", false)] {
            let data: Vec<_> = wire.encode_utf16().collect();
            let mut p = CopyData { tag: 0, len: (2 * data.len()) as u32, data: data.as_ptr() };
            assert_eq!(unsafe { decode(&p) }.is_some(), expected);
            p.tag = 1;
            assert!(unsafe { decode(&p) }.is_none());
            p.tag = 0;
            p.len = 255;
            assert!(unsafe { decode(&p) }.is_none());
        }
    }
}
