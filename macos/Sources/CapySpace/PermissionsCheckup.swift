import AppKit
import ApplicationServices
import AVFoundation
import CapyCore
import CoreGraphics
import CoreServices
import Speech
import SwiftUI
import UserNotifications

/// Reads and requests each Mac permission Capy uses. Screen Recording, Accessibility and Input Monitoring can't say
/// "never asked" on their own, so the app remembers when it asked (a first request shows the system prompt; later
/// ones only open System Settings).
@MainActor
enum PermissionProbe {
    private static func askedKey(_ permission: MacPermission) -> String { "PermissionRequested." + permission.rawValue }
    private static func asked(_ permission: MacPermission) -> Bool { UserDefaults.standard.bool(forKey: askedKey(permission)) }
    private static func markAsked(_ permission: MacPermission) { UserDefaults.standard.set(true, forKey: askedKey(permission)) }

    /// Browsers Capy asks (Apple events) for the current page, so it can skip private windows and excluded sites.
    static let browsers: [(id: String, name: String)] = [
        ("com.apple.Safari", "Safari"), ("com.google.Chrome", "Chrome"), ("company.thebrowser.Browser", "Arc"),
        ("com.microsoft.edgemac", "Edge"), ("com.brave.Browser", "Brave"),
    ]

    static func state(_ permission: MacPermission) async -> PermissionState {
        switch permission {
        case .screenRecording:
            return CGPreflightScreenCaptureAccess() ? .allowed : (asked(permission) ? .denied : .notAsked)
        case .accessibility:
            return AXIsProcessTrusted() ? .allowed : (asked(permission) ? .denied : .notAsked)
        case .inputMonitoring:
            return CGPreflightListenEventAccess() ? .allowed : (asked(permission) ? .denied : .notAsked)
        case .microphone:
            switch AVCaptureDevice.authorizationStatus(for: .audio) {
            case .authorized: return .allowed
            case .notDetermined: return .notAsked
            default: return .denied
            }
        case .speechRecognition:
            switch SFSpeechRecognizer.authorizationStatus() {
            case .authorized: return .allowed
            case .notDetermined: return .notAsked
            default: return .denied
            }
        case .notifications:
            let settings = await UNUserNotificationCenter.current().notificationSettings()
            switch settings.authorizationStatus {
            case .authorized, .provisional: return .allowed
            case .notDetermined: return .notAsked
            default: return .denied
            }
        case .automation:
            let running = Set(NSWorkspace.shared.runningApplications.compactMap(\.bundleIdentifier))
            let targets = browsers.filter { running.contains($0.id) }
            guard !targets.isEmpty else { return .unknown }
            let results = await Task.detached(priority: .utility) {
                targets.map { ($0.name, automationStatus($0.id, ask: false)) }
            }.value
            let allowed = results.filter { $0.1 == .allowed }.map(\.0)
            let notAsked = results.filter { $0.1 == .notAsked }.map(\.0)
            if allowed.count == results.count { return .allowed }
            if notAsked.count == results.count { return .notAsked }
            if allowed.isEmpty { return .denied }
            return .partial("Allowed for " + allowed.joined(separator: ", "))
        }
    }

    /// Shows the system prompt when macOS still can; otherwise opens the right pane of System Settings.
    static func request(_ permission: MacPermission, current: PermissionState) async {
        guard current.canPrompt else { openSettings(permission); return }
        markAsked(permission)
        switch permission {
        case .screenRecording:
            if !CGRequestScreenCaptureAccess() { openSettings(permission) }
        case .accessibility:
            let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
            _ = AXIsProcessTrustedWithOptions(options)
            if AppControlPermission.addedByHand { openSettings(permission) }  // macOS no longer shows a prompt
        case .inputMonitoring:
            if !CGRequestListenEventAccess() { openSettings(permission) }
        case .microphone:
            _ = await AVCaptureDevice.requestAccess(for: .audio)
        case .speechRecognition:
            await withCheckedContinuation { (done: CheckedContinuation<Void, Never>) in
                SFSpeechRecognizer.requestAuthorization { _ in done.resume() }
            }
        case .notifications:
            _ = try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert])
        case .automation:
            let running = Set(NSWorkspace.shared.runningApplications.compactMap(\.bundleIdentifier))
            let targets = browsers.filter { running.contains($0.id) }.map(\.id)
            await Task.detached(priority: .userInitiated) {
                for id in targets where automationStatus(id, ask: false) == .notAsked {
                    _ = automationStatus(id, ask: true)
                }
            }.value
        }
    }

    static func openSettings(_ permission: MacPermission) {
        let id = Bundle.main.bundleIdentifier ?? "io.github.bschmidy10.capyspace"
        if let url = permission.settingsURL(bundleIdentifier: id) { NSWorkspace.shared.open(url) }
    }

    /// Whether this app may send Apple events to a running app. May block while macOS shows its prompt, so it runs
    /// off the main thread.
    nonisolated static func automationStatus(_ bundleIdentifier: String, ask: Bool) -> PermissionState {
        var target = AEAddressDesc()
        let length = bundleIdentifier.utf8.count
        let created = bundleIdentifier.withCString { pointer in
            AECreateDesc(DescType(typeApplicationBundleID), pointer, length, &target)
        }
        guard Int(created) == Int(noErr) else { return .unknown }
        defer { AEDisposeDesc(&target) }
        let status = Int(AEDeterminePermissionToAutomateTarget(&target, AEEventClass(typeWildCard),
                                                               AEEventID(typeWildCard), ask))
        switch status {
        case Int(noErr): return .allowed
        case Int(errAEEventWouldRequireUserConsent): return .notAsked
        case Int(errAEEventNotPermitted): return .denied
        default: return .unknown
        }
    }
}

@MainActor
final class PermissionsModel: ObservableObject {
    struct Row: Identifiable {
        let permission: MacPermission
        var state: PermissionState
        var id: String { permission.rawValue }
    }

    @Published var rows: [Row] = MacPermission.allCases.map { Row(permission: $0, state: .unknown) }
    @Published var checked = false
    /// Opened by itself on first launch: closing it opens Ask Capy.
    @Published var firstRun = false
    var restartService: (() -> Void)?

    var summary: String {
        checked ? rows.map { ($0.permission, $0.state) }.checkupSummary : "Checking…"
    }

    var allowed: Set<MacPermission> { Set(rows.filter { $0.state.isAllowed }.map(\.permission)) }

    func refresh() async {
        var updated: [Row] = []
        for row in rows {
            updated.append(Row(permission: row.permission, state: await PermissionProbe.state(row.permission)))
        }
        rows = updated
        checked = true
    }

    func act(on row: Row) {
        Task {
            await PermissionProbe.request(row.permission, current: row.state)
            await refresh()
        }
    }
}

private struct PermissionsView: View {
    @ObservedObject var model: PermissionsModel

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .top, spacing: 12) {
                Image(systemName: "checkmark.shield")
                    .font(.system(size: 28, weight: .regular))
                    .foregroundStyle(Color.accentColor)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 3) {
                    Text("Permissions checkup").font(.title2.weight(.semibold))
                    Text(model.summary).foregroundStyle(.secondary)
                }
            }
            VStack(spacing: 0) {
                ForEach(model.rows) { row in
                    PermissionRow(row: row) { model.act(on: row) }
                    if row.id != model.rows.last?.id { Divider() }
                }
            }
            .padding(.horizontal, 12)
            .background(RoundedRectangle(cornerRadius: 10).fill(Color(nsColor: .controlBackgroundColor)))
            .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(Color(nsColor: .separatorColor)))
            Text("Only Screen Recording is needed for screen history. The others turn on optional features, and you can change any of them later. After allowing Screen Recording or \(MacPermission.accessibility.title), restart Capy’s service so it takes effect.")
                .font(.callout)
                .foregroundStyle(.secondary)
                .fixedSize(horizontal: false, vertical: true)
            HStack {
                Button("Restart Capy’s Service") { model.restartService?() }
                Spacer()
                Button(model.firstRun ? "Continue to Ask Capy" : "Done") { NSApp.keyWindow?.performClose(nil) }
                    .keyboardShortcut(.defaultAction)
            }
        }
        .padding(20)
        .frame(width: 560)
    }
}

private struct PermissionRow: View {
    let row: PermissionsModel.Row
    let action: () -> Void

    private var color: Color {
        switch row.state {
        case .allowed: .green
        case .partial: .orange
        case .denied: row.permission.isEssential ? .red : .orange
        case .notAsked, .unknown: .secondary
        }
    }

    private var buttonTitle: String {
        row.state.canPrompt ? "Allow…" : "Open Settings"
    }

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: row.permission.symbol)
                .frame(width: 22)
                .foregroundStyle(.secondary)
                .accessibilityHidden(true)
            VStack(alignment: .leading, spacing: 2) {
                Text(row.permission.title).fontWeight(.medium)
                Text(row.permission.purpose).font(.callout).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            Spacer(minLength: 8)
            Label(row.state.label, systemImage: row.state.isAllowed ? "checkmark.circle.fill" : "circle.dashed")
                .labelStyle(.titleAndIcon)
                .font(.callout)
                .foregroundStyle(color)
                .lineLimit(2)
                .frame(maxWidth: 150, alignment: .trailing)
            Button(buttonTitle, action: action)
                .opacity(row.state.isAllowed ? 0 : 1)
                .disabled(row.state.isAllowed)
                .accessibilityHidden(row.state.isAllowed)
                .help(row.state.canPrompt ? "Ask macOS for this permission" : "Open this pane in System Settings")
        }
        .padding(.vertical, 10)
        .accessibilityElement(children: .combine)
    }
}

/// The checkup window: every permission with its state and a button to fix it. It rechecks every two seconds while
/// open, so a switch flipped in System Settings shows up here.
@MainActor
final class PermissionsCheckup: NSObject, NSWindowDelegate {
    private let model = PermissionsModel()
    private var window: NSWindow?
    private var timer: Timer?
    private var allowedAtOpen: Set<MacPermission>?
    /// First launch only: the window closed, and whether a permission was allowed that the service must restart for.
    var onFirstRunClosed: ((Bool) -> Void)?

    /// The first-launch window is up; closing it opens Ask Capy.
    var isFirstRunOpen: Bool { model.firstRun && window?.isVisible == true }

    var restartService: (() -> Void)? {
        get { model.restartService }
        set { model.restartService = newValue }
    }

    func show(firstRun: Bool = false) {
        model.firstRun = firstRun
        allowedAtOpen = nil
        if window == nil {
            let hosting = NSHostingController(rootView: PermissionsView(model: model))
            let window = NSWindow(contentViewController: hosting)
            window.title = "Capy Space Permissions"
            window.styleMask = [.titled, .closable]
            window.isReleasedWhenClosed = false
            window.delegate = self
            window.center()
            self.window = window
        }
        NSApp.activate(ignoringOtherApps: true)
        window?.makeKeyAndOrderFront(nil)
        Task {
            await model.refresh()
            if allowedAtOpen == nil { allowedAtOpen = model.allowed }
        }
        timer?.invalidate()
        timer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated {
                guard let self, self.window?.isVisible == true else { return }
                Task { await self.model.refresh() }
            }
        }
    }

    /// The summary line, without opening the window (for the first-run notice).
    func currentSummary() async -> (summary: String, allAllowed: Bool) {
        await model.refresh()
        return (model.summary, model.rows.allSatisfy { $0.state.isAllowed })
    }

    func windowWillClose(_ notification: Notification) {
        timer?.invalidate()
        timer = nil
        guard model.firstRun else { return }
        model.firstRun = false
        let restart = allowedAtOpen.map { MacPermission.needsServiceRestart(before: $0, after: model.allowed) } ?? false
        onFirstRunClosed?(restart)
    }
}
