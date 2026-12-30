package expo.modules.opencuriaappruntime

import android.graphics.Region
import android.os.Handler
import android.os.Looper
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import androidx.activity.ComponentActivity
import androidx.core.view.ViewCompat
import androidx.core.view.WindowInsetsCompat

/**
 * What an open app and OpenCuria show together: the app's windows and, above
 * them, the [AppOverlayWindow] with the menu button, the note on closing and
 * the app companion. Android tells nobody when the app opens a window, so
 * [sync] runs whenever the focus moves, a press starts or a frame is taken.
 */
internal class AppScreen(
  private val activity: ComponentActivity,
  private val content: View,
  private val host: Host
) : AppOverlayWindow.Listener, AppWindowWatcher.Listener {
  interface Host {
    fun onMenuButton()
    /** A touch in any window, which handles it afterwards. */
    fun onTouch(event: MotionEvent)
    /** Whether the companion took Back. */
    fun onCompanionBack(): Boolean
    fun onCompanionFocusChanged(hasFocus: Boolean)
    /** Whether OpenCuria opened a window over the app, e.g. a dialog of the companion. */
    fun isOwnWindow(root: View): Boolean
  }

  private val handler = Handler(Looper.getMainLooper())
  private val overlay = AppOverlayWindow(activity, this)
  private val watcher = AppWindowWatcher(activity, this)
  private val menuButton = AppMenuButton(activity, host::onMenuButton, ::update)
  val companionLayer = AppCompanionLayer(activity, ::update)
  private var closeHints = 0
  /** Whether the current press in pointer mode started on the companion's own controls. */
  private var onOwnControl = false

  /** Whether the user wants the menu button; the companion takes its place while it shows. */
  var hasMenuButton = false
    set(value) {
      field = value
      update()
    }

  /** Where the companion's keyboard insets arrive. */
  val overlayRoot: ViewGroup
    get() = overlay.root

  init {
    overlay.root.addView(menuButton)
    overlay.root.addView(
      companionLayer,
      FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
    )
    activity.window.decorView.viewTreeObserver.addOnPreDrawListener {
      overlay.matchSystemBars()
      true
    }
  }

  fun showCloseHint(text: String) {
    closeHints++
    update()
    AppCloseHint.show(overlay.root, text) {
      closeHints--
      update()
    }
  }

  /** Show the overlay as long as it has something to show, and give it the touches that belong to it. */
  private fun update() {
    menuButton.isOn = hasMenuButton && companionLayer.touchMode == AppCompanionLayer.TouchMode.NONE
    if (!menuButton.isOn && closeHints == 0 && companionLayer.touchMode == AppCompanionLayer.TouchMode.NONE) {
      overlay.update(takesFocus = false, touchable = Region())
      overlay.hide()
      return
    }
    if (companionLayer.isSheetOpen && !overlay.takesFocus) raise()
    val touchable = when (companionLayer.touchMode) {
      AppCompanionLayer.TouchMode.ALL -> null
      else -> Region().also { region ->
        companionLayer.controls.forEach(region::union)
        menuButton.restingPlace?.let(region::union)
      }
    }
    overlay.update(takesFocus = companionLayer.isSheetOpen, touchable = touchable)
    overlay.show()
  }

  private fun isOwn(root: View) = root === overlay.decor || host.isOwnWindow(root)

  private fun raise() {
    if (AppWindows.isCovered(activity, overlay.decor, ::isOwn)) overlay.raise()
  }

  /** The app's windows, back to front, and everything that follows from new ones. */
  private fun sync(): List<AppWindow> {
    val windows = AppWindows.of(activity, ::isOwn)
    windows.forEach(watcher::watch)
    // The open sheet stays where it is: OpenCuria's dialogs and menus lie above it.
    if (!companionLayer.isSheetOpen) raise()
    return windows.filter(AppWindow::isShown)
  }

  /** The focus moved: another window may have opened or closed. */
  fun onFocusMoved() {
    // Not while Android still hands the focus on.
    handler.post { if (!activity.isDestroyed) sync() }
  }

  /** A touch in the activity's window or one of the app's dialogs. */
  override fun onWindowTouch(event: MotionEvent, root: View) {
    AppRecorder.onTouch(event, content, root, AppRecorder.TouchMode.USE)
    host.onTouch(event)
  }

  override fun onWindowBack() = host.onCompanionBack()

  override fun onWindowFocusChanged() = onFocusMoved()

  /** Menus have nothing that tells of their touches, only that a press started. */
  override fun onPressBelowOverlay(event: MotionEvent) {
    val x = event.rawX.toInt()
    val y = event.rawY.toInt()
    val window = sync().lastOrNull { it.takesTouch(x, y) } ?: return
    if (!watcher.isWatching(window)) AppRecorder.onPress(event, content, window.root)
  }

  /** In pointer mode a press shows something in the app instead of using it. */
  override fun onOverlayTouch(event: MotionEvent) {
    host.onTouch(event)
    if (!companionLayer.isPointing || !AppRecorder.isObserving) return
    if (event.actionMasked == MotionEvent.ACTION_DOWN) onOwnControl = companionLayer.isOwnControl(event.x, event.y)
    if (onOwnControl) return
    val pressed = if (event.actionMasked == MotionEvent.ACTION_DOWN) {
      sync().lastOrNull { it.takesTouch(event.rawX.toInt(), event.rawY.toInt()) }
    } else {
      null
    }
    AppRecorder.onTouch(event, content, pressed?.root, AppRecorder.TouchMode.POINT)
  }

  override fun onOverlayFocusChanged(hasFocus: Boolean) = host.onCompanionFocusChanged(hasFocus)

  override fun onOverlayBack() {
    host.onCompanionBack()
  }

  /** A frame of the app's windows for the recording being observed. */
  fun captureFrame(
    background: Int,
    isInForeground: Boolean,
    index: Int,
    previousFrameId: String?,
    resolve: (Map<String, Any?>) -> Unit,
    reject: (Throwable) -> Unit
  ) {
    val windows = sync()
    val covers = buildSet {
      if (windows.any(::hasKeyboard)) add(AppRecorder.Cover.KEYBOARD)
      if (!isInForeground) add(AppRecorder.Cover.SYSTEM)
    }
    AppRecorder.capture(windows, content, background, covers, index, previousFrameId, resolve, reject)
  }

  private fun hasKeyboard(window: AppWindow): Boolean =
    ViewCompat.getRootWindowInsets(window.root)?.isVisible(WindowInsetsCompat.Type.ime()) == true

  fun destroy() {
    handler.removeCallbacksAndMessages(null)
    overlay.hide()
  }
}
