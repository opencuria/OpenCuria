// Shared by the app (OpenCuriaPush module) and the Live Activity widget
// extension; the config plugin copies this file into the extension. Keep it
// free of Expo and UIKit imports.

import ActivityKit
import Foundation

/// The app's one Live Activity.
///
/// The push proxy names this type and its content state (`push_proxy/app.py`),
/// and activities outlive app updates, so neither may be renamed.
struct LiveActivityAttributes: ActivityAttributes {
  struct ContentState: Codable, Hashable {
    /// Names the activity on the wire; there is only one.
    var name: String
    /// `AgentActivityState` as JSON (set by the app) or as RFC 8291
    /// ciphertext (pushed): neither the push proxy nor Apple can read it.
    var props: String
  }

  static let name = "OpenCuriaAgentActivity"

  /// Set by earlier versions of the app.
  var url: String?
}

/// What the Live Activity shows: the user's running, waiting and just
/// finished agents (`ActivitySnapshotOut` of the server).
struct AgentActivityState: Equatable {
  enum Phase: String {
    case running
    case waitingForApproval = "waiting_for_approval"
    case waitingForInput = "waiting_for_input"
    case completed
    case error
    case interrupted

    var needsUser: Bool { self == .waitingForApproval || self == .waitingForInput }
    var isFinished: Bool { self == .completed || self == .error || self == .interrupted }
  }

  /// One conversation's current run.
  struct Run: Equatable, Identifiable {
    /// The conversation's session ID.
    let id: String
    let workspaceId: String
    let title: String
    let workspaceName: String
    let phase: Phase
    /// Missing from servers that do not send it yet.
    let startedAt: Date?
    let finishedAt: Date?
    /// The agent's to-do list: finished steps and all steps.
    let steps: Steps?
  }

  struct Steps: Equatable {
    let done: Int
    let total: Int

    var fraction: Double { Double(done) / Double(total) }
  }

  let organizationId: String
  let deviceId: String
  /// Running and waiting runs, including those without a row.
  let activeCount: Int
  /// Finished, unread runs, including those without a row.
  let finishedCount: Int
  /// Attention first, then running, then finished runs.
  let runs: [Run]
  /// When the server read this state; orders states.
  let updatedAt: Date?
  /// When the user swiped the activity away: runs started before do not
  /// bring it back.
  let dismissedAt: Date?

  /// Runs beyond the first `shown` rows.
  func hiddenCount(shown: Int) -> Int {
    max(0, activeCount + finishedCount - min(shown, runs.count))
  }

  /// Opens a run's chat (`targetFromLink` in the app).
  func link(to run: Run) -> URL? {
    var link = URLComponents()
    link.scheme = "opencuria"
    link.host = ""
    link.path = "/"
    link.queryItems = [
      URLQueryItem(name: "deviceId", value: deviceId),
      URLQueryItem(name: "organizationId", value: organizationId),
      URLQueryItem(name: "workspaceId", value: run.workspaceId),
      URLQueryItem(name: "sessionId", value: run.id),
    ]
    return link.url
  }
}

extension AgentActivityState {
  /// Reads content state props; nil when this device cannot read them.
  static func decode(props: String) -> AgentActivityState? {
    if props.hasPrefix("{") { return decode(json: Data(props.utf8)) }
    let pushed =
      OpenCuriaPushCrypto.decrypt(base64url: props, with: OpenCuriaActivityKeys.all())
      // A server that does not know the activity's keys yet uses those of
      // notifications, which the app can read but the widget cannot.
      ?? OpenCuriaPushCrypto.decrypt(base64url: props, with: OpenCuriaPushKeys.all())
    return pushed.flatMap { decode(json: $0) }
  }

  /// Reads the server's snapshot. Unknown fields are ignored and fields added
  /// later are optional: the server and the app are updated independently.
  static func decode(json: Data) -> AgentActivityState? {
    guard let wire = try? JSONDecoder().decode(Wire.self, from: json) else { return nil }
    return AgentActivityState(
      organizationId: wire.organizationId,
      deviceId: wire.deviceId,
      activeCount: wire.activeCount,
      finishedCount: wire.finishedCount,
      runs: wire.activities.map(\.run),
      updatedAt: wire.updatedAt.flatMap(date),
      dismissedAt: wire.dismissedAt.flatMap(date)
    )
  }

  private struct Wire: Decodable {
    let organizationId: String
    let deviceId: String
    let activeCount: Int
    let finishedCount: Int
    let activities: [Row]
    let updatedAt: String?
    let dismissedAt: String?

    struct Row: Decodable {
      let sessionId: String
      let workspaceId: String
      let title: String
      let workspaceName: String
      let phase: String
      let startedAt: String?
      let finishedAt: String?
      let stepsDone: Int?
      let stepsTotal: Int?

      var run: Run {
        Run(
          id: sessionId,
          workspaceId: workspaceId,
          title: title,
          workspaceName: workspaceName,
          // A phase this version does not know is still a run in progress.
          phase: Phase(rawValue: phase) ?? (finishedAt == nil ? .running : .completed),
          startedAt: startedAt.flatMap(AgentActivityState.date),
          finishedAt: finishedAt.flatMap(AgentActivityState.date),
          steps: steps
        )
      }

      private var steps: Steps? {
        guard let stepsDone, let stepsTotal, stepsTotal > 0 else { return nil }
        return Steps(done: min(max(stepsDone, 0), stepsTotal), total: stepsTotal)
      }
    }
  }

  /// ISO 8601 with or without fractional seconds.
  static func date(_ value: String) -> Date? {
    let formatter = ISO8601DateFormatter()
    if let date = formatter.date(from: value) { return date }
    formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    if let date = formatter.date(from: value) { return date }
    // The formatter takes exactly three fractional digits; the server sends six.
    guard let dot = value.firstIndex(of: ".") else { return nil }
    let fraction = value[value.index(after: dot)...].prefix { $0.isNumber }
    let zone = value[value.index(dot, offsetBy: fraction.count + 1)...]
    let milliseconds = fraction.prefix(3).padding(toLength: 3, withPad: "0", startingAt: 0)
    return formatter.date(from: "\(value[..<dot]).\(milliseconds)\(zone)")
  }
}
