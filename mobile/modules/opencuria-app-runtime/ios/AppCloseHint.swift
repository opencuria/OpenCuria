// Copyright OpenCuria contributors. AGPL-3.0-only.

import UIKit

/// A small note at the bottom on how to close the app; it fades after a few seconds.
enum AppCloseHint {
  static func show(_ text: String, in container: UIView) {
    let label = UILabel()
    label.text = text
    label.font = .preferredFont(forTextStyle: .footnote)
    label.adjustsFontForContentSizeCategory = true
    label.textColor = .white
    label.textAlignment = .center
    label.numberOfLines = 0
    label.translatesAutoresizingMaskIntoConstraints = false
    let hint = UIView()
    hint.backgroundColor = UIColor.black.withAlphaComponent(0.7)
    hint.layer.cornerRadius = 16
    hint.layer.cornerCurve = .continuous
    hint.isUserInteractionEnabled = false
    hint.alpha = 0
    hint.translatesAutoresizingMaskIntoConstraints = false
    hint.addSubview(label)
    container.addSubview(hint)
    NSLayoutConstraint.activate([
      label.topAnchor.constraint(equalTo: hint.topAnchor, constant: 7),
      label.bottomAnchor.constraint(equalTo: hint.bottomAnchor, constant: -7),
      label.leadingAnchor.constraint(equalTo: hint.leadingAnchor, constant: 14),
      label.trailingAnchor.constraint(equalTo: hint.trailingAnchor, constant: -14),
      hint.centerXAnchor.constraint(equalTo: container.centerXAnchor),
      hint.leadingAnchor.constraint(
        greaterThanOrEqualTo: container.safeAreaLayoutGuide.leadingAnchor,
        constant: 24
      ),
      hint.bottomAnchor.constraint(equalTo: container.safeAreaLayoutGuide.bottomAnchor, constant: -16)
    ])
    UIAccessibility.post(notification: .announcement, argument: text)
    UIView.animate(withDuration: 0.3) {
      hint.alpha = 1
    } completion: { _ in
      UIView.animate(withDuration: 0.3, delay: 4, options: []) {
        hint.alpha = 0
      } completion: { _ in
        hint.removeFromSuperview()
      }
    }
  }
}
