package expo.modules.opencuriaappruntime

import android.annotation.SuppressLint
import android.app.Activity
import android.graphics.Rect
import android.os.Build
import android.view.KeyEvent
import android.view.KeyboardShortcutGroup
import android.view.Menu
import android.view.MotionEvent
import android.view.View
import android.view.Window
import android.view.WindowManager.LayoutParams
import android.view.inspector.WindowInspector
import androidx.annotation.RequiresApi
import java.util.WeakHashMap

/**
 * One window of the open app: the activity's own, a dialog's (`<Modal>`,
 * alerts, sheets) or a popup's (menus). Android draws each separately, so
 * only together they are what the user sees.
 */
internal class AppWindow(val root: View, val window: Window?) {
  val params: LayoutParams
    get() = root.layoutParams as LayoutParams

  /** Where the window is on the screen. */
  val bounds: Rect
    get() {
      val (left, top) = IntArray(2).also(root::getLocationOnScreen)
      return Rect(left, top, left + root.width, top + root.height)
    }

  val isShown: Boolean
    get() = root.isShown && root.windowVisibility == View.VISIBLE && root.width > 0 && root.height > 0

  /** Whether a touch at a point of the screen goes to this window. */
  fun takesTouch(x: Int, y: Int): Boolean {
    val flags = params.flags
    if (flags and LayoutParams.FLAG_NOT_TOUCHABLE != 0) return false
    val passesOutside = flags and (LayoutParams.FLAG_NOT_TOUCH_MODAL or LayoutParams.FLAG_NOT_FOCUSABLE) != 0
    return !passesOutside || bounds.contains(x, y)
  }
}

/** Finds the windows of an activity; Android offers them for debugging only. */
internal object AppWindows {
  /** The windows of [activity] except those that are [own], back to front. */
  fun of(activity: Activity, own: (View) -> Boolean): List<AppWindow> {
    val base = activity.window
    return stackedWindows(placed(activity).filterNot { own(it.value) }, base.attributes.token)
      .map { root -> AppWindow(root, if (root === base.peekDecorView()) base else windowOf(root)) }
  }

  /** Whether [activity] has a dialog above [window] that is not [own]. */
  fun isCovered(activity: Activity, window: View, own: (View) -> Boolean): Boolean =
    windowsAbove(placed(activity), window, activity.window.attributes.token)
      .any { it.visibility == View.VISIBLE && !own(it) }

  private fun placed(activity: Activity): List<PlacedWindow<View>> {
    val decor = activity.window.peekDecorView() ?: return emptyList()
    return roots(decor).mapNotNull { root ->
      val params = root.layoutParams as? LayoutParams ?: return@mapNotNull null
      PlacedWindow(root, params.type, params.token, root.windowToken)
    }
  }

  /** The root views of the process's windows, in the order they were added. */
  private fun roots(decor: View): List<View> =
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
      WindowInspector.getGlobalWindowViews()
    } else {
      reflectedRoots() ?: listOf(decor)
    }

  @SuppressLint("PrivateApi", "DiscouragedPrivateApi")
  private fun reflectedRoots(): List<View>? = try {
    val type = Class.forName("android.view.WindowManagerGlobal")
    val global = type.getMethod("getInstance").invoke(null)
    val views = type.getDeclaredField("mViews").apply { isAccessible = true }.get(global)
    (views as List<*>).filterIsInstance<View>()
  } catch (_: ReflectiveOperationException) {
    null
  }

  @SuppressLint("PrivateApi")
  private val decorWindow = try {
    Class.forName("com.android.internal.policy.DecorView")
      .getDeclaredField("mWindow").apply { isAccessible = true }
  } catch (_: ReflectiveOperationException) {
    null
  }

  /** The [Window] a dialog's root view belongs to; popups have none. */
  private fun windowOf(root: View): Window? {
    val field = decorWindow?.takeIf { it.declaringClass.isInstance(root) } ?: return null
    return field.get(root) as? Window
  }
}

/** What decides a window's place: its type, the window or activity it belongs to, and its own token. */
internal class PlacedWindow<T>(val value: T, val type: Int, val owner: Any?, val token: Any?)

/**
 * The windows of an activity as Android stacks them, back to front: the
 * activity's own window, then its dialogs in the order they were added, each
 * followed by the popups that belong to it.
 */
internal fun <T> stackedWindows(windows: List<PlacedWindow<T>>, activity: Any?): List<T> {
  if (activity == null) return emptyList()
  fun withPopups(window: PlacedWindow<T>): List<T> =
    listOf(window.value) + windows
      .filter { it !== window && isPopup(it) && it.owner != null && it.owner == window.token }
      .flatMap(::withPopups)
  return windows
    .filter { !isPopup(it) && it.owner == activity }
    .sortedBy { it.type != LayoutParams.TYPE_BASE_APPLICATION }
    .flatMap(::withPopups)
}

/** The activity's dialogs above [window], itself one of them: those added later. */
internal fun <T> windowsAbove(windows: List<PlacedWindow<T>>, window: T, activity: Any?): List<T> =
  windows
    .dropWhile { it.value != window }
    .drop(1)
    .filter { !isPopup(it) && it.type != LayoutParams.TYPE_BASE_APPLICATION && it.owner == activity }
    .map { it.value }

private fun isPopup(window: PlacedWindow<*>) =
  window.type in LayoutParams.FIRST_SUB_WINDOW..LayoutParams.LAST_SUB_WINDOW

/**
 * Sees the touches, Back and focus of the app's dialogs, which never reach the
 * activity, before the dialog handles them as usual. Popups have no callback
 * to watch.
 */
internal class AppWindowWatcher(activity: Activity, private val listener: Listener) {
  interface Listener {
    fun onWindowTouch(event: MotionEvent, root: View)
    /** Whether OpenCuria took Back. */
    fun onWindowBack(): Boolean
    fun onWindowFocusChanged()
  }

  /** The activity reports its own window's. */
  private val watched = WeakHashMap<Window, Unit>().apply { put(activity.window, Unit) }

  fun watch(window: AppWindow) {
    val target = window.window ?: return
    if (target in watched) return
    val callback = target.callback ?: return
    watched[target] = Unit
    target.callback = WatchedCallback(callback, window.root, listener)
  }

  fun isWatching(window: AppWindow) = window.window in watched
}

/** Kotlin's delegation skips Java's default methods; those are forwarded by hand. */
private class WatchedCallback(
  private val base: Window.Callback,
  private val root: View,
  private val listener: AppWindowWatcher.Listener
) : Window.Callback by base {
  private var backTaken = false

  override fun dispatchTouchEvent(event: MotionEvent): Boolean {
    listener.onWindowTouch(event, root)
    return base.dispatchTouchEvent(event)
  }

  override fun dispatchKeyEvent(event: KeyEvent): Boolean {
    if (event.keyCode == KeyEvent.KEYCODE_BACK) {
      if (event.action == KeyEvent.ACTION_DOWN && event.repeatCount == 0) backTaken = listener.onWindowBack()
      if (backTaken) return true
    }
    return base.dispatchKeyEvent(event)
  }

  override fun onWindowFocusChanged(hasFocus: Boolean) {
    base.onWindowFocusChanged(hasFocus)
    listener.onWindowFocusChanged()
  }

  override fun onProvideKeyboardShortcuts(data: List<KeyboardShortcutGroup>?, menu: Menu?, deviceId: Int) {
    base.onProvideKeyboardShortcuts(data, menu, deviceId)
  }

  @RequiresApi(Build.VERSION_CODES.O)
  override fun onPointerCaptureChanged(hasCapture: Boolean) {
    base.onPointerCaptureChanged(hasCapture)
  }
}
