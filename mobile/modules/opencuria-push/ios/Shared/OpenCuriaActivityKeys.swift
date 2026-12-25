// Shared by the app (OpenCuriaPush module) and the Live Activity widget
// extension; the config plugin copies this file into the extension. Keep it
// free of Expo and UIKit imports.

import Foundation
import os

/// Per-account RFC 8291 keys that only Live Activity pushes are sealed for.
///
/// iOS draws Live Activities in a process whose sandbox keeps the keychain from
/// it (`errSecNotAvailable`) but lets it read the app group's files, not write
/// them. So these keys are files there, and those of notifications stay in the
/// keychain. Both are readable after the first unlock and stay out of backups.
/// The simulator does not enforce that sandbox: there the keychain works too.
public enum OpenCuriaActivityKeys {
  /// One file per account.
  private static var directory: URL? {
    OpenCuriaPushKeys.accessGroup
      .flatMap {
        FileManager.default.containerURL(forSecurityApplicationGroupIdentifier: $0)
      }?
      .appendingPathComponent("Library/Application Support/LiveActivityKeys", isDirectory: true)
  }

  /// The receiver key and auth secret for `id`, created once by the app.
  public static func publicKeys(for id: String) throws -> (publicKey: Data, authSecret: Data) {
    guard var directory else { throw OpenCuriaPushKeys.KeyError.missingAppGroup }
    let file = directory.appendingPathComponent(id)
    do {
      let stored = try Data(contentsOf: file)
      if let entry = OpenCuriaPushKeys.Entry(stored: stored) { return entry.publicKeys }
    } catch CocoaError.fileReadNoSuchFile {
      // Any other failure must not replace the keys the server knows.
    }
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    var values = URLResourceValues()
    values.isExcludedFromBackup = true
    try directory.setResourceValues(values)
    let created = OpenCuriaPushKeys.Entry()
    try created.stored.write(
      to: file, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
    return created.publicKeys
  }

  /// Forget an account's keys, or all of them; its pushes can no longer be read.
  public static func delete(id: String? = nil) throws {
    guard let directory else { throw OpenCuriaPushKeys.KeyError.missingAppGroup }
    do {
      try FileManager.default.removeItem(
        at: id.map { directory.appendingPathComponent($0) } ?? directory)
    } catch CocoaError.fileNoSuchFile {
      // Never created.
    }
  }

  static func all() -> [OpenCuriaPushKeys.Entry] {
    guard let directory else { return [] }
    // Hidden files are those an atomic write has not put in place yet.
    let files = try? FileManager.default.contentsOfDirectory(
      at: directory, includingPropertiesForKeys: nil, options: .skipsHiddenFiles)
    return (files ?? []).compactMap { file in
      do {
        return OpenCuriaPushKeys.Entry(stored: try Data(contentsOf: file))
      } catch {
        let code = (error as NSError).code
        pushLog.error("Live Activity key unreadable: file error \(code, privacy: .public)")
        return nil
      }
    }
  }
}
