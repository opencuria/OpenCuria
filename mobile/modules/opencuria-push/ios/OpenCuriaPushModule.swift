import ActivityKit
import ExpoModulesCore
import UIKit
import UserNotifications

private let startTokenEvent = "onActivityStartToken"

/// Creates and deletes this installation's push decryption keys. JavaScript
/// only ever receives the public halves, which it registers with the server,
/// and the activity key derived from a private one. It also hands the server's
/// states to the Live Activity (LiveActivityCenter).
public final class OpenCuriaPushModule: Module {
  private var startTokens: Task<Void, Never>?

  public func definition() -> ModuleDefinition {
    Name("OpenCuriaPush")

    Events(startTokenEvent)

    AsyncFunction("getKeys") { (id: String) -> [String: String] in
      let account = try Self.accountId(id)
      let keys = try OpenCuriaPushKeys.publicKeys(for: account)
      let activityKeys = try OpenCuriaActivityKeys.publicKeys(for: account)
      var result = [
        "publicKey": OpenCuriaPushCrypto.base64url(keys.publicKey),
        "authSecret": OpenCuriaPushCrypto.base64url(keys.authSecret),
        "activityPublicKey": OpenCuriaPushCrypto.base64url(activityKeys.publicKey),
        "activityAuthSecret": OpenCuriaPushCrypto.base64url(activityKeys.authSecret),
      ]
      if let activityKey = OpenCuriaPushKeys.activityKey(for: account) {
        result["activityKey"] = OpenCuriaPushCrypto.base64url(activityKey)
      }
      return result
    }

    AsyncFunction("deleteKeys") { (id: String) in
      let account = try Self.accountId(id)
      try OpenCuriaPushKeys.delete(id: account)
      try OpenCuriaActivityKeys.delete(id: account)
    }

    /// Signed out, which works without the server: nothing of the account stays
    /// on screen, and what its server still sends cannot be read.
    AsyncFunction("forgetAccounts") { () in
      await LiveActivityCenter.shared.stopAll()
      UNUserNotificationCenter.current().removeAllDeliveredNotifications()
      await UIApplication.shared.unregisterForRemoteNotifications()
      try OpenCuriaPushKeys.delete()
      try OpenCuriaActivityKeys.delete()
    }

    AsyncFunction("configureActivity") { (record: ActivityDestinationRecord) in
      let destination = ActivityReportDestination(
        deviceId: try Self.accountId(record.deviceId),
        apiBaseUrl: record.apiBaseUrl,
        proxyUrl: record.proxyUrl,
        serverKey: record.serverKey,
        environment: record.environment
      )
      await LiveActivityCenter.shared.configure(destination)
    }

    AsyncFunction("showActivity") { (snapshot: String) in
      await LiveActivityCenter.shared.show(snapshot)
    }

    AsyncFunction("stopActivity") { (id: String) in
      await LiveActivityCenter.shared.stop(deviceId: try Self.accountId(id))
    }

    /// Whether the user allows the app's Live Activities in the system settings.
    AsyncFunction("isActivityAllowed") { () -> Bool in
      ActivityAuthorizationInfo().areActivitiesEnabled
    }

    OnStartObserving(startTokenEvent) {
      if #available(iOS 17.2, *) { self.observeStartTokens() }
    }

    OnStopObserving(startTokenEvent) {
      self.startTokens?.cancel()
      self.startTokens = nil
    }
  }

  /// Sends the push-to-start token, now and whenever iOS replaces it. There
  /// is none while the user has Live Activities off in the system settings.
  @available(iOS 17.2, *)
  private func observeStartTokens() {
    startTokens?.cancel()
    startTokens = Task { [weak self] in
      if let token = Activity<LiveActivityAttributes>.pushToStartToken {
        self?.send(startToken: token)
      }
      for await token in Activity<LiveActivityAttributes>.pushToStartTokenUpdates {
        self?.send(startToken: token)
      }
    }
  }

  private func send(startToken: Data) {
    let token = startToken.map { String(format: "%02x", $0) }.joined()
    sendEvent(startTokenEvent, ["token": token])
  }

  private static func accountId(_ id: String) throws -> String {
    guard UUID(uuidString: id) != nil else { throw InvalidIdException() }
    return id.lowercased()
  }
}

/// Where the app reports its Live Activity (`ActivityDestination` in native.ts).
struct ActivityDestinationRecord: Record {
  @Field var deviceId: String = ""
  @Field var apiBaseUrl: String = ""
  @Field var proxyUrl: String = ""
  @Field var serverKey: String = ""
  @Field var environment: String = ""
}

final class InvalidIdException: Exception, @unchecked Sendable {
  override var reason: String { "Push keys are stored per installation ID (a UUID)." }
}
