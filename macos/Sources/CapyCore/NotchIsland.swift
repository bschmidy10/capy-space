import Foundation

/// What the notch island can show, highest priority first. The island shows one at a time; the rest wait.
public enum IslandActivity: Equatable, Sendable {
    /// A call app turned on the microphone: offer meeting notes (Take notes, Not now, Never for the app).
    case callOffer(app: String)
    /// Meeting notes are being taken, since `since`.
    case notes(since: Date)
    /// Capy is still writing a reply that Ask Capy no longer shows (it was closed mid-answer).
    case answering
    /// The reply finished while Ask Capy was closed: a one-line peek that opens the answer.
    case answerReady(preview: String)
    /// Click to Do froze the screen and is reading its text.
    case clickToDo
    /// A short-lived notice, such as screen history pausing.
    case notice(IslandNotice)

    /// Compact states sit beside the notch; expanded ones grow below it and take clicks.
    public var isExpanded: Bool {
        switch self {
        case .callOffer, .answerReady: return true
        default: return false
        }
    }
}

public enum IslandNotice: String, Equatable, Sendable {
    case historyPaused, historyResumed, historyNeedsPermission

    public var text: String {
        switch self {
        case .historyPaused: return "History paused"
        case .historyResumed: return "History on"
        case .historyNeedsPermission: return "Needs permission"
        }
    }
}

/// Everything the island knows. `current` picks what to show; it is a pure function so the rules are unit-tested.
public struct IslandModel: Equatable, Sendable {
    public enum Answer: Equatable, Sendable { case none, streaming, ready(String) }

    public var callOffer: String?
    public var notesSince: Date?
    public var answer: Answer = .none
    public var clickToDoReading = false
    public var notice: IslandNotice?
    /// Ask Capy is on screen, so the island has nothing to add about the answer.
    public var askVisible = false

    public init() {}

    public var current: IslandActivity? {
        if let callOffer { return .callOffer(app: callOffer) }
        if clickToDoReading { return .clickToDo }
        if !askVisible {
            switch answer {
            case .ready(let preview): return .answerReady(preview: preview)
            case .streaming: return .answering
            case .none: break
            }
        }
        if let notice { return .notice(notice) }
        if let notesSince { return .notes(since: notesSince) }
        return nil
    }

    /// One line for the peek: markdown marks and extra space removed, cut at a word near `limit` characters.
    public static func preview(_ text: String, limit: Int = 90) -> String {
        let firstLine = text.split(whereSeparator: \.isNewline)
            .map { $0.trimmingCharacters(in: .whitespaces) }
            .first { !$0.isEmpty && !$0.allSatisfy { "#*-_>`|=".contains($0) } } ?? ""
        var line = firstLine.replacingOccurrences(of: #"^(#+|[-*>]|\d+[.)])\s+"#, with: "", options: .regularExpression)
        line = line.replacingOccurrences(of: #"[*_`]+"#, with: "", options: .regularExpression)
        line = line.replacingOccurrences(of: #"\[(\d+|#\d+)\]"#, with: "", options: .regularExpression)
        line = line.replacingOccurrences(of: #"\s+"#, with: " ", options: .regularExpression)
            .trimmingCharacters(in: .whitespaces)
        line = String(line.unicodeScalars.filter { !CharacterSet.controlCharacters.contains($0) })
        guard line.count > limit else { return line }
        let cut = line.prefix(limit)
        let end = cut.lastIndex(of: " ").map { cut[..<$0] } ?? cut
        return end.trimmingCharacters(in: CharacterSet(charactersIn: " ,;:.")) + "…"
    }

    /// "4:07", or "1:02:09" after an hour, for the notes clock.
    public static func elapsed(_ seconds: TimeInterval) -> String {
        let total = max(0, Int(seconds))
        let h = total / 3600, m = (total % 3600) / 60, s = total % 60
        return h > 0 ? String(format: "%d:%02d:%02d", h, m, s) : String(format: "%d:%02d", m, s)
    }
}

/// Where the island goes. On a display with a camera housing the island grows out of the notch; elsewhere it is a pill
/// under the menu bar. Coordinates are AppKit screen points (origin bottom left).
public struct IslandGeometry: Equatable, Sendable {
    public enum Mode: Equatable, Sendable { case notch, pill }

    public static let pillGap: CGFloat = 8
    public static let pillHeight: CGFloat = 34
    public static let expandedWidth: CGFloat = 400

    public let mode: Mode
    /// The notch itself in notch mode; in pill mode, a zero-height spot at the top centre of the visible area.
    public let notch: CGRect

    public init(mode: Mode, notch: CGRect) {
        self.mode = mode
        self.notch = notch
    }

    /// `safeTop` is NSScreen.safeAreaInsets.top; `leftWidth` and `rightWidth` are the widths of
    /// auxiliaryTopLeftArea and auxiliaryTopRightArea (the menu bar on each side of the notch).
    public static func make(frame: CGRect, visibleFrame: CGRect, safeTop: CGFloat,
                            leftWidth: CGFloat?, rightWidth: CGFloat?) -> IslandGeometry {
        if safeTop > 0, let leftWidth, let rightWidth {
            let width = frame.width - leftWidth - rightWidth
            if width > 40 && width < frame.width / 2 {
                return IslandGeometry(mode: .notch, notch: CGRect(x: frame.minX + leftWidth, y: frame.maxY - safeTop,
                                                                  width: width, height: safeTop))
            }
        }
        return IslandGeometry(mode: .pill, notch: CGRect(x: visibleFrame.midX, y: visibleFrame.maxY, width: 0, height: 0))
    }

    /// The idle island: exactly the notch (invisible against it). Nothing in pill mode.
    public var idle: CGRect? { mode == .notch ? notch : nil }

    /// Beside the notch: `ear` points of room on each side. In pill mode, a pill `ear * 2` wide (the content's width).
    public func compact(ear: CGFloat) -> CGRect {
        switch mode {
        case .notch:
            return CGRect(x: notch.minX - ear, y: notch.minY, width: notch.width + ear * 2, height: notch.height)
        case .pill:
            let width = ear * 2
            return CGRect(x: notch.midX - width / 2, y: notch.maxY - Self.pillGap - Self.pillHeight,
                          width: width, height: Self.pillHeight)
        }
    }

    /// Open below the notch with `content` points of room under it (in pill mode, the whole height).
    public func expanded(content: CGFloat, width: CGFloat = expandedWidth) -> CGRect {
        switch mode {
        case .notch:
            let w = max(width, notch.width + 80)
            let h = notch.height + content
            return CGRect(x: notch.midX - w / 2, y: notch.maxY - h, width: w, height: h)
        case .pill:
            return CGRect(x: notch.midX - width / 2, y: notch.maxY - Self.pillGap - content, width: width, height: content)
        }
    }

    /// The top band of an island frame that the notch hides (content goes below it), zero in pill mode.
    public var band: CGFloat { mode == .notch ? notch.height : 0 }
}
