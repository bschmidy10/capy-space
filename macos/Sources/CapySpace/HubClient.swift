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

    private let token: () -> String?

    init(origin: HubOrigin, token: @escaping () -> String?) {
        self.origin = origin
        self.token = token
        let configuration = URLSessionConfiguration.ephemeral
        configuration.connectionProxyDictionary = [:]  // never route the token through a proxy
        configuration.httpShouldSetCookies = false
        configuration.timeoutIntervalForRequest = 5
        session = URLSession(configuration: configuration, delegate: HubSessionDelegate(), delegateQueue: nil)
    }

    /// POST (with a body) or GET (without) one API path; the completion runs on the main queue with the JSON reply.
    func call(_ path: String, body: [String: Any]? = nil, includeErrors: Bool = false,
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
        session.dataTask(with: request) { data, response, _ in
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
