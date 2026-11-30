package expo.modules.opencuriaappruntime

import android.util.Log
import android.webkit.CookieManager

private const val TAG = "OpenCuriaAppRuntime"

/**
 * The cookies of OpenCuria's process. Android keeps one `CookieManager` for
 * every WebView and for React Native's networking and WebSockets, in
 * OpenCuria's React instance and in an app's alike. OpenCuria signs in with
 * bearer tokens; its only cookie is the desktop viewer's `desktop_auth`,
 * which a new single-use ticket renews whenever the viewer opens. Clearing
 * them before an app runs keeps the app from reusing it.
 */
internal object HostCookies {
  /** Remove every cookie; [done] runs on the calling (main) thread afterwards. */
  fun clear(done: () -> Unit) {
    val cookies = try {
      CookieManager.getInstance()
    } catch (e: Exception) {
      // Without a WebView provider no process component keeps cookies.
      Log.w(TAG, "No cookie store to clear", e)
      done()
      return
    }
    cookies.removeAllCookies {
      cookies.flush()
      done()
    }
  }
}
