import Foundation

/// The web UI talks to its Windows host through WebView2's `window.chrome.webview` (postMessage, and "message"
/// events carrying JSON). This script gives WKWebView the same shape, so app/web runs unchanged on the Mac:
///   page -> host: chrome.webview.postMessage("hide" | "ready" | "prepped") -> WKScriptMessageHandler "capy"
///   host -> page: window.__capyDeliver({type: "show", view: ...}) -> a MessageEvent on chrome.webview
enum WebBridge {
    static let handlerName = "capy"
    private static let appBuild = (try? JSONEncoder().encode(AppBuild.installed))
        .flatMap { String(data: $0, encoding: .utf8) } ?? "{}"

    static let userScript = """
    (() => {
      if (window.top !== window || !window.webkit?.messageHandlers?.\(handlerName)) return;
      const target = new EventTarget();
      const handler = window.webkit.messageHandlers.\(handlerName);
      const bridge = Object.freeze({
        platform: "macos",
        appBuild: Object.freeze(\(appBuild)),
        postMessage: (message) => handler.postMessage(typeof message === "string" ? message : JSON.stringify(message)),
        addEventListener: (type, listener, options) => target.addEventListener(type, listener, options),
        removeEventListener: (type, listener, options) => target.removeEventListener(type, listener, options),
      });
      Object.defineProperty(window, "chrome", { value: Object.freeze({ webview: bridge }), configurable: false });
      Object.defineProperty(window, "__capyDeliver", {
        value: (data) => { target.dispatchEvent(new MessageEvent("message", { data })); },
        configurable: false,
      });
    })();
    """

    /// JavaScript that delivers one host message to the page, the equivalent of PostWebMessageAsJson.
    static func deliver(_ message: [String: Any]) -> String? {
        guard let data = try? JSONSerialization.data(withJSONObject: message),
              let json = String(data: data, encoding: .utf8) else { return nil }
        return "window.__capyDeliver && window.__capyDeliver(\(json));"
    }
}
