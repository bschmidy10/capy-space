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
    /// Streamed answers can take minutes and pause between words while the model thinks.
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

    /// A capy: link's question goes to the hub's inbox; `link: true` makes actions wait for Enter, as on Windows.
    func inject(question: String, completion: @escaping (Bool) -> Void) {
        call("/api/hub/inject", body: ["text": question, "link": true]) { completion($0 != nil) }
    }
}
