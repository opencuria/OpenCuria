import ExpoModulesCore

/// Creates and deletes this installation's push decryption keys. JavaScript
/// only ever receives the public half, which it registers with the server,
/// and the activity key derived from it. It also points the Live Activity
/// relay (OpenCuriaActivityRelay) at the server.
public final class OpenCuriaPushModule: Module {
  public func definition() -> ModuleDefinition {
    Name("OpenCuriaPush")

    AsyncFunction("getKeys") { (id: String) -> [String: String] in
      let account = try Self.accountId(id)
      let keys = try OpenCuriaPushKeys.publicKeys(for: account)
      var result = [
        "publicKey": Self.base64url(keys.publicKey),
        "authSecret": Self.base64url(keys.authSecret),
      ]
      if let activityKey = OpenCuriaPushKeys.activityKey(for: account) {
        result["activityKey"] = Self.base64url(activityKey)
      }
      return result
    }

    AsyncFunction("deleteKeys") { (id: String) in
      try OpenCuriaPushKeys.delete(id: try Self.accountId(id))
    }

    AsyncFunction("setActivityRelay") { (relay: ActivityRelayRecord) in
      let config = ActivityRelayConfig(
        deviceId: try Self.accountId(relay.deviceId),
        apiBaseUrl: relay.apiBaseUrl,
        proxyUrl: relay.proxyUrl,
        serverKey: relay.serverKey,
        environment: relay.environment
      )
      if #available(iOS 16.2, *) {
        await OpenCuriaActivityRelay.shared.configure(config)
      }
    }

    AsyncFunction("clearActivityRelay") { () in
      if #available(iOS 16.2, *) {
        await OpenCuriaActivityRelay.shared.configure(nil)
      }
    }
  }

  private static func accountId(_ id: String) throws -> String {
    guard UUID(uuidString: id) != nil else { throw InvalidIdException() }
    return id.lowercased()
  }

  static func base64url(_ data: Data) -> String {
    data.base64EncodedString()
      .replacingOccurrences(of: "+", with: "-")
      .replacingOccurrences(of: "/", with: "_")
      .replacingOccurrences(of: "=", with: "")
  }
}

/// Where the relay reports the shown Live Activity (`ActivityRelay` in native.ts).
struct ActivityRelayRecord: Record {
  @Field var deviceId: String = ""
  @Field var apiBaseUrl: String = ""
  @Field var proxyUrl: String = ""
  @Field var serverKey: String = ""
  @Field var environment: String = ""
}

final class InvalidIdException: Exception, @unchecked Sendable {
  override var reason: String { "Push keys are stored per installation ID (a UUID)." }
}
