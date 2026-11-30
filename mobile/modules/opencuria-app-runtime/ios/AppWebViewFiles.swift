// Copyright OpenCuria contributors. AGPL-3.0-only.

import Foundation
import ObjectiveC
import WebKit

/**
 Keeps WebViews from reading files the open app may not read
 (`AppFileAccess`). WebKit's content process reads only what a load grants it:
 the file of `loadRequest:`, the directory of
 `loadFileURL:allowingReadAccessToURL:`, and a `file:` base URL gives a page a
 file origin. While an app is open, those URLs must lie within the app's
 files, or the load is refused. OpenCuria's own WebViews load no files (the
 desktop viewer is https), so the check covers every WebView of the process
 while an app is open, react-native-webview's and expo-print's alike, and
 fails closed.
 */
enum AppWebViewFiles {
  private static let installed: Void = {
    exchange("loadRequest:", "oc_loadRequest:")
    exchange("loadFileURL:allowingReadAccessToURL:", "oc_loadFileURL:allowingReadAccessToURL:")
    exchange("loadFileRequest:allowingReadAccessToURL:", "oc_loadFileRequest:allowingReadAccessToURL:")
    exchange("loadHTMLString:baseURL:", "oc_loadHTMLString:baseURL:")
    exchange(
      "loadData:MIMEType:characterEncodingName:baseURL:",
      "oc_loadData:MIMEType:characterEncodingName:baseURL:"
    )
  }()

  /// Install the checks once; later calls do nothing.
  static func install() {
    _ = installed
  }

  /// Whether a WebView may read `urls` now; URLs other than `file:` always.
  static func mayLoad(_ urls: URL?...) -> Bool {
    guard let access = AppFileAccess.current else {
      return true
    }
    for case let url? in urls where url.isFileURL && !access.canRead(url) {
      NSLog("[OpenCuriaAppRuntime] Refused a WebView load of %@", url.absoluteString)
      return false
    }
    return true
  }

  private static func exchange(_ original: String, _ replacement: String) {
    guard
      let originalMethod = class_getInstanceMethod(WKWebView.self, NSSelectorFromString(original)),
      let replacementMethod = class_getInstanceMethod(WKWebView.self, NSSelectorFromString(replacement))
    else {
      return
    }
    method_exchangeImplementations(originalMethod, replacementMethod)
  }
}

// Once exchanged, each `oc_` method runs in place of WebKit's, and calling it
// again from inside calls WebKit's original.
extension WKWebView {
  @objc(oc_loadRequest:)
  dynamic func oc_load(_ request: URLRequest) -> WKNavigation? {
    AppWebViewFiles.mayLoad(request.url) ? oc_load(request) : nil
  }

  @objc(oc_loadFileURL:allowingReadAccessToURL:)
  dynamic func oc_loadFileURL(_ url: URL, allowingReadAccessTo readAccessURL: URL) -> WKNavigation? {
    AppWebViewFiles.mayLoad(url, readAccessURL)
      ? oc_loadFileURL(url, allowingReadAccessTo: readAccessURL)
      : nil
  }

  @objc(oc_loadFileRequest:allowingReadAccessToURL:)
  dynamic func oc_loadFileRequest(_ request: URLRequest, allowingReadAccessTo readAccessURL: URL) -> WKNavigation? {
    AppWebViewFiles.mayLoad(request.url, readAccessURL)
      ? oc_loadFileRequest(request, allowingReadAccessTo: readAccessURL)
      : nil
  }

  @objc(oc_loadHTMLString:baseURL:)
  dynamic func oc_loadHTMLString(_ string: String, baseURL: URL?) -> WKNavigation? {
    AppWebViewFiles.mayLoad(baseURL) ? oc_loadHTMLString(string, baseURL: baseURL) : nil
  }

  @objc(oc_loadData:MIMEType:characterEncodingName:baseURL:)
  dynamic func oc_load(
    _ data: Data,
    mimeType: String,
    characterEncodingName: String,
    baseURL: URL
  ) -> WKNavigation? {
    AppWebViewFiles.mayLoad(baseURL)
      ? oc_load(data, mimeType: mimeType, characterEncodingName: characterEncodingName, baseURL: baseURL)
      : nil
  }
}
