import ActivityKit
import ExpoWidgets
import Foundation
import UIKit
import os

/// Where the app reports the Live Activity it shows. JavaScript sets it after
/// each sync; it is kept for launches in the background, where JavaScript has
/// no session.
struct ActivityRelayConfig: Codable, Equatable {
  let deviceId: String
  /// The server's API, e.g. `https://curia.example/api/v1`.
  let apiBaseUrl: String
  let proxyUrl: String
  let serverKey: String
  let environment: String
}

/// Reports the Live Activity this device shows to its server: the activity's
/// push token goes to the push proxy, which seals it into an opaque handle,
/// and the handle goes to the server, authenticated with the device's activity
/// key. With no activity shown, it reports none.
///
/// It runs from app launch on: when the server starts an activity while the
/// app is closed (push-to-start), iOS launches the app in the background with
/// the new activity's token, and this reports it before iOS suspends the app.
@available(iOS 16.2, *)
@MainActor
final class OpenCuriaActivityRelay {
  static let shared = OpenCuriaActivityRelay()

  private static let configKey = "OpenCuriaActivityRelay"
  private let log = os.Logger(subsystem: "dev.opencuria.push", category: "activity-relay")
  private let session: URLSession = {
    let configuration = URLSessionConfiguration.ephemeral
    configuration.timeoutIntervalForRequest = 10
    configuration.timeoutIntervalForResource = 20
    return URLSession(configuration: configuration)
  }()
  private var started = false
  private var tracked: [String: Task<Void, Never>] = [:]
  private var syncing: Task<Void, Never>?
  private var syncAgain = false
  /// The handle last reported, and where to; reported again only on change.
  private var reported: (relay: ActivityRelayConfig, handle: String)?
  /// Handles the proxy sealed, by proxy, server key, environment and token.
  private var handles: [String: String] = [:]

  private var config: ActivityRelayConfig? {
    get {
      UserDefaults.standard.data(forKey: Self.configKey)
        .flatMap { try? JSONDecoder().decode(ActivityRelayConfig.self, from: $0) }
    }
    set {
      if let newValue, let data = try? JSONEncoder().encode(newValue) {
        UserDefaults.standard.set(data, forKey: Self.configKey)
      } else {
        UserDefaults.standard.removeObject(forKey: Self.configKey)
      }
    }
  }

  /// Follows the app's activities and their tokens and reports the current
  /// one. Called at launch, before JavaScript runs, and after each sync.
  func start() {
    if !started {
      started = true
      Task { [weak self] in
        for await activity in Activity<LiveActivityAttributes>.activityUpdates {
          self?.track(activity)
        }
      }
    }
    // Also the activities the app started itself since.
    for activity in Self.shownActivities() {
      track(activity)
    }
    requestSync()
  }

  /// The activities on screen, in ActivityKit's order (the app keeps the
  /// last); ended ones may still be listed for a while.
  private static func shownActivities() -> [Activity<LiveActivityAttributes>] {
    Activity<LiveActivityAttributes>.activities.filter {
      $0.activityState == .active || $0.activityState == .stale
    }
  }

  /// Reports to this server from now on; nil stops reporting (sign-out).
  func configure(_ relay: ActivityRelayConfig?) {
    config = relay
    reported = nil
    start()
  }

  private func track(_ activity: Activity<LiveActivityAttributes>) {
    guard tracked[activity.id] == nil else { return }
    let tokens = Task { [weak self] in
      for await _ in activity.pushTokenUpdates {
        self?.requestSync()
      }
    }
    tracked[activity.id] = Task { [weak self] in
      for await state in activity.activityStateUpdates {
        self?.requestSync()
        if state == .ended || state == .dismissed { break }
      }
      tokens.cancel()
      self?.tracked[activity.id] = nil
    }
    requestSync()
  }

  /// Reports the current state once; changes meanwhile report again after.
  private func requestSync() {
    syncAgain = true
    guard syncing == nil else { return }
    syncing = Task { [weak self] in
      while let self, self.syncAgain {
        self.syncAgain = false
        await self.sync()
      }
      self?.syncing = nil
    }
  }

  private func sync() async {
    guard let relay = config else { return }
    // The newest activity, as the app keeps it (controller.ts).
    let shown = Self.shownActivities().last
    // Read here too: an observer attached after iOS handed over the token of
    // an activity it just started never sees that token.
    let token = shown?.pushToken.map { $0.map { String(format: "%02x", $0) }.joined() }
    // A new activity's token follows through pushTokenUpdates.
    if shown != nil, token == nil { return }
    let time = BackgroundTime()
    defer { time.end() }
    do {
      var handle = ""
      if let token { handle = try await self.handle(for: token, relay: relay) }
      if let reported, reported.relay == relay, reported.handle == handle { return }
      try await report(handle, relay: relay)
      reported = (relay, handle)
    } catch {
      let reason = Self.reason(error)
      log.error("Live Activity not reported: \(reason, privacy: .public)")
    }
  }

  /// What went wrong, without URLs, tokens or handles.
  nonisolated private static func reason(_ error: Error) -> String {
    if let error = error as? RelayError { return error.description }
    if let error = error as? URLError { return "URLError \(error.code.rawValue)" }
    return String(describing: type(of: error))
  }

  /// The proxy's handle for an activity token, bound to the server's key.
  private func handle(for token: String, relay: ActivityRelayConfig) async throws -> String {
    let cacheKey = [relay.proxyUrl, relay.serverKey, relay.environment, token].joined(separator: " ")
    if let cached = handles[cacheKey] { return cached }
    guard var proxy = URLComponents(string: relay.proxyUrl) else { throw RelayError.invalidUrl }
    proxy.path = "/v1/registrations"
    proxy.query = nil
    let body = [
      "platform": "ios",
      "app_id": Bundle.main.bundleIdentifier ?? "",
      "environment": relay.environment,
      "kind": "activity",
      "token": token,
      "server_key": relay.serverKey,
    ]
    let data = try await send("POST", to: proxy.url, body: body, authorization: nil, expect: 201)
    guard
      let answer = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
      let handle = answer["handle"] as? String,
      !handle.isEmpty,
      handle.utf8.count <= 8192,
      handle.unicodeScalars.allSatisfy({ CharacterSet.base64url.contains($0) })
    else { throw RelayError.invalidAnswer }
    handles[cacheKey] = handle
    return handle
  }

  /// Tells the server which activity the device shows; "" for none.
  private func report(_ handle: String, relay: ActivityRelayConfig) async throws {
    guard UUID(uuidString: relay.deviceId) != nil,
      let key = OpenCuriaPushKeys.activityKey(for: relay.deviceId.lowercased())
    else { throw RelayError.noActivityKey }
    let url = URL(string: "\(relay.apiBaseUrl)/notifications/devices/\(relay.deviceId)/activity/")
    _ = try await send(
      "PUT", to: url, body: ["push_handle": handle],
      authorization: "Bearer \(OpenCuriaPushModule.base64url(key))", expect: 204)
  }

  private func send(
    _ method: String, to url: URL?, body: [String: String], authorization: String?,
    expect status: Int
  ) async throws -> Data {
    guard let url, url.scheme == "https" || url.scheme == "http" else {
      throw RelayError.invalidUrl
    }
    var request = URLRequest(url: url)
    request.httpMethod = method
    request.httpBody = try JSONSerialization.data(withJSONObject: body)
    request.setValue("application/json", forHTTPHeaderField: "Content-Type")
    if let authorization { request.setValue(authorization, forHTTPHeaderField: "Authorization") }
    let (data, response) = try await session.data(for: request)
    let answered = (response as? HTTPURLResponse)?.statusCode ?? 0
    guard answered == status else { throw RelayError.status(answered) }
    return data
  }
}

enum RelayError: Error, CustomStringConvertible {
  case invalidUrl
  case invalidAnswer
  case noActivityKey
  case status(Int)

  var description: String {
    switch self {
    case .invalidUrl: return "invalid URL"
    case .invalidAnswer: return "unexpected push proxy answer"
    case .noActivityKey: return "no activity key for this device"
    case .status(let code): return "HTTP \(code)"
    }
  }
}

/// Background time for one report, so that iOS does not suspend the app
/// mid-request; given back when done or when it runs out.
@MainActor
private final class BackgroundTime {
  private var id = UIBackgroundTaskIdentifier.invalid

  init() {
    id = UIApplication.shared.beginBackgroundTask(withName: "OpenCuriaActivityRelay") {
      [weak self] in self?.end()
    }
  }

  func end() {
    guard id != .invalid else { return }
    UIApplication.shared.endBackgroundTask(id)
    id = .invalid
  }
}

extension CharacterSet {
  /// Unpadded base64url, the alphabet of proxy handles.
  fileprivate static let base64url = CharacterSet(
    charactersIn: "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_")
}
