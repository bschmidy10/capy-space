import Foundation
import Security

/// The 256-bit key that encrypts Capy's history, held in the login Keychain by this app and handed to the server on
/// its standard input when it starts (platform_macos.accept_handed_key).
///
/// Why the app holds it: an item's access list trusts the program that created it. When the server's Python created
/// the key (data-key-v1), any script run with that same Python could read it without a prompt. data-key-v2 is created
/// by this app, so only Capy Space.app reads it silently; anything else gets a Keychain prompt. An existing v1 key is
/// copied to v2 once (macOS may ask to allow that once), then v1 is deleted.
enum DataKey {
    static let service = "Capy Space"
    static let legacyAccount = "data-key-v1"
    static let account = "data-key-v2"

    /// The key, creating or migrating it as needed. Nil if the Keychain refused (the server then reads v1 itself, as
    /// before, or reports that it needs the app).
    static func load() -> Data? {
        if let key = read(account) { return key.count == 32 ? key : nil }
        let legacy = read(legacyAccount)
        if let legacy, legacy.count != 32 { return nil }
        if legacy == nil && exists(legacyAccount) { return nil }  // there, but we weren't allowed to read it
        let key = legacy ?? randomKey()
        guard let key, add(key) else { return nil }
        if legacy != nil { delete(legacyAccount) }  // only after v2 holds the same bytes
        return key
    }

    private static func query(_ account: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: account]
    }

    private static func read(_ account: String) -> Data? {
        var q = query(account)
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: AnyObject?
        guard SecItemCopyMatching(q as CFDictionary, &result) == errSecSuccess else { return nil }
        return result as? Data
    }

    /// Whether the item exists, without asking for its secret (attributes need no approval).
    private static func exists(_ account: String) -> Bool {
        var q = query(account)
        q[kSecReturnAttributes as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var result: AnyObject?
        return SecItemCopyMatching(q as CFDictionary, &result) == errSecSuccess
    }

    private static func add(_ key: Data) -> Bool {
        var q = query(account)
        q[kSecValueData as String] = key
        q[kSecAttrLabel as String] = "Capy Space data key"
        q[kSecAttrAccessible as String] = kSecAttrAccessibleWhenUnlockedThisDeviceOnly
        let status = SecItemAdd(q as CFDictionary, nil)
        return status == errSecSuccess || (status == errSecDuplicateItem && read(account) == key)
    }

    private static func delete(_ account: String) {
        SecItemDelete(query(account) as CFDictionary)
    }

    private static func randomKey() -> Data? {
        var bytes = [UInt8](repeating: 0, count: 32)
        guard SecRandomCopyBytes(kSecRandomDefault, bytes.count, &bytes) == errSecSuccess else { return nil }
        return Data(bytes)
    }
}
