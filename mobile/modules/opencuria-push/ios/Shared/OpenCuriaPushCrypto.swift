// Shared by the app (OpenCuriaPush module), its notification service extension
// and the Live Activity widget extension; the config plugin copies this file
// into both extensions. Keep it free of Expo and UIKit imports.

import CryptoKit
import Foundation
import Security
import os

let pushLog = os.Logger(subsystem: "dev.opencuria.push", category: "push")

/// Per-account RFC 8291 keys in the app group keychain.
///
/// The app creates them, the notification service extension reads them to
/// decrypt. They are readable after the first unlock (pushes arrive on a locked
/// phone) and never leave this device: no iCloud sync, no backup restore onto
/// another phone. iOS keeps the keychain from Live Activities, which have keys
/// of their own (`OpenCuriaActivityKeys`).
public enum OpenCuriaPushKeys {
  static let service = "dev.opencuria.push.keys"

  /// One receiver's key pair and auth secret.
  struct Entry {
    private static let version: UInt8 = 1

    let privateKey: P256.KeyAgreement.PrivateKey
    let authSecret: Data

    /// New random keys.
    init() {
      privateKey = P256.KeyAgreement.PrivateKey()
      authSecret = SymmetricKey(size: .bits128).withUnsafeBytes { Data($0) }
    }

    /// Reads `stored`; nil for anything else.
    init?(stored: Data) {
      let bytes = [UInt8](stored)
      guard bytes.count == 49, bytes[0] == Self.version,
        let privateKey = try? P256.KeyAgreement.PrivateKey(rawRepresentation: Data(bytes[1..<33]))
      else { return nil }
      self.privateKey = privateKey
      authSecret = Data(bytes[33..<49])
    }

    var stored: Data { Data([Self.version]) + privateKey.rawRepresentation + authSecret }

    /// What the server encrypts for: the 65-byte X9.63 point and the auth secret.
    var publicKeys: (publicKey: Data, authSecret: Data) {
      (privateKey.publicKey.x963Representation, authSecret)
    }
  }

  public enum KeyError: Error {
    case missingAppGroup
    case keychain(OSStatus)
  }

  /// expo-widgets writes the app group into every target's Info.plist.
  static var accessGroup: String? {
    Bundle.main.object(forInfoDictionaryKey: "ExpoWidgetsAppGroupIdentifier") as? String
  }

  private static func query(_ group: String) -> [String: Any] {
    [
      kSecClass as String: kSecClassGenericPassword,
      kSecAttrService as String: service,
      kSecAttrAccessGroup as String: group,
    ]
  }

  /// The receiver key (65-byte X9.63 point) and auth secret for `id`, created once.
  public static func publicKeys(for id: String) throws -> (publicKey: Data, authSecret: Data) {
    guard let group = accessGroup else { throw KeyError.missingAppGroup }
    if let entry = read(id: id, group: group) { return entry.publicKeys }
    let created = Entry()
    var item = query(group)
    item[kSecAttrAccount as String] = id
    item[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
    item[kSecAttrSynchronizable as String] = false
    item[kSecValueData as String] = created.stored
    let added = SecItemAdd(item as CFDictionary, nil)
    if added == errSecDuplicateItem, let entry = read(id: id, group: group) {
      return entry.publicKeys
    }
    guard added == errSecSuccess else { throw KeyError.keychain(added) }
    return created.publicKeys
  }

  /// The key the app reports the shown Live Activity to the server with.
  ///
  /// Derived from the private key, so the app finds it whenever it can read
  /// the keys, also when launched in the background; nil without keys.
  public static func activityKey(for id: String) -> Data? {
    guard let group = accessGroup, let entry = read(id: id, group: group) else { return nil }
    return activityKey(entry)
  }

  static func activityKey(_ entry: Entry) -> Data {
    HKDF<SHA256>.deriveKey(
      inputKeyMaterial: SymmetricKey(data: entry.privateKey.rawRepresentation),
      salt: entry.authSecret,
      info: Data("OpenCuria Live Activity key".utf8),
      outputByteCount: 32
    ).withUnsafeBytes { Data($0) }
  }

  /// Forget an account's keys, or all of them; pushes for it can no longer be read.
  public static func delete(id: String? = nil) throws {
    guard let group = accessGroup else { throw KeyError.missingAppGroup }
    var item = query(group)
    if let id { item[kSecAttrAccount as String] = id }
    let status = SecItemDelete(item as CFDictionary)
    guard status == errSecSuccess || status == errSecItemNotFound else {
      throw KeyError.keychain(status)
    }
  }

  static func all() -> [Entry] {
    guard let group = accessGroup else { return [] }
    var item = query(group)
    item[kSecMatchLimit as String] = kSecMatchLimitAll
    item[kSecReturnAttributes as String] = true
    item[kSecReturnData as String] = true
    var result: CFTypeRef?
    let status = SecItemCopyMatching(item as CFDictionary, &result)
    guard status == errSecSuccess, let rows = result as? [[String: Any]] else {
      if status != errSecItemNotFound {
        pushLog.error("Push keys unreadable: keychain status \(status, privacy: .public)")
      }
      return []
    }
    return rows.compactMap { ($0[kSecValueData as String] as? Data).flatMap(Entry.init(stored:)) }
  }

  private static func read(id: String, group: String) -> Entry? {
    var item = query(group)
    item[kSecAttrAccount as String] = id
    item[kSecMatchLimit as String] = kSecMatchLimitOne
    item[kSecReturnData as String] = true
    var result: CFTypeRef?
    guard SecItemCopyMatching(item as CFDictionary, &result) == errSecSuccess,
      let data = result as? Data
    else { return nil }
    return Entry(stored: data)
  }
}

/// Web Push message decryption (RFC 8291 with RFC 8188 aes128gcm).
public enum OpenCuriaPushCrypto {
  /// APNs payloads carry at most 4 KiB, so a larger body is never a real message.
  static let maxBody = 4096

  /// A decrypted notification as the backend wrote it.
  public struct Alert {
    public let title: String
    public let body: String
    public let thread: String
    public let data: [String: Any]
  }

  /// Decrypt what the server sealed for any of `keys`, one entry per account.
  static func decrypt(base64url value: String, with keys: [OpenCuriaPushKeys.Entry]) -> Data? {
    guard let body = base64url(value) else { return nil }
    for entry in keys {
      if let plaintext = decrypt(body, privateKey: entry.privateKey, authSecret: entry.authSecret) {
        return plaintext
      }
    }
    return nil
  }

  /// The notification in the push proxy's `enc` value.
  public static func alert(fromEncrypted value: String) -> Alert? {
    guard let plaintext = decrypt(base64url: value, with: OpenCuriaPushKeys.all()),
      let object = try? JSONSerialization.jsonObject(with: plaintext) as? [String: Any],
      let title = object["title"] as? String,
      let body = object["body"] as? String
    else { return nil }
    return Alert(
      title: title,
      body: body,
      thread: object["thread"] as? String ?? "",
      data: object["data"] as? [String: Any] ?? [:]
    )
  }

  /// One aes128gcm record from a P-256 sender; nil for anything malformed.
  static func decrypt(
    _ body: Data, privateKey: P256.KeyAgreement.PrivateKey, authSecret: Data
  ) -> Data? {
    let bytes = [UInt8](body)
    // Header: salt(16) record size(4) key length(1) sender key(65), then
    // at least the delimiter and the 16-byte tag.
    guard bytes.count >= 86 + 17, bytes.count <= maxBody, bytes[20] == 65, authSecret.count == 16
    else { return nil }
    let recordSize =
      UInt32(bytes[16]) << 24 | UInt32(bytes[17]) << 16 | UInt32(bytes[18]) << 8
      | UInt32(bytes[19])
    let salt = Data(bytes[0..<16])
    let senderKey = Data(bytes[21..<86])
    let ciphertext = Data(bytes[86...])
    guard recordSize >= 18, ciphertext.count <= Int(recordSize),
      let sender = try? P256.KeyAgreement.PublicKey(x963Representation: senderKey),
      let shared = try? privateKey.sharedSecretFromKeyAgreement(with: sender)
    else { return nil }
    let keyInfo =
      Data("WebPush: info".utf8) + Data([0]) + privateKey.publicKey.x963Representation
      + senderKey
    let ikm = shared.hkdfDerivedSymmetricKey(
      using: SHA256.self, salt: authSecret, sharedInfo: keyInfo, outputByteCount: 32)
    let key = HKDF<SHA256>.deriveKey(
      inputKeyMaterial: ikm, salt: salt, info: Data("Content-Encoding: aes128gcm".utf8) + Data([0]),
      outputByteCount: 16)
    let nonce = HKDF<SHA256>.deriveKey(
      inputKeyMaterial: ikm, salt: salt, info: Data("Content-Encoding: nonce".utf8) + Data([0]),
      outputByteCount: 12
    ).withUnsafeBytes { Data($0) }
    guard let gcmNonce = try? AES.GCM.Nonce(data: nonce),
      let box = try? AES.GCM.SealedBox(
        nonce: gcmNonce, ciphertext: ciphertext.prefix(ciphertext.count - 16),
        tag: ciphertext.suffix(16)),
      let record = try? AES.GCM.open(box, using: key)
    else { return nil }
    let padded = [UInt8](record)
    guard let end = padded.lastIndex(where: { $0 != 0 }), padded[end] == 2 else { return nil }
    return Data(padded[0..<end])
  }

  static func base64url(_ data: Data) -> String {
    data.base64EncodedString()
      .replacingOccurrences(of: "+", with: "-")
      .replacingOccurrences(of: "/", with: "_")
      .replacingOccurrences(of: "=", with: "")
  }

  static func base64url(_ value: String) -> Data? {
    guard !value.isEmpty,
      value.utf8.allSatisfy({ byte in
        (byte >= 0x30 && byte <= 0x39) || (byte >= 0x41 && byte <= 0x5A)
          || (byte >= 0x61 && byte <= 0x7A) || byte == 0x2D || byte == 0x5F
      })
    else { return nil }
    var base64 = value.replacingOccurrences(of: "-", with: "+")
      .replacingOccurrences(of: "_", with: "/")
    base64 += String(repeating: "=", count: (4 - base64.count % 4) % 4)
    return Data(base64Encoded: base64)
  }
}
