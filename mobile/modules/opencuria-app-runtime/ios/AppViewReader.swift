// Copyright OpenCuria contributors. AGPL-3.0-only.

import UIKit

/**
 Reads what the views of the open app show: the control under a finger and
 the texts on screen. Points and frames are those of the app's main window
 (`screen`). Same behavior as Android's `AppViewReader`.
 */
enum AppViewReader {
  private static let maxTexts = 40
  private static let maxText = 120
  /// Texts looked at before the first `maxTexts` in reading order are kept.
  private static let maxFound = 400
  /// Texts this close in height count as one line.
  private static let lineHeight: CGFloat = 8
  private static let interactiveTraits: UIAccessibilityTraits = [.button, .link, .adjustable, .searchField, .keyboardKey]

  /// The control a touch on `hit` means: role, texts, testID and bounds (pixels).
  static func describe(_ hit: UIView, screen: UIWindow) -> [String: Any] {
    var testId: String?
    var label: String?
    var interactive: UIView?
    var view: UIView? = hit
    while let current = view, !(current is UIWindow) {
      if testId == nil, let id = current.accessibilityIdentifier, !id.isEmpty {
        testId = id
      }
      if label == nil, !isText(current), let text = current.accessibilityLabel, !text.isEmpty {
        label = text
      }
      if interactive == nil, isInteractive(current) {
        interactive = current
      }
      view = current.superview
    }
    let target = interactive ?? hit
    let text = String((text(of: target) ?? texts(under: target).joined(separator: " ")).prefix(maxText))
    let frame = frame(of: target, on: screen)
    let scale = screen.screen.scale
    var element: [String: Any] = [
      "type": String(describing: type(of: target)),
      "interactive": interactive != nil,
      "bounds": [
        Double(frame.minX * scale),
        Double(frame.minY * scale),
        Double(frame.width * scale),
        Double(frame.height * scale)
      ]
    ]
    if let role = role(of: target) { element["role"] = role }
    if let label, label != text { element["label"] = String(label.prefix(maxText)) }
    if !text.isEmpty { element["text"] = text }
    if let testId { element["test_id"] = String(testId.prefix(maxText)) }
    return element
  }

  private static func frame(of view: UIView, on screen: UIWindow) -> CGRect {
    guard let window = view.window else { return .zero }
    return window.convert(view.convert(view.bounds, to: nil), to: screen)
  }

  private static func isText(_ view: UIView) -> Bool {
    view is UILabel || String(describing: type(of: view)).contains("Paragraph")
  }

  private static func role(of view: UIView) -> String? {
    let traits = view.accessibilityTraits
    if traits.contains(.button) { return "button" }
    if traits.contains(.link) { return "link" }
    if view is UITextField || view is UITextView { return "textfield" }
    if traits.contains(.header) { return "header" }
    if traits.contains(.image) || view is UIImageView { return "image" }
    if isText(view) || traits.contains(.staticText) { return "text" }
    return nil
  }

  /// React Native views that take taps are accessibility elements or have a tap trait.
  private static func isInteractive(_ view: UIView) -> Bool {
    if !view.accessibilityTraits.intersection(interactiveTraits).isEmpty { return true }
    if view is UIScrollView || isText(view) { return false }
    return view is UIControl || (view.isAccessibilityElement && text(of: view) == nil)
  }

  private static func text(of view: UIView) -> String? {
    let value: String?
    if let label = view as? UILabel {
      value = label.text
    } else if let field = view as? UITextField {
      value = field.text?.isEmpty == false ? field.text : field.placeholder
    } else if let textView = view as? UITextView {
      value = textView.text
    } else if isText(view) {
      value = view.accessibilityLabel
    } else {
      value = nil
    }
    let trimmed = value?.trimmingCharacters(in: .whitespacesAndNewlines)
    return trimmed?.isEmpty == false ? trimmed : nil
  }

  private static func texts(under view: UIView, into found: inout [String]) {
    guard found.count < 8, !view.isHidden, view.alpha > 0 else { return }
    if let text = text(of: view) {
      found.append(text)
      return
    }
    for child in view.subviews {
      texts(under: child, into: &found)
    }
  }

  private static func texts(under view: UIView) -> [String] {
    var found: [String] = []
    texts(under: view, into: &found)
    return found
  }

  /**
   Texts the user can see in the windows (back to front), those of the front
   window first, each window's in reading order. Texts behind something
   opaque, e.g. under a sheet, do not count.
   */
  static func visibleTexts(_ windows: [UIWindow], screen: UIWindow) -> [String] {
    var covered: [CGRect] = []
    var texts: [String] = []
    for window in windows.reversed() {
      texts += visibleTexts(in: window, screen: screen, covered: &covered)
    }
    var seen = Set<String>()
    return Array(texts.filter { seen.insert($0).inserted }.prefix(maxTexts))
  }

  /// From the front to the back, so `covered` holds what lies in front.
  private static func visibleTexts(in window: UIWindow, screen: UIWindow, covered: inout [CGRect]) -> [String] {
    var found: [(frame: CGRect, text: String)] = []
    func walk(_ view: UIView, clip: CGRect, isSolid: Bool) {
      guard found.count < maxFound, !view.isHidden, view.alpha > 0.01 else { return }
      let frame = frame(of: view, on: screen).intersection(clip)
      guard !frame.isNull else { return }
      let isSolid = isSolid && view.alpha == 1
      if let text = text(of: view) {
        if !covered.contains(where: { $0.contains(frame) }) {
          let flat = text.split(whereSeparator: \.isWhitespace).joined(separator: " ")
          found.append((frame, String(flat.prefix(maxText))))
        }
      } else {
        for child in view.subviews.reversed() {
          walk(child, clip: view.clipsToBounds ? frame : clip, isSolid: isSolid)
        }
      }
      if isSolid, let background = view.backgroundColor, background.cgColor.alpha == 1 {
        covered.append(frame)
      }
    }
    walk(window, clip: screen.bounds, isSolid: true)
    return found
      .sorted { (Int($0.frame.minY / lineHeight), $0.frame.minX) < (Int($1.frame.minY / lineHeight), $1.frame.minX) }
      .map(\.text)
  }
}
