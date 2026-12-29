import ExpoModulesCore

/// Follows Live Activities from launch on, also when iOS launches the app in
/// the background to hand it the token of an activity the server started.
public final class OpenCuriaPushAppDelegate: ExpoAppDelegateSubscriber {
  public func application(
    _ application: UIApplication,
    didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil
  ) -> Bool {
    LiveActivityCenter.shared.start()
    return true
  }
}
