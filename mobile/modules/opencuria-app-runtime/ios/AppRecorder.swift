// Copyright OpenCuria contributors. AGPL-3.0-only.

import UIKit

/// Receives what a recording observes; the runtime's native module.
protocol AppRecorderListener: AnyObject {
  func appRecorder(touch event: [String: Any])
  func appRecorder(event: [String: Any])
  func appRecorderCoverDidChange()
}

/**
 What the app companion records of the open app (`useAppRecording` in
 JavaScript): the app's latest log lines, errors and requests, reported by
 its inspector script (`inspector/app-inspector.js`), and, while a recording
 observes the app, its touches with the control under the finger and frames
 of its windows. Coordinates are device pixels within the app's main window.
 Same behavior as Android's `AppRecorder`.
 */
final class AppRecorder {
  /// Whether a touch uses the app or only shows something in it.
  enum TouchMode: String {
    case use
    case point
  }

  /// What can lie over the app without being in its frames.
  enum Cover: String {
    case keyboard
    case system
  }

  static let shared = AppRecorder()

  private static let maxEvents = 300
  private static let maxMessage = 1000
  /// Longest side of a frame in pixels; enough to read text, small enough to upload.
  private static let maxFrameSide: CGFloat = 1280
  private static let jpegQuality: CGFloat = 0.72
  private static let moveInterval: TimeInterval = 0.1
  private static let thumbnail = CGSize(width: 72, height: 160)

  weak var listener: AppRecorderListener?
  private let lock = NSLock()
  private var events: [[String: Any]] = []
  private var observing: String?
  private var framesDirectory: URL?
  private var lastMove: TimeInterval = 0
  private let encoder = DispatchQueue(label: "opencuria.app-recorder", qos: .userInitiated)

  private static func now() -> Double {
    Date().timeIntervalSince1970 * 1000
  }

  // MARK: Events of the app

  /// An event of the app's inspector script (JSON); kept and, while observing, sent on.
  func report(_ json: String) {
    guard
      let data = json.data(using: .utf8),
      let source = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
      let kind = source["kind"] as? String, ["log", "error", "network"].contains(kind)
    else { return }
    var event: [String: Any] = [
      "t": (source["t"] as? NSNumber)?.doubleValue ?? Self.now(),
      "kind": kind
    ]
    if let level = source["level"] as? String, !level.isEmpty {
      event["level"] = level
    }
    if let message = source["message"] as? String, !message.isEmpty {
      event["message"] = String(message.prefix(Self.maxMessage))
    }
    if kind == "network" {
      event["method"] = String((source["method"] as? String ?? "GET").prefix(12))
      event["url"] = String((source["url"] as? String ?? "").prefix(500))
      if let status = source["status"] as? NSNumber {
        event["status"] = status.intValue
      }
      if let duration = source["durationMs"] as? NSNumber {
        event["durationMs"] = duration.doubleValue
      }
    }
    record(event)
  }

  /// A fatal JavaScript error the runtime caught.
  func reportFatal(_ message: String) {
    record([
      "t": Self.now(),
      "kind": "error",
      "level": "error",
      "message": "Fatal: \(message.prefix(Self.maxMessage))"
    ])
  }

  private func record(_ event: [String: Any]) {
    lock.lock()
    events.append(event)
    if events.count > Self.maxEvents {
      events.removeFirst(events.count - Self.maxEvents)
    }
    let observed = observing != nil
    lock.unlock()
    if observed {
      listener?.appRecorder(event: event)
    }
  }

  /// The kept events since `since` (epoch milliseconds).
  func recentEvents(since: Double) -> [[String: Any]] {
    lock.lock()
    defer { lock.unlock() }
    return events.filter { (($0["t"] as? Double) ?? 0) >= since }
  }

  /// A new app opened: earlier apps' events are not its own.
  func reset() {
    lock.lock()
    events.removeAll()
    observing = nil
    framesDirectory = nil
    lock.unlock()
  }

  // MARK: Observation

  /// Start observing for recording `id`; frames go to its own cache folder.
  func start(id: String) throws {
    guard AppLaunch.isValidId(id) else {
      throw AppLaunchError.invalid("Invalid recording.")
    }
    let caches = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
    let directory = caches
      .appendingPathComponent("opencuria-app-recordings", isDirectory: true)
      .appendingPathComponent(id, isDirectory: true)
      .appendingPathComponent("frames", isDirectory: true)
    try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
    lock.lock()
    observing = id
    framesDirectory = directory
    lock.unlock()
  }

  func stop() {
    lock.lock()
    observing = nil
    framesDirectory = nil
    lock.unlock()
  }

  var isObserving: Bool {
    lock.lock()
    defer { lock.unlock() }
    return observing != nil
  }

  /// Whether something covers the app changed; a frame can tell from now on.
  func coverChanged() {
    if isObserving {
      listener?.appRecorderCoverDidChange()
    }
  }

  /**
   A touch on the app (main thread) at a point of its main window, on a press
   with the control under the finger.
   */
  func touch(
    at point: CGPoint,
    phase: AppTouchObserver.Phase,
    mode: TouchMode,
    element: [String: Any]?,
    scale: CGFloat
  ) {
    let time = Date().timeIntervalSince1970
    if phase == .move {
      guard time - lastMove >= Self.moveInterval else { return }
      lastMove = time
    }
    var event: [String: Any] = [
      "t": time * 1000,
      "phase": phase.rawValue,
      "x": Double(point.x * scale),
      "y": Double(point.y * scale),
      "mode": mode.rawValue
    ]
    if let element {
      event["element"] = element
    }
    listener?.appRecorder(touch: event)
  }

  // MARK: Frames

  /**
   Capture the app's windows, back to front, as its main window `screen` shows
   them (main thread) as frame `index`: unchanged when it matches
   `previousFrameId`, else a JPEG in the recording's folder.
   */
  func capture(
    windows: [UIWindow],
    screen: UIWindow,
    background: UIColor,
    covers: [Cover],
    index: Int,
    previousFrameId: String?,
    completion: @escaping (Result<[String: Any], Error>) -> Void
  ) {
    lock.lock()
    let directory = framesDirectory
    lock.unlock()
    let bounds = screen.bounds
    guard let directory, bounds.width > 0, bounds.height > 0 else {
      completion(.failure(AppLaunchError.invalid("The app is not being recorded.")))
      return
    }
    let capturedAt = Self.now()
    let scale = min(screen.screen.scale, Self.maxFrameSide / max(bounds.width, bounds.height))
    let format = UIGraphicsImageRendererFormat()
    format.scale = scale
    format.opaque = true
    let image = UIGraphicsImageRenderer(bounds: bounds, format: format).image { context in
      background.setFill()
      context.fill(bounds)
      for window in windows {
        window.drawHierarchy(in: window.convert(window.bounds, to: screen), afterScreenUpdates: false)
      }
    }
    let width = Int((bounds.width * scale).rounded())
    let height = Int((bounds.height * scale).rounded())
    // Texts count too: a small label that changes barely moves the pixels.
    let texts = AppViewReader.visibleTexts(windows, screen: screen)
    let coveredBy = covers.map(\.rawValue)
    let frameId = "\(width)x\(height)-\(fingerprint(image))-\((texts + coveredBy).hashValue)"
    if frameId == previousFrameId {
      completion(.success(["unchanged": true, "capturedAt": capturedAt]))
      return
    }
    encoder.async {
      do {
        guard let data = image.jpegData(compressionQuality: Self.jpegQuality) else {
          throw AppLaunchError.invalid("The frame could not be encoded.")
        }
        let file = directory.appendingPathComponent(String(format: "%06d.jpg", index))
        try data.write(to: file, options: .atomic)
        completion(.success([
          "uri": file.absoluteString,
          "width": width,
          "height": height,
          "frameId": frameId,
          "capturedAt": capturedAt,
          "texts": texts,
          "coveredBy": coveredBy
        ]))
      } catch {
        completion(.failure(error))
      }
    }
  }

  /// Coarse pixels of a frame, so anti-aliasing noise counts as unchanged.
  private func fingerprint(_ image: UIImage) -> String {
    let format = UIGraphicsImageRendererFormat()
    format.scale = 1
    format.opaque = true
    let small = UIGraphicsImageRenderer(size: Self.thumbnail, format: format).image { _ in
      image.draw(in: CGRect(origin: .zero, size: Self.thumbnail))
    }
    guard
      let cgImage = small.cgImage,
      let data = cgImage.dataProvider?.data,
      let bytes = CFDataGetBytePtr(data)
    else { return "0" }
    var hash: UInt64 = 1_125_899_906_842_597
    for index in 0..<CFDataGetLength(data) {
      hash = hash &* 31 &+ UInt64(bytes[index] & 0xF8)
    }
    return String(hash, radix: 16)
  }
}
