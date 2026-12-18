import Foundation
import CapyCore

private final class HubSessionDelegate: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

/// Calls the local Capy Space server the way tray.py and launch.py do: loopback only, with the launcher token.
@MainActor
final class HubClient {
    private let origin: HubOrigin
    private let session: URLSession
    /// Streamed answers can take minutes and pause between words while the model thinks (and longer than
    /// `session`'s 5 s idle limit while the model loads).
    private let streamSession: URLSession

    private let token: () -> String?

    init(origin: HubOrigin, token: @escaping () -> String?) {
        self.origin = origin
        self.token = token
        let configuration = URLSessionConfiguration.ephemeral
        configuration.connectionProxyDictionary = [:]  // never route the token through a proxy
        configuration.httpShouldSetCookies = false
        configuration.timeoutIntervalForRequest = 5
        session = URLSession(configuration: configuration, delegate: HubSessionDelegate(), delegateQueue: nil)
        let streaming = URLSessionConfiguration.ephemeral
        streaming.connectionProxyDictionary = [:]
        streaming.httpShouldSetCookies = false
        streaming.timeoutIntervalForRequest = 300
        streaming.timeoutIntervalForResource = 600
        streamSession = URLSession(configuration: streaming, delegate: HubSessionDelegate(), delegateQueue: nil)
    }

    enum StreamError: Error { case unavailable }

    /// POST one API path and hand back the reply's status, headers and body bytes as they arrive (for /api/quick).
    func stream(_ path: String, body: [String: Any]) async throws -> (HTTPURLResponse, URLSession.AsyncBytes) {
        guard path.hasPrefix("/api/"), let token = token(),
              let url = URL(string: "http://127.0.0.1:\(origin.port)\(path)") else { throw StreamError.unavailable }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(token, forHTTPHeaderField: "X-MyRecall-Token")
        request.setValue("1", forHTTPHeaderField: "X-MyRecall")
        request.httpBody = try JSONSerialization.data(withJSONObject: body)
        let (bytes, response) = try await streamSession.bytes(for: request)
        guard let http = response as? HTTPURLResponse else { throw StreamError.unavailable }
        return (http, bytes)
    }

    /// POST (with a body) or GET (without) one API path; the completion runs on the main queue with the JSON reply.
    /// `patient` waits as long as a streamed answer does (for /api/unlock, which waits on Touch ID).
    func call(_ path: String, body: [String: Any]? = nil, includeErrors: Bool = false, patient: Bool = false,
              completion: (([String: Any]?) -> Void)? = nil) {
        guard path.hasPrefix("/api/"), let token = token(),
              let url = URL(string: "http://127.0.0.1:\(origin.port)\(path)") else {
            DispatchQueue.main.async { completion?(nil) }
            return
        }
        var request = URLRequest(url: url)
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(token, forHTTPHeaderField: "X-MyRecall-Token")
        request.setValue("1", forHTTPHeaderField: "X-MyRecall")
        if let body {
            request.httpMethod = "POST"
            request.httpBody = try? JSONSerialization.data(withJSONObject: body)
        }
        (patient ? streamSession : session).dataTask(with: request) { data, response, _ in
            let ok = (response as? HTTPURLResponse).map { (200..<300).contains($0.statusCode) } ?? false
            let json = ok || includeErrors ? data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] } : nil
            DispatchQueue.main.async { completion?(json) }
        }.resume()
    }

    func request(_ path: String, body: [String: Any]? = nil, includeErrors: Bool = false) async -> [String: Any]? {
        await withCheckedContinuation { resume in
            call(path, body: body, includeErrors: includeErrors) { resume.resume(returning: $0) }
        }
    }

    /// GET one API path whose reply may be a JSON array (call/request only hand back objects). nil on any failure.
    /// `patient` allows a slow reply (the briefing gathers weather and news and may ask the model for a summary).
    func fetchJSON(_ path: String, patient: Bool = false) async -> Any? {
        guard path.hasPrefix("/api/"), let token = token(),
              let url = URL(string: "http://127.0.0.1:\(origin.port)\(path)") else { return nil }
        var request = URLRequest(url: url)
        request.setValue(token, forHTTPHeaderField: "X-MyRecall-Token")
        request.setValue("1", forHTTPHeaderField: "X-MyRecall")
        if patient { request.timeoutInterval = 60 }
        guard let (data, response) = try? await (patient ? streamSession : session).data(for: request),
              let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else { return nil }
        return try? JSONSerialization.jsonObject(with: data)
    }

    /// GET one API path's raw bytes (a clipboard image). nil on any failure or non-2xx reply.
    func fetchData(_ path: String) async -> Data? {
        guard path.hasPrefix("/api/"), let token = token(),
              let url = URL(string: "http://127.0.0.1:\(origin.port)\(path)") else { return nil }
        var request = URLRequest(url: url)
        request.setValue(token, forHTTPHeaderField: "X-MyRecall-Token")
        request.setValue("1", forHTTPHeaderField: "X-MyRecall")
        guard let (data, response) = try? await session.data(for: request),
              let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else { return nil }
        return data
    }

    /// POST raw bytes (a screenshot PNG, or packed frames to stitch) and hand back the reply's body and response.
    /// nil on any failure or non-2xx reply. Stitching a long scrolling capture can take a few seconds.
    func upload(_ path: String, data: Data) async -> (Data, HTTPURLResponse)? {
        guard path.hasPrefix("/api/"), let token = token(),
              let url = URL(string: "http://127.0.0.1:\(origin.port)\(path)") else { return nil }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 60
        request.setValue("application/octet-stream", forHTTPHeaderField: "Content-Type")
        request.setValue(token, forHTTPHeaderField: "X-MyRecall-Token")
        request.setValue("1", forHTTPHeaderField: "X-MyRecall")
        guard let (body, response) = try? await streamSession.upload(for: request, from: data),
              let http = response as? HTTPURLResponse, (200..<300).contains(http.statusCode) else { return nil }
        return (body, http)
    }

    /// POST a body and hand over a plain-text reply as it streams in (Click to Do's AI actions). `onText` runs on the
    /// main actor with each new piece; the result is nil when the reply finished, else the error to show. A JSON
    /// error reply ({"error": ...}) comes back as that message.
    func stream(_ path: String, body: [String: Any], onText: @escaping @MainActor (String) -> Void) async -> String? {
        guard path.hasPrefix("/api/"), let token = token(),
              let url = URL(string: "http://127.0.0.1:\(origin.port)\(path)") else { return "Capy Space isn’t running." }
        var request = URLRequest(url: url)
        request.httpMethod = "POST"
        request.timeoutInterval = 300  // the first answer can wait for the model to load
        request.setValue("application/json", forHTTPHeaderField: "Content-Type")
        request.setValue(token, forHTTPHeaderField: "X-MyRecall-Token")
        request.setValue("1", forHTTPHeaderField: "X-MyRecall")
        request.httpBody = try? JSONSerialization.data(withJSONObject: body)
        do {
            let (bytes, response) = try await streamSession.bytes(for: request)
            let status = (response as? HTTPURLResponse)?.statusCode ?? 0
            guard (200..<300).contains(status) else {
                var data = Data()
                for try await byte in bytes { data.append(byte) }
                let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
                return json?["error"] as? String ?? "Capy Space couldn’t do that (\(status))."
            }
            var pending = ""
            var last = Date()
            for try await character in bytes.characters {
                pending.append(character)
                if Date().timeIntervalSince(last) > 0.05 {
                    let piece = pending
                    pending = ""
                    last = Date()
                    onText(piece)
                }
            }
            if !pending.isEmpty { onText(pending) }
            return nil
        } catch is CancellationError {
            return nil
        } catch {
            return error.localizedDescription
        }
    }

    /// A capy: link's question goes to the hub's inbox; `link: true` makes actions wait for Enter, as on Windows.
    func inject(question: String, completion: @escaping (Bool) -> Void) {
        call("/api/hub/inject", body: ["text": question, "link": true]) { completion($0 != nil) }
    }
}
