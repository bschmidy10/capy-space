use std::{cell::{Cell, RefCell}, collections::VecDeque, time::{Duration, Instant}};
use capy_overlay::HubOrigin;
use serde_json::json;
use windows::Win32::{Foundation::{HWND, LPARAM, WPARAM, RECT}, UI::WindowsAndMessaging::*};
use crate::{browser::Browser, commands::Command, window};

struct Backdrop { value: String, lum: f64, bounds: RECT, at: Instant }

pub struct Host {
    pub hwnd: HWND,
    pub hub: HubOrigin,
    pub fixture: bool,
    browser: RefCell<Option<Browser>>,
    pending: RefCell<Option<Command>>,
    queue: RefCell<VecDeque<Command>>,
    navigation: Cell<u64>,
    ready: Cell<bool>,
    shown: Cell<bool>,
    awaiting: Cell<bool>,
    previous: Cell<Option<window::FocusTarget>>,
    prep: RefCell<Option<Backdrop>>,
    painted: Cell<bool>,
}

impl Host {
    pub fn new(hwnd: HWND, hub: HubOrigin, fixture: bool, pending: Command) -> Self {
        // The first toggle opens a hidden host. Subsequent taps can cancel that intent before paint.
        let pending = match pending { Command::Toggle(view) => Command::Show(view), cmd => cmd };
        Self { hwnd, hub, fixture, browser: Default::default(), queue: Default::default(),
            pending: RefCell::new(Some(pending)), navigation: Cell::new(0), ready: Cell::new(false),
            shown: Cell::new(false), awaiting: Cell::new(false), previous: Cell::new(None),
            prep: Default::default(), painted: Cell::new(false) }
    }
    pub fn attach(&self, browser: Browser) { self.browser.replace(Some(browser)); self.resize(); }
    pub fn close(&self) { if let Some(b) = self.browser.take() { b.close(); } }
    fn browser(&self) -> Option<Browser> { self.browser.borrow().clone() }
    pub fn navigate(&self, url: &str) -> window::Result<()> { self.browser().ok_or("no controller")?.navigate(url) }
    pub fn resize(&self) { if let Some(b) = self.browser() { b.resize(self.hwnd); } }
    pub fn trusted(&self) -> bool {
        self.ready.get() && self.browser().and_then(|b| b.source().ok()).is_some_and(|s| self.hub.is_hub_page(&s))
    }
    pub fn navigating(&self, id: u64) {
        self.navigation.set(id);
        self.ready.set(false);
        self.prep.take();
        self.painted.set(false);
        if self.shown.get() {
            self.hide(false);
            self.pending.replace(Some(Command::Show(String::new())));
        }
    }
    pub fn completed(&self, id: u64, source: &str) {
        if self.navigation.get() != id || !self.hub.is_hub_page(source) { return; }
        self.ready.set(true);
        let command = self.pending.take();
        if let Some(cmd) = command { self.run(cmd); }
    }
    pub fn enqueue(&self, cmd: Command) -> bool {
        let mut queue = self.queue.borrow_mut();
        if queue.len() >= 32 { return false; }
        queue.push_back(cmd);
        if unsafe { PostMessageW(Some(self.hwnd), window::DISPATCH, WPARAM(0), LPARAM(0)) }.is_err() {
            queue.pop_back(); return false;
        }
        true
    }
    pub fn drain(&self) {
        let next = self.queue.borrow_mut().pop_front();
        if let Some(cmd) = next { self.run(cmd); }
    }
    fn post(&self, value: serde_json::Value) {
        if self.trusted() {
            if let Some(b) = self.browser() { b.post(&value.to_string()); }
        }
    }
    fn grab(&self, r: RECT) -> Option<Backdrop> {
        let (value, lum) = if self.fixture {
            ("data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jBesAAAAASUVORK5CYII=".to_owned(), 0.2)
        } else {
            capy_overlay::backdrop::grab(r.left, r.top, r.right-r.left, r.bottom-r.top)?
        };
        Some(Backdrop { value, lum, bounds: r, at: Instant::now() })
    }
    fn run(&self, cmd: Command) {
        match cmd {
            Command::Warm => (),
            Command::Quit => window::stop(),
            Command::Hide => { self.pending.take(); self.hide(true); }
            Command::Prep if !self.shown.get() && self.trusted() => {
                let r = window::screen(self.fixture, true);
                self.prep.take();
                self.painted.set(false);
                if let Some(bg) = self.grab(r) {
                    let msg = json!({"type":"prep","bg":bg.value,"lum":bg.lum});
                    self.prep.replace(Some(bg));
                    window::fit(self.hwnd, r);
                    self.post(msg);
                }
            }
            Command::Prep => (),
            Command::Show(view) => self.show(view),
            Command::Toggle(view) => {
                let opening = matches!(*self.pending.borrow(), Some(Command::Show(_))) || self.awaiting.get();
                if opening || (self.shown.get() && (self.fixture || unsafe { GetForegroundWindow() } == self.hwnd)) {
                    self.pending.take();
                    self.hide(true);
                } else { self.show(view); }
            }
        }
    }
    fn show(&self, view: String) {
        if !self.trusted() { self.pending.replace(Some(Command::Show(view))); return; }
        if self.shown.get() {
            self.post(json!({"type":"show","view":view}));
            if !self.awaiting.get() { self.focus(); }
            return;
        }
        if !self.fixture {
            let front = unsafe { GetForegroundWindow() };
            self.previous.set(if front == self.hwnd { None } else { window::FocusTarget::remember(front) });
        }
        let r = window::screen(self.fixture, true);
        let cached = self.prep.take().filter(|bg| bg.bounds == r && bg.at.elapsed() < Duration::from_secs(3));
        let reuse = cached.is_some();
        let bg = cached.or_else(|| self.grab(r));
        window::fit(self.hwnd, r);
        self.shown.set(true);
        self.awaiting.set(true);
        self.post(json!({"type":"show","view":view,
            "bg": if reuse { "" } else { bg.as_ref().map_or("", |b| b.value.as_str()) },
            "lum":bg.as_ref().map_or(0.2, |b| b.lum)}));
        if (reuse && self.painted.get()) || !window::timer(self.hwnd, window::REVEAL, 160) { self.reveal(); }
    }
    pub fn reveal(&self) {
        if !self.awaiting.get() || !self.shown.get() || !self.trusted() { return; }
        self.awaiting.set(false);
        window::cancel_timer(self.hwnd, window::REVEAL);
        if window::cloak(self.hwnd, false).is_err() { window::stop(); return; }
        self.focus();
    }
    fn focus(&self) {
        if self.fixture { return; }
        window::force_focus(self.hwnd);
        if let Some(b) = self.browser() { b.focus(); }
    }
    pub fn showing(&self) -> bool { self.shown.get() && !self.awaiting.get() }
    pub fn hide(&self, restore: bool) {
        if !self.shown.replace(false) { return; }
        self.awaiting.set(false);
        window::cancel_timer(self.hwnd, window::REVEAL);
        if window::cloak(self.hwnd, true).is_err() { window::stop(); return; }
        self.post(json!({"type":"hide"}));
        if restore && !self.fixture && unsafe { GetForegroundWindow() } == self.hwnd {
            let back = self.previous.take().and_then(|target| target.restore()).unwrap_or_else(|| unsafe { GetShellWindow() });
            window::force_focus(back);
        }
    }
    pub fn page_message(&self, source: &str, message: &str) {
        if !self.hub.is_hub_page(source) || !self.trusted() { return; }
        match message {
            "hide" => self.hide(true),
            "ready" => self.reveal(),
            "prepped" => { self.painted.set(self.prep.borrow().is_some()); if self.awaiting.get() { self.reveal(); } }
            _ => (),
        }
    }
}
