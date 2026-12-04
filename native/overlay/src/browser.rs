use std::{path::Path, rc::Rc, sync::mpsc};
use capy_overlay::{HubOrigin, Resource};
use webview2_com::{Microsoft::Web::WebView2::Win32::*, *};
use windows::{core::{w, BOOL, HSTRING, Interface, PCWSTR, PWSTR, Result as ComResult}, Win32::{
    Foundation::{E_POINTER, HWND, RECT}, UI::WindowsAndMessaging::GetClientRect}};
use crate::{host::Host, window};

fn required<T>(v: Option<T>) -> ComResult<T> { v.ok_or_else(|| E_POINTER.into()) }
fn string(read: impl FnOnce(*mut PWSTR) -> ComResult<()>) -> ComResult<String> {
    let mut raw = PWSTR::null();
    let result = read(&mut raw);
    let value = CoTaskMemPWSTR::from(raw);
    result?;
    Ok(value.to_string())
}
fn arguments(port: u16) -> String {
    format!("--disable-features=CalculateNativeWinOcclusion --disable-renderer-backgrounding \
        --disable-background-timer-throttling --disable-backgrounding-occluded-windows \
        --disable-background-networking --disable-component-update --disable-sync --disable-extensions \
        --disable-breakpad --disable-crash-reporter --no-first-run --disable-quic \
        --force-webrtc-ip-handling-policy=disable_non_proxied_udp \
        --proxy-server=http://overlay-blocked.invalid:80 \
        --proxy-bypass-list=\"<-loopback>;http://127.0.0.1:{port}\" \
        --host-resolver-rules=\"MAP * ~NOTFOUND, EXCLUDE 127.0.0.1\"")
}

#[derive(Clone)]
pub struct Browser { controller: ICoreWebView2Controller, core: ICoreWebView2 }

impl Browser {
    pub fn create(host: &Rc<Host>, profile: &Path) -> window::Result<Self> {
        unsafe {
            let options = CoreWebView2EnvironmentOptions::default();
            options.set_additional_browser_arguments(arguments(host.hub.port()));
            let options: ICoreWebView2EnvironmentOptions = options.into();
            let (tx, rx) = mpsc::channel();
            let handler = CreateCoreWebView2EnvironmentCompletedHandler::create(Box::new(move |hr, env| {
                let _ = tx.send(hr.and_then(|_| required(env))); Ok(())
            }));
            CreateCoreWebView2EnvironmentWithOptions(PCWSTR::null(), &HSTRING::from(profile.as_os_str()),
                &options, &handler)?;
            let env = wait_with_pump(rx)??;
            let (tx, rx) = mpsc::channel();
            let handler = CreateCoreWebView2ControllerCompletedHandler::create(Box::new(move |hr, controller| {
                let _ = tx.send(hr.and_then(|_| required(controller))); Ok(())
            }));
            env.CreateCoreWebView2Controller(host.hwnd, &handler)?;
            let controller = wait_with_pump(rx)??;
            let result = (|| -> window::Result<Self> {
                controller.cast::<ICoreWebView2Controller2>()?.SetDefaultBackgroundColor(
                    COREWEBVIEW2_COLOR { A: 255, R: 6, G: 6, B: 9 })?;
                let core = controller.CoreWebView2()?;
                let browser = Self { core, controller: controller.clone() };
                browser.configure(host, &env)?;
                controller.SetIsVisible(true)?;
                Ok(browser)
            })();
            if result.is_err() { let _ = controller.Close(); }
            result
        }
    }
    unsafe fn configure(&self, host: &Rc<Host>, env: &ICoreWebView2Environment) -> ComResult<()> {
        let core = &self.core;
        let settings = core.Settings()?;
        settings.SetAreDevToolsEnabled(false)?;
        settings.SetAreDefaultContextMenusEnabled(false)?;
        settings.SetIsStatusBarEnabled(false)?;
        settings.SetIsZoomControlEnabled(false)?;
        settings.SetAreHostObjectsAllowed(false)?;
        let forms: ICoreWebView2Settings4 = settings.cast()?;
        forms.SetIsPasswordAutosaveEnabled(false)?;
        forms.SetIsGeneralAutofillEnabled(false)?;

        // Install every restriction before navigating. An older runtime missing an
        // essential interface fails startup while the window is still cloaked.
        let mut token = 0;
        let policy = host.hub.clone();
        let deny = env.CreateWebResourceResponse(None, 403, w!("Forbidden"), w!("Cache-Control: no-store"))?;
        core.cast::<ICoreWebView2_22>()?.AddWebResourceRequestedFilterWithRequestSourceKinds(
            w!("*"), COREWEBVIEW2_WEB_RESOURCE_CONTEXT_ALL, COREWEBVIEW2_WEB_RESOURCE_REQUEST_SOURCE_KINDS_ALL)?;
        core.add_WebResourceRequested(&WebResourceRequestedEventHandler::create(Box::new(move |_, e| {
            let e = required(e)?;
            if !allowed_request(&policy, &e).unwrap_or(false) { e.SetResponse(&deny)?; }
            Ok(())
        })), &mut token)?;
        core.cast::<ICoreWebView2_18>()?.add_LaunchingExternalUriScheme(
            &LaunchingExternalUriSchemeEventHandler::create(Box::new(|_, e| required(e)?.SetCancel(true))), &mut token)?;

        let policy = host.hub.clone();
        core.add_FrameNavigationStarting(&NavigationStartingEventHandler::create(Box::new(move |_, e| {
            let e = required(e)?;
            e.SetCancel(true)?;
            if policy.contains(&string(|out| e.Uri(out))?) { e.SetCancel(false)?; }
            Ok(())
        })), &mut token)?;

        let weak = Rc::downgrade(host);
        core.add_NavigationStarting(&NavigationStartingEventHandler::create(Box::new(move |_, e| {
            let e = required(e)?;
            e.SetCancel(true)?;
            if let Some(h) = weak.upgrade() {
                if h.hub.contains(&string(|out| e.Uri(out))?) {
                    let mut id = 0;
                    e.NavigationId(&mut id)?;
                    h.navigating(id);
                    e.SetCancel(false)?;
                }
            }
            Ok(())
        })), &mut token)?;
        let weak = Rc::downgrade(host);
        core.add_NavigationCompleted(&NavigationCompletedEventHandler::create(Box::new(move |core, e| {
            let e = required(e)?;
            let mut ok = BOOL(0);
            let mut status = 0;
            let mut id = 0;
            e.IsSuccess(&mut ok)?;
            e.NavigationId(&mut id)?;
            e.cast::<ICoreWebView2NavigationCompletedEventArgs2>()?.HttpStatusCode(&mut status)?;
            if ok.as_bool() && (200..300).contains(&status) {
                let core = required(core)?;
                if let Some(h) = weak.upgrade() { h.completed(id, &string(|out| core.Source(out))?); }
            }
            Ok(())
        })), &mut token)?;

        let weak = Rc::downgrade(host);
        core.add_WebMessageReceived(&WebMessageReceivedEventHandler::create(Box::new(move |_, e| {
            let e = required(e)?;
            if let Some(h) = weak.upgrade() {
                let source = string(|out| e.Source(out))?;
                if h.hub.is_hub_page(&source) && h.trusted() {
                    if let Ok(msg) = string(|out| e.TryGetWebMessageAsString(out)) { h.page_message(&source, &msg); }
                }
            }
            Ok(())
        })), &mut token)?;

        let weak = Rc::downgrade(host);
        core.add_NewWindowRequested(&NewWindowRequestedEventHandler::create(Box::new(move |core, e| {
            let e = required(e)?;
            e.SetHandled(true)?;
            let Some(h) = weak.upgrade() else { return Ok(()); };
            if !h.trusted() { return Ok(()); }
            let frame = e.cast::<ICoreWebView2NewWindowRequestedEventArgs3>()?.OriginalSourceFrameInfo()?;
            let source = string(|out| frame.Source(out))?;
            let url = string(|out| e.Uri(out))?;
            if h.hub.is_hub_page(&source) && h.hub.is_lightbox_image(&url) {
                let script = format!("window.mrLightbox && mrLightbox({})", serde_json::Value::String(url));
                required(core)?.ExecuteScript(&HSTRING::from(script), None)?;
            }
            Ok(())
        })), &mut token)?;
        core.add_ProcessFailed(&ProcessFailedEventHandler::create(Box::new(|_, _| { window::stop(); Ok(()) })), &mut token)?;
        Ok(())
    }
    pub fn navigate(&self, url: &str) -> window::Result<()> {
        unsafe { self.core.Navigate(&HSTRING::from(url))?; } Ok(())
    }
    pub fn source(&self) -> ComResult<String> { unsafe { string(|out| self.core.Source(out)) } }
    pub fn post(&self, json: &str) { unsafe { let _ = self.core.PostWebMessageAsJson(&HSTRING::from(json)); } }
    pub fn focus(&self) { unsafe { let _ = self.controller.MoveFocus(COREWEBVIEW2_MOVE_FOCUS_REASON_PROGRAMMATIC); } }
    pub fn resize(&self, hwnd: HWND) {
        let mut r = RECT::default();
        unsafe { if GetClientRect(hwnd, &mut r).is_ok() { let _ = self.controller.SetBounds(r); } }
    }
    pub fn close(&self) { unsafe { let _ = self.controller.Close(); } }
}

unsafe fn allowed_request(hub: &HubOrigin, e: &ICoreWebView2WebResourceRequestedEventArgs) -> ComResult<bool> {
    let req = e.Request()?;
    let uri = string(|out| req.Uri(out))?;
    let mut context = COREWEBVIEW2_WEB_RESOURCE_CONTEXT_ALL;
    e.ResourceContext(&mut context)?;
    let kind = match context {
        COREWEBVIEW2_WEB_RESOURCE_CONTEXT_IMAGE => Resource::Image,
        COREWEBVIEW2_WEB_RESOURCE_CONTEXT_MEDIA => Resource::Media,
        _ => Resource::Other,
    };
    Ok(hub.allows_resource(&uri, kind))
}
