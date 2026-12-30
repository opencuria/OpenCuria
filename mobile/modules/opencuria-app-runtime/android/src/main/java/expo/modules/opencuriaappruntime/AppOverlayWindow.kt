package expo.modules.opencuriaappruntime

import android.annotation.SuppressLint
import android.app.Activity
import android.app.Dialog
import android.graphics.Region
import android.os.Build
import android.util.Log
import android.view.Gravity
import android.view.MotionEvent
import android.view.View
import android.view.ViewGroup
import android.view.ViewTreeObserver
import android.view.WindowManager.LayoutParams
import android.widget.FrameLayout
import androidx.activity.ComponentActivity
import androidx.activity.setViewTreeOnBackPressedDispatcherOwner
import androidx.core.view.WindowCompat
import androidx.lifecycle.setViewTreeLifecycleOwner
import androidx.lifecycle.setViewTreeViewModelStoreOwner
import androidx.savedstate.setViewTreeSavedStateRegistryOwner
import java.lang.reflect.Proxy

private const val TAG = "OpenCuriaAppRuntime"

/**
 * The window above an open app that holds OpenCuria's own controls: the menu
 * button, the note on closing and the app companion. A window of its own lies
 * over the app's dialogs and sheets, which are windows too, and stays out of
 * recorded frames. Touches outside [setTouchable] go to the app; the app keeps
 * keyboard and Back unless the overlay takes the focus.
 */
internal class AppOverlayWindow(
  private val activity: ComponentActivity,
  private val listener: Listener
) {
  interface Listener {
    /** A touch on the overlay, before its views handle it. */
    fun onOverlayTouch(event: MotionEvent)
    /** A press started in one of the app's windows. */
    fun onPressBelowOverlay(event: MotionEvent)
    fun onOverlayFocusChanged(hasFocus: Boolean)
    fun onOverlayBack()
  }

  /** Holds the controls; as large as the activity's window. */
  val root = FrameLayout(activity)

  private val dialog = object : Dialog(activity, R.style.Theme_OpenCuria_AppOverlay) {
    override fun dispatchTouchEvent(event: MotionEvent): Boolean {
      if (event.actionMasked == MotionEvent.ACTION_OUTSIDE) {
        listener.onPressBelowOverlay(event)
        return true
      }
      listener.onOverlayTouch(event)
      return super.dispatchTouchEvent(event)
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
      super.onWindowFocusChanged(hasFocus)
      listener.onOverlayFocusChanged(hasFocus)
    }

    @Deprecated("Android calls it for Back in a dialog")
    override fun onBackPressed() = listener.onOverlayBack()
  }
  private val window = checkNotNull(dialog.window)
  private val touchArea = TouchArea(root)
  private var touchable: Region? = Region()

  /** Whether the overlay takes keyboard and Back, for the companion's sheet. */
  var takesFocus = false
    private set

  val decor: View
    get() = window.decorView

  init {
    dialog.setCancelable(false)
    // Compose finds the activity through these; the overlay outlives a re-added window.
    root.setViewTreeLifecycleOwner(activity)
    root.setViewTreeViewModelStoreOwner(activity)
    root.setViewTreeSavedStateRegistryOwner(activity as androidx.savedstate.SavedStateRegistryOwner)
    root.setViewTreeOnBackPressedDispatcherOwner(activity)
    dialog.setContentView(
      root,
      ViewGroup.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
    )
    WindowCompat.setDecorFitsSystemWindows(window, false)
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
      window.isStatusBarContrastEnforced = false
      window.isNavigationBarContrastEnforced = false
    }
    window.setSoftInputMode(LayoutParams.SOFT_INPUT_ADJUST_RESIZE)
    root.addOnAttachStateChangeListener(object : View.OnAttachStateChangeListener {
      override fun onViewAttachedToWindow(view: View) = applyTouchable()
      override fun onViewDetachedFromWindow(view: View) = Unit
    })
    activity.window.decorView.addOnLayoutChangeListener { _, _, _, _, _, _, _, _, _ -> applyAttributes() }
  }

  /** Show the overlay, above every window the app has now. */
  fun show() {
    if (dialog.isShowing || activity.isFinishing || activity.isDestroyed) return
    matchSystemBars()
    applyAttributes()
    dialog.show()
  }

  fun hide() = dialog.dismiss()

  /** Go above windows the app added since: Android stacks an activity's windows in that order. */
  fun raise() {
    if (!dialog.isShowing) return
    hide()
    show()
  }

  /** [touchable] in the overlay's pixels; null takes every touch. */
  fun update(takesFocus: Boolean, touchable: Region?) {
    this.takesFocus = takesFocus
    this.touchable = touchable
    applyAttributes()
    applyTouchable()
  }

  private fun applyTouchable() {
    if (root.isAttachedToWindow) touchArea.set(touchable)
  }

  /**
   * Without the focus the keyboard and Back stay with the app. The height is
   * given in pixels: a window that matches its parent in both directions
   * would decide for the app whether the system bars show.
   */
  private fun applyAttributes() {
    val current = window.attributes
    val flags = LayoutParams.FLAG_NOT_TOUCH_MODAL or LayoutParams.FLAG_WATCH_OUTSIDE_TOUCH or
      (if (takesFocus) 0 else LayoutParams.FLAG_NOT_FOCUSABLE) or
      // Better no menu button than an app that cannot be touched.
      (if (touchable == null || touchArea.isSupported) 0 else LayoutParams.FLAG_NOT_TOUCHABLE)
    val next = LayoutParams().apply {
      copyFrom(current)
      gravity = Gravity.TOP or Gravity.START
      width = LayoutParams.MATCH_PARENT
      height = activity.window.decorView.height.takeIf { it > 0 } ?: LayoutParams.MATCH_PARENT
      this.flags = (current.flags and OWN_FLAGS.inv()) or flags
      if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
        layoutInDisplayCutoutMode = activity.window.attributes.layoutInDisplayCutoutMode
      }
    }
    if (LayoutParams().apply { copyFrom(current) }.copyFrom(next) != 0) window.attributes = next
  }

  /** The topmost window decides how the system bars' icons look; that stays up to the app. */
  fun matchSystemBars() {
    val app = WindowCompat.getInsetsController(activity.window, activity.window.decorView)
    val own = WindowCompat.getInsetsController(window, window.decorView)
    if (own.isAppearanceLightStatusBars != app.isAppearanceLightStatusBars) {
      own.isAppearanceLightStatusBars = app.isAppearanceLightStatusBars
    }
    if (own.isAppearanceLightNavigationBars != app.isAppearanceLightNavigationBars) {
      own.isAppearanceLightNavigationBars = app.isAppearanceLightNavigationBars
    }
  }

  private companion object {
    const val OWN_FLAGS = LayoutParams.FLAG_NOT_FOCUSABLE or LayoutParams.FLAG_NOT_TOUCHABLE or
      LayoutParams.FLAG_NOT_TOUCH_MODAL or LayoutParams.FLAG_WATCH_OUTSIDE_TOUCH
  }
}

/**
 * The part of a window that takes touches; the windows below get the others.
 * Before Android 13 only the listener keyboards use for it offers this.
 */
private class TouchArea(private val root: View) {
  private var region: Region? = null
  private val insetsListener = if (Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) newInsetsListener() else null
  private var observed: ViewTreeObserver? = null

  val isSupported: Boolean
    get() = Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU || insetsListener != null

  init {
    root.addOnLayoutChangeListener { _, left, top, right, bottom, oldLeft, oldTop, oldRight, oldBottom ->
      val isResized = right - left != oldRight - oldLeft || bottom - top != oldBottom - oldTop
      if (region == null && isResized) set(null)
    }
  }

  /** Null takes every touch. Set again whenever the view joins a window. */
  fun set(region: Region?) {
    this.region = region
    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
      // Given null, Android keeps the region from before.
      root.rootSurfaceControl?.setTouchableRegion(region ?: Region(0, 0, root.width, root.height))
      return
    }
    val observer = root.viewTreeObserver
    if (insetsListener != null && observed !== observer) {
      ADD_LISTENER?.invoke(observer, insetsListener)
      observed = observer
    }
    root.requestLayout()
  }

  private fun newInsetsListener(): Any? {
    if (LISTENER == null || SET_INSETS == null || TOUCHABLE_REGION == null || ADD_LISTENER == null) return null
    return Proxy.newProxyInstance(LISTENER.classLoader, arrayOf(LISTENER)) { proxy, method, arguments ->
      when (method.name) {
        "onComputeInternalInsets" -> {
          region?.let {
            SET_INSETS.invoke(arguments[0], TOUCHABLE_INSETS_REGION)
            (TOUCHABLE_REGION.get(arguments[0]) as Region).set(it)
          }
          null
        }
        "equals" -> proxy === arguments[0]
        "hashCode" -> System.identityHashCode(proxy)
        else -> method.name
      }
    }
  }

  @SuppressLint("PrivateApi", "SoonBlockedPrivateApi")
  private companion object {
    const val TOUCHABLE_INSETS_REGION = 3
    val LISTENER = type("android.view.ViewTreeObserver\$OnComputeInternalInsetsListener")
    val INFO = type("android.view.ViewTreeObserver\$InternalInsetsInfo")
    val SET_INSETS = found { INFO?.getMethod("setTouchableInsets", Int::class.javaPrimitiveType) }
    val TOUCHABLE_REGION = found { INFO?.getField("touchableRegion") }
    val ADD_LISTENER = found {
      LISTENER?.let { ViewTreeObserver::class.java.getMethod("addOnComputeInternalInsetsListener", it) }
    }

    fun type(name: String): Class<*>? = found { Class.forName(name) }

    fun <T> found(lookup: () -> T): T? = try {
      lookup()
    } catch (error: ReflectiveOperationException) {
      Log.w(TAG, "Touches cannot pass OpenCuria's overlay", error)
      null
    }
  }
}
