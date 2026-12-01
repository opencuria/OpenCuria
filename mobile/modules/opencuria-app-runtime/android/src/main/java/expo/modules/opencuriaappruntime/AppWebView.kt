package expo.modules.opencuriaappruntime

import android.net.Uri
import android.util.Log
import android.webkit.WebResourceRequest
import android.webkit.WebResourceResponse
import android.webkit.WebView
import com.facebook.react.bridge.ReactApplicationContext
import com.facebook.react.uimanager.ThemedReactContext
import com.facebook.react.uimanager.ViewManager
import com.reactnativecommunity.webview.RNCWebViewClient
import com.reactnativecommunity.webview.RNCWebViewManager
import com.reactnativecommunity.webview.RNCWebViewPackage
import com.reactnativecommunity.webview.RNCWebViewWrapper
import java.io.ByteArrayInputStream

private const val TAG = "OpenCuriaAppRuntime"

/**
 * react-native-webview of an app instance, confined to the files the app may
 * read ([AppFileAccess]). Every `file:` and `content:` request of its
 * WebViews, for the page as for what the page loads, passes
 * [AppFileWebViewClient]; file pages never reach other files or origins
 * (`allowFileAccessFromFileURLs` and `allowUniversalAccessFromFileURLs` stay
 * off whatever the app asks). There are no popups: react-native-webview
 * would create them as stock WebViews outside this client, so pages open
 * new windows in place. OpenCuria's own WebViews keep the stock package.
 */
internal class AppWebViewPackage(private val files: AppFileAccess) : RNCWebViewPackage() {
  override fun createViewManagers(reactContext: ReactApplicationContext): List<ViewManager<*, *>> =
    listOf(AppWebViewManager(files))
}

private class AppWebViewManager(private val files: AppFileAccess) : RNCWebViewManager() {
  // The stock manager installs its client here, once per view, after
  // creating the view with multiple windows on.
  override fun addEventEmitters(reactContext: ThemedReactContext, view: RNCWebViewWrapper) {
    view.webView.setWebViewClient(AppFileWebViewClient(files))
    view.webView.settings.setSupportMultipleWindows(false)
  }

  override fun setSetSupportMultipleWindows(view: RNCWebViewWrapper, value: Boolean) {
    super.setSetSupportMultipleWindows(view, false)
  }

  override fun setAllowFileAccessFromFileURLs(view: RNCWebViewWrapper, value: Boolean) {
    super.setAllowFileAccessFromFileURLs(view, false)
  }

  override fun setAllowUniversalAccessFromFileURLs(view: RNCWebViewWrapper, value: Boolean) {
    super.setAllowUniversalAccessFromFileURLs(view, false)
  }
}

/** Answers `file:` and `content:` requests the app may not read with 403. */
private class AppFileWebViewClient(private val files: AppFileAccess) : RNCWebViewClient() {
  override fun shouldInterceptRequest(view: WebView, request: WebResourceRequest): WebResourceResponse? {
    val uri = request.url
    if (!isLocal(uri) || files.canRead(uri)) return super.shouldInterceptRequest(view, request)
    Log.w(TAG, "Refused a WebView request for $uri")
    return WebResourceResponse(
      "text/plain",
      "utf-8",
      HTTP_FORBIDDEN,
      "Forbidden",
      emptyMap(),
      ByteArrayInputStream("This app may not read $uri.".toByteArray())
    )
  }

  private fun isLocal(uri: Uri) = uri.scheme?.lowercase().let { it == "file" || it == "content" }

  private companion object {
    const val HTTP_FORBIDDEN = 403
  }
}
