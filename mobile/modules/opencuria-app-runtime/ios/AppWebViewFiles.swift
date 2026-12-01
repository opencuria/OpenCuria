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
 files, or the load is refused; a `file:` request loads with read access to
 its file only (WebKit may grant a request more), and WebViews whose file
 pages may read other files or origins (`allowFileAccessFromFileURLs`,
 `allowUniversalAccessFromFileURLs`) load no files. OpenCuria's own WebViews
 load no files (the desktop viewer is https), so the check covers every
 WebView of the process while an app is open, react-native-webview's and
 those of other modules alike, and fails closed.
 */
enum AppWebViewFiles {
  private static let installed: Bool = [
    exchange("loadRequest:", "oc_loadRequest:"),
    exchange("loadFileURL:allowingReadAccessToURL:", "oc_loadFileURL:allowingReadAccessToURL:"),
    exchange("loadFileRequest:allowingReadAccessToURL:", "oc_loadFileRequest:allowingReadAccessToURL:"),
    exchange("loadHTMLString:baseURL:", "oc_loadHTMLString:baseURL:"),
    exchange(
      "loadData:MIMEType:characterEncodingName:baseURL:",
      "oc_loadData:MIMEType:characterEncodingName:baseURL:"
    ),
  ].allSatisfy { $0 }

  /// Install the checks once; false if WebKit lacks a method, then apps do not open.
  @discardableResult
  static func install() -> Bool {
    installed
  }

  /// Whether `webView` may read `urls` now; URLs other than `file:` always.
  static func mayLoad(_ webView: WKWebView, _ urls: URL?...) -> Bool {
    guard let access = AppFileAccess.current else {
      return true
    }
    for case let url? in urls where url.isFileURL {
      if reachesOtherFiles(webView) || !access.canRead(url) {
        NSLog("[OpenCuriaAppRuntime] Refused a WebView load of %@", url.absoluteString)
        return false
      }
    }
    return true
  }

  /// react-native-webview sets these by key from the app's props; iOS has no public setter to force them off.
  private static func reachesOtherFiles(_ webView: WKWebView) -> Bool {
    let configuration = webView.configuration
    return configuration.preferences.value(forKey: "allowFileAccessFromFileURLs") as? Bool == true
      || configuration.value(forKey: "allowUniversalAccessFromFileURLs") as? Bool == true
  }

  private static func exchange(_ original: String, _ replacement: String) -> Bool {
    guard
      let originalMethod = class_getInstanceMethod(WKWebView.self, NSSelectorFromString(original)),
      let replacementMethod = class_getInstanceMethod(WKWebView.self, NSSelectorFromString(replacement))
    else {
      NSLog("[OpenCuriaAppRuntime] WKWebView has no %@; apps cannot open", original)
      return false
    }
    method_exchangeImplementations(originalMethod, replacementMethod)
    return true
  }
}

// Once exchanged, each `oc_` method runs in place of WebKit's, and calling it
// again from inside calls WebKit's original.
extension WKWebView {
  @objc(oc_loadRequest:)
  dynamic func oc_load(_ request: URLRequest) -> WKNavigation? {
    guard let url = request.url, url.isFileURL, AppFileAccess.current != nil else {
      return oc_load(request)
    }
    return loadFileURL(url, allowingReadAccessTo: url)
  }

  @objc(oc_loadFileURL:allowingReadAccessToURL:)
  dynamic func oc_loadFileURL(_ url: URL, allowingReadAccessTo readAccessURL: URL) -> WKNavigation? {
    AppWebViewFiles.mayLoad(self, url, readAccessURL)
      ? oc_loadFileURL(url, allowingReadAccessTo: readAccessURL)
      : nil
  }

  @objc(oc_loadFileRequest:allowingReadAccessToURL:)
  dynamic func oc_loadFileRequest(_ request: URLRequest, allowingReadAccessTo readAccessURL: URL) -> WKNavigation? {
    AppWebViewFiles.mayLoad(self, request.url, readAccessURL)
      ? oc_loadFileRequest(request, allowingReadAccessTo: readAccessURL)
      : nil
  }

  @objc(oc_loadHTMLString:baseURL:)
  dynamic func oc_loadHTMLString(_ string: String, baseURL: URL?) -> WKNavigation? {
    AppWebViewFiles.mayLoad(self, baseURL) ? oc_loadHTMLString(string, baseURL: baseURL) : nil
  }

  @objc(oc_loadData:MIMEType:characterEncodingName:baseURL:)
  dynamic func oc_load(
    _ data: Data,
    mimeType: String,
    characterEncodingName: String,
    baseURL: URL
  ) -> WKNavigation? {
    AppWebViewFiles.mayLoad(self, baseURL)
      ? oc_load(data, mimeType: mimeType, characterEncodingName: characterEncodingName, baseURL: baseURL)
      : nil
  }
}
