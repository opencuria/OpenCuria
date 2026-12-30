// Copyright OpenCuria contributors. AGPL-3.0-only.

import UIKit

/**
 The window above an open app that holds OpenCuria's own controls: the menu
 button, the note on closing and the app companion. A window of its own lies
 over the app's sheets and alerts and stays out of recorded frames. Touches
 beside the controls go to the app, which also keeps the keyboard unless the
 overlay takes it for the companion's sheet. Same behavior as Android's
 `AppOverlayWindow`.
 */
final class AppOverlayWindow: UIWindow {
  /// The menu button and the recording bar: above everything of the app, also
  /// React Native's alerts (`alert + 1`).
  private static let controlsLevel = UIWindow.Level(rawValue: UIWindow.Level.alert.rawValue + 2)
  /// The companion's sheet: in front of the app like a screen of its own, so
  /// the keyboard, text tools and alerts lie above it as usual.
  private static let sheetLevel = UIWindow.Level.normal

  /// Whether the overlay is the key window: keyboard, dialogs and pickers are the companion's.
  private(set) var takesFocus = false
  private let controller: AppOverlayController

  /// Holds the controls; as large as the window.
  var content: UIView {
    controller.view
  }

  /// Above the app in `window`; `onLayout` runs when the size or safe area changed.
  init(
    above window: UIWindow,
    scene: UIWindowScene,
    orientations: UIInterfaceOrientationMask,
    onLayout: @escaping () -> Void
  ) {
    controller = AppOverlayController(orientations: orientations, onLayout: onLayout)
    super.init(windowScene: scene)
    windowLevel = Self.controlsLevel
    backgroundColor = .clear
    // Dark mode as OpenCuria's settings have it.
    overrideUserInterfaceStyle = window.overrideUserInterfaceStyle
    rootViewController = controller
  }

  @available(*, unavailable)
  required init?(coder: NSCoder) {
    fatalError("init(coder:) is not supported")
  }

  /// A tap on the menu button or the recording bar leaves the app's keyboard open.
  override var canBecomeKey: Bool {
    takesFocus
  }

  override func hitTest(_ point: CGPoint, with event: UIEvent?) -> UIView? {
    let hit = super.hitTest(point, with: event)
    // Declining the touch hands it, and its whole gesture, to the app.
    return hit === self || hit === content ? nil : hit
  }

  /// Take the focus from `app`, or give it back.
  func setTakesFocus(_ takes: Bool, app: UIWindow?) {
    guard takes != takesFocus else { return }
    takesFocus = takes
    accessibilityViewIsModal = takes
    if takes {
      app?.endEditing(true)
      windowLevel = Self.sheetLevel
      // Also moves it before the app's window, which has the same level.
      makeKeyAndVisible()
    } else {
      endEditing(true)
      windowLevel = Self.controlsLevel
      app?.makeKey()
    }
  }
}

/// iOS may ask the topmost window how the screen may turn; the answer is the app's.
private final class AppOverlayController: UIViewController {
  private let orientations: UIInterfaceOrientationMask
  private let onLayout: () -> Void

  init(orientations: UIInterfaceOrientationMask, onLayout: @escaping () -> Void) {
    self.orientations = orientations
    self.onLayout = onLayout
    super.init(nibName: nil, bundle: nil)
  }

  @available(*, unavailable)
  required init?(coder: NSCoder) {
    fatalError("init(coder:) is not supported")
  }

  override var supportedInterfaceOrientations: UIInterfaceOrientationMask {
    orientations
  }

  override func viewDidLayoutSubviews() {
    super.viewDidLayoutSubviews()
    onLayout()
  }
}
