import Foundation
import UIKit
import os

/// Where the app reports the Live Activity of one account's organization.
/// Kept across launches: iOS launches the app in the background, where
/// JavaScript has no session.
struct ActivityReportDestination: Codable, Equatable {
  let deviceId: String
  /// The server's API, e.g. `https://curia.example/api/v1`.
  let apiBaseUrl: String
  let proxyUrl: String
  let serverKey: String
  let environment: String
}

/// The Live Activity on screen, as its account's server gets to know it.
struct ShownActivity: Equatable {
  /// The registration whose runs it shows.
  let deviceId: String
  let token: Data
  let startedAt: Date
}

/// A Live Activity the user swiped away.
struct DismissedActivity: Equatable {
  let deviceId: String
  let startedAt: Date
}

/// Reports the Live Activity on screen to the user's servers: its push token
/// goes to the push proxy, which seals it into an opaque handle, and the
/// handle goes to the server, authenticated with the device's activity key.
///
/// The activity belongs to the account whose runs it shows. Every other
/// account's server learns that it has none, so that two never push to one.
@MainActor
final class LiveActivityReporter {
  private struct Report: Equatable {
    var destination: ActivityReportDestination
    /// Counts the app's registrations: what the server answers to a report
    /// from before one says nothing about the device it knows now.
    var registration = 0
    var screen = Screen.empty

    var isShown: Bool {
      if case .shows = screen { return true }
      return false
    }
  }

  /// What one account's server gets to know.
  private enum Screen: Equatable {
    case empty
    case shows(ShownActivity)
    case dismissed(DismissedActivity)
  }

  private static let destinationsKey = "OpenCuriaActivityDestinations"
  /// The one destination of earlier versions.
  private static let earlierKey = "OpenCuriaActivityRelay"
  /// Waits before another attempt; iOS grants about 30 seconds in the background.
  private static let retries: [Duration] = [.seconds(2), .seconds(6)]
  private static let patience: Duration = .seconds(3)
  /// The server's own refusal. A proxy in front of it, for example a VPN's
  /// sign-in page, may answer 403 too and knows nothing about the device.
  private static let unknownDeviceCode = "authentication_error"

  private let log = os.Logger(subsystem: "dev.opencuria.push", category: "live-activity")
  private let store: UserDefaults
  private let session: URLSession
  /// What `destinations` read from the store; nil while nothing is there.
  private var loaded: [String: ActivityReportDestination]?
  private var registrations: [String: Int] = [:]
  private var wanted: [String: Report] = [:]
  private var delivered: [String: Report] = [:]
  private var sending: Task<Void, Never>?
  /// The wait before another attempt; a new report ends it.
  private var pause: Task<Void, Never>?
  private var hasNews = false
  /// Handles the proxy sealed, by destination and token.
  private var handles: [String: String] = [:]
  /// Called when a server no longer knows this device, which is forgotten then.
  var onForgotten: (() -> Void)?

  init(store: UserDefaults = .standard, session: URLSession? = nil) {
    self.store = store
    let configuration = URLSessionConfiguration.ephemeral
    configuration.timeoutIntervalForRequest = 8
    configuration.timeoutIntervalForResource = 15
    self.session = session ?? URLSession(configuration: configuration)
  }

  /// By device ID, like the reports; stored for later launches.
  private var destinations: [String: ActivityReportDestination] {
    get {
      if loaded == nil { loaded = Self.stored(in: store) }
      return loaded ?? [:]
    }
    set {
      loaded = newValue
      store.set(try? JSONEncoder().encode(newValue), forKey: Self.destinationsKey)
      store.removeObject(forKey: Self.earlierKey)
    }
  }

  private static func stored(in store: UserDefaults) -> [String: ActivityReportDestination]? {
    let decoder = JSONDecoder()
    if let data = store.data(forKey: destinationsKey) {
      return (try? decoder.decode([String: ActivityReportDestination].self, from: data)) ?? [:]
    }
    guard let data = store.data(forKey: earlierKey) else { return nil }
    let destination = try? decoder.decode(ActivityReportDestination.self, from: data)
    return destination.map { [$0.deviceId: $0] } ?? [:]
  }

  /// Whether it can tell who is signed in. Not before the first account, and
  /// not on a restarted phone until its first unlock, when nothing stored can
  /// be read: iOS may launch the app there for an activity a server started.
  var knowsAccounts: Bool {
    _ = destinations
    return loaded != nil
  }

  /// Whether a registration is signed in with Live Activities on.
  func knows(_ deviceId: String) -> Bool { destinations[deviceId] != nil }

  /// The app registered: the next report goes out at once even if it equals
  /// the last one, as the server may have forgotten the activity.
  func add(_ destination: ActivityReportDestination) {
    destinations[destination.deviceId] = destination
    registrations[destination.deviceId, default: 0] += 1
  }

  func remove(deviceId: String) {
    destinations[deviceId] = nil
    wanted[deviceId] = nil
    delivered[deviceId] = nil
  }

  func removeAll() {
    destinations = [:]
    wanted = [:]
    delivered = [:]
  }

  /// Delivers the next report even if it equals the last one.
  func repeatReports() {
    delivered = [:]
  }

  /// Tells every server what is on screen, or which activity the user just
  /// swiped away.
  func report(_ activity: ShownActivity?, dismissed: DismissedActivity? = nil) {
    let earlier = wanted
    for (id, destination) in destinations {
      var screen = Screen.empty
      if let activity, activity.deviceId == id {
        screen = .shows(activity)
      } else if let dismissed, dismissed.deviceId == id {
        screen = .dismissed(dismissed)
      } else if case .dismissed(let dismissed)? = wanted[id]?.screen {
        // Said until it arrived once (`markDelivered`).
        screen = .dismissed(dismissed)
      }
      wanted[id] = Report(
        destination: destination, registration: registrations[id] ?? 0, screen: screen)
    }
    if wanted != earlier {
      hasNews = true
      pause?.cancel()
    }
    guard sending == nil else { return }
    sending = Task { [weak self] in
      await self?.deliverAll()
      self?.sending = nil
    }
  }

  /// Waits for the reports under way, but not for a server that hangs.
  func settled() async {
    guard let sending else { return }
    // Not a task group: it would wait for the reports as well.
    let (settled, continuation) = AsyncStream<Void>.makeStream()
    Task {
      await sending.value
      continuation.finish()
    }
    let patience = Task {
      try? await Task.sleep(for: Self.patience)
      continuation.finish()
    }
    for await _ in settled {}
    patience.cancel()
  }

  /// Reports not delivered yet; the shown activity's server comes first.
  private var pending: [(id: String, report: Report)] {
    wanted.filter { delivered[$0.key] != $0.value }
      .sorted { $0.value.isShown && !$1.value.isShown }
      .map { (id: $0.key, report: $0.value) }
  }

  /// Delivers the newest reports; one that changes meanwhile goes out at once.
  private func deliverAll() async {
    let time = BackgroundTime()
    defer { time.end() }
    var failures = 0
    while !pending.isEmpty {
      hasNews = false
      var isDelivered = true
      for (id, report) in pending where wanted[id] == report {
        do {
          try await deliver(report)
          markDelivered(report, id: id)
        } catch ReportError.unknownDevice {
          // Signed out elsewhere. The app adds it again when it registers.
          log.info("The server does not know this device any more")
          guard wanted[id] == report else { continue }
          remove(deviceId: id)
          onForgotten?()
        } catch {
          isDelivered = false
          log.error("Live Activity not reported: \(Self.reason(error), privacy: .public)")
        }
      }
      if isDelivered { continue }
      if !hasNews {
        guard failures < Self.retries.count else { return }
        let duration = Self.retries[failures]
        pause = Task { try? await Task.sleep(for: duration) }
        await pause?.value
      }
      failures = hasNews ? 0 : failures + 1
    }
  }

  /// A dismissal is news only once; from then on there is just no activity.
  private func markDelivered(_ report: Report, id: String) {
    var report = report
    if case .dismissed = report.screen {
      if wanted[id]?.screen == report.screen { wanted[id]?.screen = .empty }
      report.screen = .empty
    }
    delivered[id] = report
  }

  private func deliver(_ report: Report) async throws {
    let destination = report.destination
    guard UUID(uuidString: destination.deviceId) != nil,
      let key = OpenCuriaPushKeys.activityKey(for: destination.deviceId.lowercased())
    else { throw ReportError.noActivityKey }
    var body: [String: Any] = ["push_handle": "", "dismissed": false]
    switch report.screen {
    case .empty: break
    case .shows(let activity):
      body["push_handle"] = try await handle(
        for: activity.token.map { String(format: "%02x", $0) }.joined(),
        destination: destination)
      body["started_at"] = ISO8601DateFormatter().string(from: activity.startedAt)
    case .dismissed(let activity):
      body["dismissed"] = true
      body["started_at"] = ISO8601DateFormatter().string(from: activity.startedAt)
    }
    let path = "/notifications/devices/\(destination.deviceId)/activity/"
    do {
      _ = try await send(
        "PUT", to: URL(string: destination.apiBaseUrl + path), body: body,
        authorization: "Bearer \(OpenCuriaPushCrypto.base64url(key))", expect: 204)
    } catch ReportError.status(403, code: Self.unknownDeviceCode) {
      throw ReportError.unknownDevice
    }
  }

  /// The proxy's handle for an activity token, bound to the server's key.
  private func handle(
    for token: String, destination: ActivityReportDestination
  ) async throws -> String {
    let cacheKey = [destination.proxyUrl, destination.serverKey, destination.environment, token]
      .joined(separator: " ")
    if let cached = handles[cacheKey] { return cached }
    guard var proxy = URLComponents(string: destination.proxyUrl) else {
      throw ReportError.invalidUrl
    }
    proxy.path = "/v1/registrations"
    proxy.query = nil
    let body = [
      "platform": "ios",
      "app_id": Bundle.main.bundleIdentifier ?? "",
      "environment": destination.environment,
      "kind": "activity",
      "token": token,
      "server_key": destination.serverKey,
    ]
    let data = try await send("POST", to: proxy.url, body: body, authorization: nil, expect: 201)
    guard let answer = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
      let handle = answer["handle"] as? String,
      handle.utf8.count <= 8192,
      OpenCuriaPushCrypto.base64url(handle) != nil
    else { throw ReportError.invalidAnswer }
    handles[cacheKey] = handle
    return handle
  }

  private func send(
    _ method: String, to url: URL?, body: [String: Any], authorization: String?,
    expect status: Int
  ) async throws -> Data {
    guard let url, url.scheme == "https" || url.scheme == "http" else {
      throw ReportError.invalidUrl
    }
    var request = URLRequest(url: url)
    request.httpMethod = method
    request.httpBody = try JSONSerialization.data(withJSONObject: body)
    request.setValue("application/json", forHTTPHeaderField: "Content-Type")
    if let authorization { request.setValue(authorization, forHTTPHeaderField: "Authorization") }
    let (data, response) = try await session.data(for: request)
    let answered = (response as? HTTPURLResponse)?.statusCode ?? 0
    guard answered == status else {
      let answer = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
      throw ReportError.status(answered, code: answer?["code"] as? String ?? "")
    }
    return data
  }

  /// What went wrong, without URLs, tokens or handles.
  private static func reason(_ error: Error) -> String {
    if let error = error as? ReportError { return error.description }
    if let error = error as? URLError { return "URLError \(error.code.rawValue)" }
    return String(describing: type(of: error))
  }
}

private enum ReportError: Error, CustomStringConvertible {
  case invalidUrl
  case invalidAnswer
  case noActivityKey
  case unknownDevice
  case status(Int, code: String)

  var description: String {
    switch self {
    case .invalidUrl: return "invalid URL"
    case .invalidAnswer: return "unexpected push proxy answer"
    case .noActivityKey: return "no activity key for this device"
    case .unknownDevice: return "unknown device"
    case .status(let status, _): return "HTTP \(status)"
    }
  }
}

/// Background time for the reports, so that iOS does not suspend the app
/// mid-request; given back when done or when it runs out.
@MainActor
private final class BackgroundTime {
  private var id = UIBackgroundTaskIdentifier.invalid

  init() {
    id = UIApplication.shared.beginBackgroundTask(withName: "OpenCuriaLiveActivity") {
      [weak self] in self?.end()
    }
  }

  func end() {
    guard id != .invalid else { return }
    UIApplication.shared.endBackgroundTask(id)
    id = .invalid
  }
}
