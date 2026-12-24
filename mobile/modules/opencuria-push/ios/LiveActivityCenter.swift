import ActivityKit
import Foundation
import UIKit
import os

/// The one owner of the app's Live Activity.
///
/// JavaScript hands it the server's state after each sync; the server pushes
/// states while the app is closed. The center makes sure that at most one
/// activity is on screen, that an older state never replaces a newer one and
/// that the server knows the activity's push token.
///
/// It runs from app launch on: when the server starts an activity while the
/// app is closed (push-to-start), iOS launches the app in the background with
/// the new activity's token, and the center reports it before iOS suspends
/// the app.
@MainActor
final class LiveActivityCenter {
  typealias AgentActivity = Activity<LiveActivityAttributes>

  static let shared = LiveActivityCenter(reporter: LiveActivityReporter(), store: .standard)

  /// The activity on screen; others are ended as soon as they appear.
  private struct Current: Codable {
    let id: String
    let startedAt: Date
    /// The registration whose runs it shows, and whose server updates it.
    let deviceId: String
  }

  private static let currentKey = "OpenCuriaActivityShown"
  /// iOS freezes an activity eight hours after its start. Opening the app
  /// replaces an older one by a new one, which counts from the beginning.
  private static let renewalAge: TimeInterval = 4 * 3600

  private let log = os.Logger(subsystem: "dev.opencuria.push", category: "live-activity")
  private let reporter: LiveActivityReporter
  private let store: UserDefaults
  private var isObserving = false
  /// Runs while iOS may not have listed an activity of an earlier launch yet;
  /// until then a missing one does not count as swiped away.
  private var lookup: Task<Void, Never>?
  /// Activities followed until they are off the screen, by ID.
  private var tracked: [String: AgentActivity] = [:]
  /// Activities ended here, as opposed to swiped away by the user.
  private var ended: Set<String> = []
  /// The server's time of the state the user swiped away while the app was
  /// running. The server remembers it for later (`AgentActivityState.dismissedAt`).
  private var dismissedAt: Date?
  /// The registration of the account open in the app.
  private var deviceId: String?

  init(reporter: LiveActivityReporter, store: UserDefaults) {
    self.reporter = reporter
    self.store = store
    reporter.onForgotten = { [weak self] in self?.report() }
  }

  /// Kept across launches. If it is still set when the activity is gone, the
  /// user swiped it away or the server ended it while the app was closed.
  private var current: Current? {
    get {
      store.data(forKey: Self.currentKey)
        .flatMap { try? JSONDecoder().decode(Current.self, from: $0) }
    }
    set { store.set(newValue.flatMap { try? JSONEncoder().encode($0) }, forKey: Self.currentKey) }
  }

  // MARK: - Lifecycle

  /// Follows the app's activities. Called at launch, before JavaScript runs.
  func start() {
    guard !isObserving else { return }
    isObserving = true
    forgetEarlierVersions()
    Task { [weak self] in
      for await activity in AgentActivity.activityUpdates {
        self?.track(activity)
      }
    }
    for activity in AgentActivity.activities { track(activity) }
    if current != nil, shown.isEmpty {
      lookup = Task { [weak self] in
        try? await Task.sleep(for: .seconds(1))
        self?.lookup = nil
        self?.report()
      }
    }
    report()
  }

  /// The account open in the app from now on, and where its server is told
  /// about the activity. Another account's stays on screen until this one has
  /// one to show. Returns once the server knows what is on screen, so that
  /// the state read next already counts with it.
  func configure(_ destination: ActivityReportDestination) async {
    deviceId = destination.deviceId
    reporter.add(destination)
    start()
    await lookup?.value
    report()
    await reporter.settled()
  }

  /// Takes a registration's activity off the screen and forgets its server:
  /// Live Activities were turned off, or the user signed out.
  func stop(deviceId: String) {
    reporter.remove(deviceId: deviceId)
    if self.deviceId == deviceId {
      self.deviceId = nil
      dismissedAt = nil
    }
    report()
  }

  /// The user signed out, perhaps without a connection: no server is told, and
  /// what one still starts by push is ended as soon as it appears (`keepOne`).
  func stopAll() {
    reporter.removeAll()
    deviceId = nil
    dismissedAt = nil
    report()
  }

  /// Shows a state the app read from the server (`ActivitySnapshotOut`).
  func show(_ json: String) async {
    guard let state = AgentActivityState.decode(json: Data(json.utf8)) else {
      log.error("Unreadable Live Activity state from the app")
      return
    }
    // A state read for an account that was switched or signed out since.
    guard state.deviceId == deviceId, reporter.knows(state.deviceId) else { return }
    start()
    let activity = keepOne()
    if let activity, isOutdated(state, shownBy: activity) { return }
    if state.runs.isEmpty {
      // Another account's stays.
      if let activity, current?.deviceId == state.deviceId { end(activity) }
    } else if let activity, current?.deviceId == state.deviceId {
      // The new one first: if iOS refuses it, the old one still tells the state.
      if isOld(activity), request(state, props: json) {
        end(activity)
      } else {
        await update(activity, to: state, props: json)
      }
    } else if startsAgain(state), request(state, props: json), let activity {
      // The other account's, not updated instead: its server may still push to it.
      end(activity)
    }
    report()
  }

  // MARK: - One activity

  /// Activities on screen. iOS may list one just requested a moment late and
  /// one just ended a moment longer.
  private var shown: [AgentActivity] {
    var known = tracked
    for activity in AgentActivity.activities { known[activity.id] = activity }
    return known.values.filter {
      ($0.activityState == .active || $0.activityState == .stale) && !ended.contains($0.id)
    }
  }

  /// The activity to keep: the one a server already updates, else the one
  /// with the newest state. Ends every other one at once, and those that no
  /// server updates: their account signed out or turned Live Activities off,
  /// which also makes their state unreadable.
  @discardableResult
  private func keepOne() -> AgentActivity? {
    var owned: [(activity: AgentActivity, owner: String)] = []
    for activity in shown {
      if let owner = owner(of: activity), reporter.knows(owner) {
        owned.append((activity, owner))
      } else {
        end(activity)
      }
    }
    let kept =
      owned.first { $0.activity.id == current?.id }
      ?? owned.max { Self.updatedAt($0.activity) < Self.updatedAt($1.activity) }
    guard let kept else { return nil }
    if current?.id != kept.activity.id {
      // Started by a push, which iOS dates by the server's time. No update
      // came since, as the server does not know its push token yet.
      let startedAt = Self.state(kept.activity)?.updatedAt ?? .now
      current = Current(id: kept.activity.id, startedAt: startedAt, deviceId: kept.owner)
    }
    dismissedAt = nil
    for (activity, _) in owned where activity.id != kept.activity.id {
      log.info("Ending a second Live Activity")
      // Its server started it because it does not know the one to keep.
      reporter.repeatReports()
      end(activity)
    }
    return kept.activity
  }

  private func owner(of activity: AgentActivity) -> String? {
    if let current, current.id == activity.id { return current.deviceId }
    return Self.state(activity)?.deviceId
  }

  private static func state(_ activity: AgentActivity) -> AgentActivityState? {
    AgentActivityState.decode(props: activity.content.state.props)
  }

  private static func updatedAt(_ activity: AgentActivity) -> Date {
    state(activity)?.updatedAt ?? .distantPast
  }

  /// A push may overtake the state the app just read. States of different
  /// accounts may come from servers whose clocks differ.
  private func isOutdated(_ state: AgentActivityState, shownBy activity: AgentActivity) -> Bool {
    guard let updatedAt = state.updatedAt, let shown = Self.state(activity),
      shown.deviceId == state.deviceId
    else { return false }
    return updatedAt < shown.updatedAt ?? .distantPast
  }

  private func isOld(_ activity: AgentActivity) -> Bool {
    guard let current, current.id == activity.id else { return false }
    return Date.now.timeIntervalSince(current.startedAt) > Self.renewalAge
  }

  /// iOS ignores an update or push that is older than the last one. Pushes
  /// carry the server's time in whole seconds: one sent within the second of
  /// this state must still count as newer. The first one is the start, which
  /// iOS dates by the phone's clock.
  private func update(
    _ activity: AgentActivity, to state: AgentActivityState, props: String
  ) async {
    let content = Self.content(state, props: props)
    if #available(iOS 17.2, *), let updatedAt = state.updatedAt, let current {
      await activity.update(
        content, alertConfiguration: nil,
        timestamp: max(updatedAt.addingTimeInterval(-1), current.startedAt))
    } else {
      await activity.update(content)
    }
  }

  /// Starts an activity silently while the app is open. Runs that began
  /// while it is closed are started by the server, if the user wants that.
  @discardableResult
  private func request(_ state: AgentActivityState, props: String) -> Bool {
    guard state.activeCount > 0,
      UIApplication.shared.applicationState != .background,
      ActivityAuthorizationInfo().areActivitiesEnabled
    else { return false }
    do {
      let activity = try AgentActivity.request(
        attributes: LiveActivityAttributes(),
        content: Self.content(state, props: props),
        pushType: .token
      )
      current = Current(id: activity.id, startedAt: .now, deviceId: state.deviceId)
      track(activity)
      return true
    } catch {
      log.error("Live Activity not started: \(error.localizedDescription, privacy: .public)")
      return false
    }
  }

  /// Whether a run began since the user swiped the activity away.
  private func startsAgain(_ state: AgentActivityState) -> Bool {
    guard let dismissedAt = [dismissedAt, state.dismissedAt].compactMap({ $0 }).max()
    else { return true }
    return state.runs.contains {
      !$0.phase.isFinished && ($0.startedAt ?? .distantPast) > dismissedAt
    }
  }

  private static func content(
    _ state: AgentActivityState, props: String
  ) -> ActivityContent<LiveActivityAttributes.ContentState> {
    ActivityContent(
      state: .init(name: LiveActivityAttributes.name, props: props),
      staleDate: state.staleAt
    )
  }

  /// Counts as gone from now on; iOS takes it off the screen a moment later.
  private func end(_ activity: AgentActivity) {
    ended.insert(activity.id)
    if current?.id == activity.id { current = nil }
    Task { await activity.end(nil, dismissalPolicy: .immediate) }
  }

  /// Earlier versions kept the last state and a layout in the app group.
  private func forgetEarlierVersions() {
    let group = OpenCuriaPushKeys.accessGroup.flatMap { UserDefaults(suiteName: $0) }
    group?.removeObject(forKey: "OpenCuriaLiveActivityLastState")
    group?.removeObject(
      forKey: "__expo_widgets_live_activity_\(LiveActivityAttributes.name)_layout")
  }

  // MARK: - Reporting

  private func track(_ activity: AgentActivity) {
    guard tracked[activity.id] == nil else { return }
    if activity.activityState == .ended {
      // iOS ends an activity after eight hours but leaves it on the Lock
      // Screen for up to four more, next to its successor.
      end(activity)
      return
    }
    tracked[activity.id] = activity
    let tokens = Task { [weak self] in
      for await _ in activity.pushTokenUpdates { self?.report() }
    }
    Task { [weak self] in
      var last = activity.activityState
      for await state in activity.activityStateUpdates {
        self?.stateChanged(of: activity, from: last, to: state)
        last = state
        if state == .dismissed { break }
      }
      tokens.cancel()
      self?.tracked[activity.id] = nil
    }
    report()
  }

  private func stateChanged(
    of activity: AgentActivity, from last: ActivityState, to state: ActivityState
  ) {
    if state == .ended, !ended.contains(activity.id) { end(activity) }
    // Only the user takes a running activity off the screen without ending it.
    if state == .dismissed, last != .ended, !ended.contains(activity.id) {
      dismissedAt = Self.state(activity)?.updatedAt ?? .now
    }
    report()
  }

  /// Reports the activity on screen once its push token is known, or none.
  private func report() {
    // Whose activities these are is unknown so far: leave them alone.
    guard reporter.knowsAccounts else { return }
    guard let activity = keepOne() else {
      if lookup != nil { return }
      reporter.report(
        nil,
        dismissed: current.map {
          DismissedActivity(deviceId: $0.deviceId, startedAt: $0.startedAt)
        })
      current = nil
      return
    }
    // Read here too: an observer attached after iOS handed over the token of
    // an activity it just started never sees that token.
    guard let token = activity.pushToken, let current else { return }
    reporter.report(
      ShownActivity(deviceId: current.deviceId, token: token, startedAt: current.startedAt))
  }
}
