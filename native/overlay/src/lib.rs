//! Trusted hub origin and browser policy shared by the native overlay and its tests.
#[cfg(windows)]
pub mod backdrop;
use std::{fs, io, path::Path};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Resource { Image, Media, Other }

#[derive(Clone, Debug)]
pub struct HubOrigin {
    port: u16,
    prefix: String,
}

impl HubOrigin {
    pub fn new(port: u16) -> Option<Self> {
        (port != 0).then(|| Self { port, prefix: format!("http://127.0.0.1:{port}/") })
    }

    pub fn from_config(path: &Path) -> io::Result<Self> {
        use io::Read;
        let invalid = || io::Error::new(io::ErrorKind::InvalidData, "Invalid hub configuration");
        let mut bytes = Vec::new();
        match fs::File::open(path) {
            Ok(file) => { file.take(1024 * 1024 + 1).read_to_end(&mut bytes)?; }
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(Self::new(18200).unwrap()),
            Err(e) => return Err(e),
        }
        if bytes.len() > 1024 * 1024 { return Err(invalid()); }
        let config: serde_json::Value = serde_json::from_slice(bytes.strip_prefix(&[0xef,0xbb,0xbf]).unwrap_or(&bytes))
            .map_err(|_| invalid())?;
        let object = config.as_object().ok_or_else(invalid)?;
        let port = match object.get("web_port") {
            None => 18200,
            Some(value) => value.as_u64().and_then(|p| u16::try_from(p).ok()).ok_or_else(invalid)?,
        };
        Self::new(port).ok_or_else(invalid)
    }

    pub fn port(&self) -> u16 { self.port }

    fn relative<'a>(&self, url: &'a str) -> Option<&'a str> {
        if url.bytes().any(|b| b <= 0x20 || b == 0x7f || b == b'\\') { return None; }
        for prefix in [Some(self.prefix.as_str()), (self.port == 80).then_some("http://127.0.0.1/")].into_iter().flatten() {
            if url.get(..prefix.len()).is_some_and(|x| x.eq_ignore_ascii_case(prefix)) {
                return Some(&url[prefix.len()..]);
            }
        }
        None
    }

    pub fn contains(&self, url: &str) -> bool { self.relative(url).is_some() }

    pub fn is_hub_page(&self, url: &str) -> bool {
        self.relative(url).is_some_and(|value| value.split(['?', '#']).next() == Some(""))
    }

    pub fn startup(&self, url: &str) -> Option<String> {
        if !self.is_hub_page(url) || url.len() > 16384 { return None; }
        // Preserve the escaped query without decoding a credential into the path.
        let (base, fragment) = url.split_once('#').map_or((url, None), |(a, b)| (a, Some(b)));
        let separator = if base.ends_with('?') { "" } else if base.contains('?') { "&" } else { "?" };
        let mut result = format!("{base}{separator}overlay=1&view=home");
        if let Some(value) = fragment { result.push('#'); result.push_str(value); }
        Some(result)
    }

    pub fn allows_resource(&self, url: &str, kind: Resource) -> bool {
        if self.contains(url) { return true; }
        if kind == Resource::Image && url.get(..11).is_some_and(|v| v.eq_ignore_ascii_case("data:image/")) {
            return true;
        }
        matches!(kind, Resource::Image | Resource::Media)
            && url.get(..5).is_some_and(|p| p.eq_ignore_ascii_case("blob:")) && self.contains(&url[5..])
    }

    pub fn is_lightbox_image(&self, url: &str) -> bool {
        let Some(rel) = self.relative(url) else { return false; };
        let path = rel.split(['?', '#']).next().unwrap_or("");
        let parts: Vec<_> = path.split('/').collect();
        let hex = |s: &str| s.len() == 16 && s.bytes().all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b));
        let digits = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit());
        match parts.as_slice() {
            ["api","create","img",name] => name.strip_suffix(".png").is_some_and(|stem| !stem.is_empty()
                && stem.chars().all(|c| c.is_alphanumeric() || matches!(c,'.'|'-'|'_'))),
            ["api","edit",id,"image.png" | "original.png"] => hex(id),
            ["api","upscale",name] => name.strip_suffix(".png").is_some_and(hex),
            ["api","files","thumb",id] => digits(id),
            ["img",name] => digits(name.strip_suffix("_t").unwrap_or(name)),
            _ => false,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn launch_uses_only_the_configured_authority() {
        let hub = HubOrigin::new(18200).unwrap();
        assert_eq!(hub.startup("http://127.0.0.1:18200/?t=test#local").as_deref(),
                   Some("http://127.0.0.1:18200/?t=test&overlay=1&view=home#local"));
        for url in ["http://127.0.0.1:18200.example/", "http://127.0.0.1:18200@other/",
                    "http://localhost:18200/", "http://127.0.0.1:18200/\\other", "https://127.0.0.1:18200/",
                    "http://127.0.0.1:18200/other.html", "javascript:alert(1)"] {
            assert!(hub.startup(url).is_none());
        }
        assert!(HubOrigin::new(80).unwrap().contains("http://127.0.0.1/hub.js"));
    }

    #[test]
    fn resource_kind_and_local_blob_origin_both_matter() {
        let hub = HubOrigin::new(18200).unwrap();
        assert!(hub.allows_resource("blob:http://127.0.0.1:18200/id", Resource::Media));
        assert!(!hub.allows_resource("blob:http://127.0.0.1:18201/id", Resource::Image));
        assert!(!hub.allows_resource("blob:http://127.0.0.1:18200/id", Resource::Other));
        assert!(!hub.allows_resource("data:text/html,x", Resource::Image));
        assert!(hub.allows_resource("data:image/png;base64,abc", Resource::Image));
    }

    #[test]
    fn lightbox_is_scoped_to_known_images() {
        let hub = HubOrigin::new(18200).unwrap();
        for path in ["img/12_t","api/edit/0123456789abcdef/image.png","api/create/img/capy-1.png"] {
            assert!(hub.is_lightbox_image(&format!("{}{path}", hub.prefix)));
        }
        for path in ["api/create/img/../other.png","api/create/img/a%2fb.png","api/status","img/-1","api/files/thumb/1/z"] {
            assert!(!hub.is_lightbox_image(&format!("{}{path}", hub.prefix)));
        }
    }
}
