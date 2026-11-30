// Copyright OpenCuria contributors. AGPL-3.0-only.

import Foundation
import WebKit

/**
 The cookies of OpenCuria's process that an app shares: React Native's
 networking uses `HTTPCookieStorage.shared`, WebViews the default
 `WKWebsiteDataStore`. OpenCuria signs in with bearer tokens, and its desktop
 viewer keeps its `desktop_auth` cookie in a store of its own (`incognito`)
 that a new single-use ticket fills whenever the viewer opens. Clearing both
 before an app runs keeps the app from reusing cookies of OpenCuria's.
 */
enum HostCookies {
  /// Remove every cookie; `done` runs on the main queue afterwards.
  @MainActor
  static func clear(_ done: @escaping () -> Void) {
    let storage = HTTPCookieStorage.shared
    for cookie in storage.cookies ?? [] {
      storage.deleteCookie(cookie)
    }
    WKWebsiteDataStore.default().removeData(
      ofTypes: [WKWebsiteDataTypeCookies],
      modifiedSince: .distantPast,
      completionHandler: done
    )
  }
}
