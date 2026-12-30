// Copyright OpenCuria contributors. AGPL-3.0-only.

import UIKit

/**
 What an open app and OpenCuria show together: the app's windows and, above
 them, the `AppOverlayWindow` with the menu button, the note on closing and
 the app companion. The app runs in OpenCuria's own window, which also shows
 its sheets and modals; React Native's alerts bring another one. Same
 behavior as Android's `AppScreen`.
 */
final class AppScreen: NSObject {
  /// Screens another process draws into the app's window; frames show them empty.
  private static let systemScreens = [
    "PHPickerViewController",
    "SFSafariViewController",
    "UIActivityViewController",
    "UIDocumentPickerViewController",
    "UIImagePickerController"
  ]

  let companionLayer = AppCompanionLayer()
  /// The ways that open the app menu.
  var triggers: Set<AppMenuTrigger> = [] {
    didSet { update() }
  }

  private let orientations: UIInterfaceOrientationMask
  private let onMenu: (AppMenuTrigger) -> Void
  private lazy var menuButton = AppMenuButton { [weak self] in
    self?.onMenu(.button)
  }
  /// The window that shows the app; it outlives the app.
  private(set) weak var appWindow: UIWindow?
  private var overlay: AppOverlayWindow?
  private var watched: [WatchedWindow] = []
  private var observers: [NSObjectProtocol] = []
  private var isKeyboardShown = false
  /// Whether the current press in pointer mode started on the companion's own controls.
  private var onOwnControl = false

  init(orientations: UIInterfaceOrientationMask, onMenu: @escaping (AppMenuTrigger) -> Void) {
    self.orientations = orientations
    self.onMenu = onMenu
    super.init()
    companionLayer.onTouchModeChange = { [weak self] in
      self?.update()
    }
  }

  deinit {
    close()
  }

  var isOpen: Bool {
    overlay != nil
  }

  /// Where a dialog about the app has to show while the companion's sheet covers the app.
  var sheetController: UIViewController? {
    companionLayer.isSheetOpen ? overlay?.rootViewController : nil
  }

  /// Show OpenCuria's controls above the app in `window`.
  func open(in window: UIWindow) {
    guard overlay == nil, let scene = window.windowScene else { return }
    let overlay = AppOverlayWindow(above: window, scene: scene, orientations: orientations) { [weak self] in
      self?.menuButton.superviewDidLayout()
    }
    let touches = AppTouchObserver { [weak self] touch, phase in
      self?.overlayTouched(touch, phase: phase)
    }
    overlay.addGestureRecognizer(touches)
    overlay.content.addSubview(menuButton)
    companionLayer.frame = overlay.content.bounds
    companionLayer.autoresizingMask = [.flexibleWidth, .flexibleHeight]
    overlay.content.addSubview(companionLayer)
    overlay.isHidden = false
    self.overlay = overlay
    appWindow = window
    observe(window)
    watchWindows()
    update()
  }

  /// Leave the app's window as it was.
  func close() {
    observers.forEach { NotificationCenter.default.removeObserver($0) }
    observers = []
    watched.forEach { $0.stop() }
    watched = []
    overlay?.setTakesFocus(false, app: appWindow)
    overlay?.isHidden = true
    overlay = nil
  }

  func showCloseHint(_ text: String) {
    guard let overlay else { return }
    AppCloseHint.show(text, in: overlay.content)
  }

  /// Follow what the companion shows and the ways that are on.
  private func update() {
    // The companion takes the button's place while it shows.
    menuButton.isOn = triggers.contains(.button) && companionLayer.touchMode == .none
    watched.forEach { $0.menuPress.isEnabled = triggers.contains(.threeFingerPress) }
    overlay?.setTakesFocus(companionLayer.isSheetOpen, app: appWindow)
  }

  // MARK: The app's windows

  /// The app's windows, back to front. UIKit's own ones hold the keyboard and text tools.
  private var windows: [UIWindow] {
    guard let scene = appWindow?.windowScene else { return [] }
    let system = Bundle(for: UIWindow.self)
    return scene.windows
      .filter { window in
        guard window !== overlay, !window.isHidden, window.alpha > 0 else { return false }
        return type(of: window) == UIWindow.self || Bundle(for: type(of: window)) != system
      }
      .sorted { $0.windowLevel.rawValue < $1.windowLevel.rawValue }
  }

  /// Watch the windows the app has now; one it opened since reports its touches too.
  private func watchWindows() {
    watched.removeAll { $0.window == nil }
    for window in windows where !watched.contains(where: { $0.window === window }) {
      let touches = AppTouchObserver { [weak self] touch, phase in
        self?.report(touch, phase: phase, mode: .use)
      }
      let menuPress = UILongPressGestureRecognizer(target: self, action: #selector(menuPressed(_:)))
      menuPress.numberOfTouchesRequired = 3
      menuPress.minimumPressDuration = 0.6
      menuPress.cancelsTouchesInView = false
      menuPress.isEnabled = triggers.contains(.threeFingerPress)
      watched.append(WatchedWindow(window, touches: touches, menuPress: menuPress))
    }
  }

  private func observe(_ window: UIWindow) {
    observers = [
      on(UIWindow.didBecomeVisibleNotification) { $0.watchWindows() },
      // iOS gives the focus to the app's window when e.g. an alert of the companion closes.
      on(UIWindow.didBecomeKeyNotification, of: window) { screen in
        DispatchQueue.main.async { screen.keepFocus() }
      },
      on(UIResponder.keyboardDidShowNotification) { $0.keyboardChanged(isShown: true) },
      on(UIResponder.keyboardDidHideNotification) { $0.keyboardChanged(isShown: false) },
      // System dialogs, e.g. for permissions, make the app inactive.
      on(UIApplication.willResignActiveNotification) { _ in AppRecorder.shared.coverChanged() },
      on(UIApplication.didBecomeActiveNotification) { _ in AppRecorder.shared.coverChanged() }
    ]
  }

  private func on(
    _ name: Notification.Name,
    of object: Any? = nil,
    run: @escaping (AppScreen) -> Void
  ) -> NSObjectProtocol {
    NotificationCenter.default.addObserver(forName: name, object: object, queue: .main) { [weak self] _ in
      if let self { run(self) }
    }
  }

  private func keepFocus() {
    if let overlay, overlay.takesFocus, appWindow?.isKeyWindow == true {
      overlay.makeKey()
    }
  }

  private func keyboardChanged(isShown: Bool) {
    isKeyboardShown = isShown
    AppRecorder.shared.coverChanged()
  }

  @objc private func menuPressed(_ gesture: UILongPressGestureRecognizer) {
    if gesture.state == .began {
      onMenu(.threeFingerPress)
    }
  }

  // MARK: Recordings

  /// In pointer mode a press shows something in the app instead of using it.
  private func overlayTouched(_ touch: UITouch, phase: AppTouchObserver.Phase) {
    guard companionLayer.isPointing else { return }
    if phase == .down {
      onOwnControl = companionLayer.isOwnControl(touch.location(in: companionLayer))
    }
    if !onOwnControl {
      report(touch, phase: phase, mode: .point)
    }
  }

  private func report(_ touch: UITouch, phase: AppTouchObserver.Phase, mode: AppRecorder.TouchMode) {
    guard AppRecorder.shared.isObserving, let appWindow else { return }
    let source = touch.window ?? appWindow
    let point = source.convert(touch.location(in: source), to: appWindow)
    let pressed = phase == .down ? view(at: point) : nil
    AppRecorder.shared.touch(
      at: point,
      phase: phase,
      mode: mode,
      element: pressed.map { AppViewReader.describe($0, screen: appWindow) },
      scale: appWindow.screen.scale
    )
  }

  /// The app's view that takes a touch at a point of its main window.
  private func view(at point: CGPoint) -> UIView? {
    for window in windows.reversed() {
      if let hit = window.hitTest(window.convert(point, from: appWindow), with: nil) {
        return hit
      }
    }
    return nil
  }

  /// What lies over the app and is missing in its frames.
  private var covers: [AppRecorder.Cover] {
    var covers: [AppRecorder.Cover] = []
    if isKeyboardShown {
      covers.append(.keyboard)
    }
    if UIApplication.shared.applicationState != .active || windows.contains(where: showsSystemScreen) {
      covers.append(.system)
    }
    return covers
  }

  private func showsSystemScreen(_ window: UIWindow) -> Bool {
    var controller = window.rootViewController
    while let current = controller {
      for name in Self.systemScreens {
        if let screen = NSClassFromString(name), current.isKind(of: screen) {
          return true
        }
      }
      controller = current.presentedViewController
    }
    return false
  }

  /// A frame of the app's windows for the recording being observed.
  func captureFrame(
    background: UIColor,
    index: Int,
    previousFrameId: String?,
    completion: @escaping (Result<[String: Any], Error>) -> Void
  ) {
    guard let appWindow else {
      completion(.failure(AppLaunchError.invalid("The app is not running.")))
      return
    }
    AppRecorder.shared.capture(
      windows: windows,
      screen: appWindow,
      background: background,
      covers: covers,
      index: index,
      previousFrameId: previousFrameId,
      completion: completion
    )
  }
}

/// The gestures that watch one of the app's windows.
private final class WatchedWindow {
  private(set) weak var window: UIWindow?
  let menuPress: UIGestureRecognizer
  private let touches: AppTouchObserver

  init(_ window: UIWindow, touches: AppTouchObserver, menuPress: UIGestureRecognizer) {
    self.window = window
    self.touches = touches
    self.menuPress = menuPress
    window.addGestureRecognizer(touches)
    window.addGestureRecognizer(menuPress)
  }

  func stop() {
    window?.removeGestureRecognizer(touches)
    window?.removeGestureRecognizer(menuPress)
  }
}
