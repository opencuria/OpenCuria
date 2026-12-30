package expo.modules.opencuriaappruntime

import android.annotation.SuppressLint
import android.content.Context
import android.content.ContextWrapper
import android.content.Intent
import android.graphics.Rect
import android.os.Bundle
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import com.facebook.react.ReactApplication
import com.facebook.react.ReactHost
import com.facebook.react.interfaces.fabric.ReactSurface
import com.facebook.react.modules.core.DefaultHardwareBackBtnHandler
import com.facebook.react.uimanager.ThemedReactContext
import java.lang.ref.WeakReference

/**
 * Holds the app companion in the [AppOverlayWindow]. Its touch mode decides
 * which touches that window takes: none (hidden; the app gets everything),
 * all (the sheet, pointer mode), or only those that start inside one of its
 * regions (the recording bar); every other touch goes on to the app below.
 */
@SuppressLint("ViewConstructor")
internal class AppCompanionLayer(
  context: Context,
  private val onTouchModeChange: () -> Unit
) : FrameLayout(context) {
  enum class TouchMode { NONE, ALL, REGIONS }

  var touchMode = TouchMode.NONE
    private set
  /** The companion's own controls over the app, in layer pixels; the sheet has none. */
  var controls: List<Rect> = emptyList()
    private set

  init {
    visibility = INVISIBLE
  }

  /** [regions] are `[x, y, width, height]` groups in layout points. */
  fun setTouchMode(mode: TouchMode, regions: List<Double> = emptyList()) {
    val density = resources.displayMetrics.density
    controls = regions.chunked(4).filter { it.size == 4 }.map { (x, y, width, height) ->
      Rect(
        (x * density).toInt(),
        (y * density).toInt(),
        ((x + width) * density).toInt(),
        ((y + height) * density).toInt()
      )
    }
    touchMode = mode
    visibility = if (mode == TouchMode.NONE) INVISIBLE else VISIBLE
    onTouchModeChange()
  }

  /** The sheet takes everything, also the keyboard and Back. */
  val isSheetOpen: Boolean
    get() = touchMode == TouchMode.ALL && controls.isEmpty()

  /** The user points at something in the app without using it. */
  val isPointing: Boolean
    get() = touchMode == TouchMode.ALL && controls.isNotEmpty()

  fun isOwnControl(x: Float, y: Float) = controls.any { it.contains(x.toInt(), y.toInt()) }
}

/**
 * The app companion over an open app: a surface of OpenCuria's own React
 * instance (component `OpenCuriaAppCompanion`, `src/apps/companion`) in the
 * [AppCompanionLayer]. While it exists, OpenCuria's host takes the activity's
 * lifecycle like its own, so its dialogs, pickers and permissions work over
 * the app.
 */
internal class AppCompanionHost(
  private val activity: AppRuntimeActivity,
  private val launch: AppLaunch,
  val layer: AppCompanionLayer
) {
  private val reactHost: ReactHost? = (activity.application as? ReactApplication)?.reactHost
  private var surface: ReactSurface? = null
  private var resumed = false
  /** Back that the companion's JavaScript did not handle closes it. */
  private val back = DefaultHardwareBackBtnHandler { layer.setTouchMode(AppCompanionLayer.TouchMode.NONE) }

  /** Whether this build's OpenCuria instance can draw the companion. */
  val isAvailable: Boolean
    get() = reactHost != null

  val exists: Boolean
    get() = surface != null

  /** Show the companion: create it on first use, else ask it to open. */
  fun open(): Boolean {
    val host = reactHost ?: return false
    layer.setTouchMode(AppCompanionLayer.TouchMode.ALL)
    if (surface == null) {
      val created = host.createSurface(activity, COMPONENT, initialProps())
      created.view?.let { view ->
        layer.addView(
          view,
          FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
        )
      }
      surface = created
      if (activity.isResumedNow) resume()
      created.start()
    } else {
      events?.get()?.onCompanionOpen()
    }
    return true
  }

  private fun initialProps() = Bundle().apply {
    putString("appId", launch.appId)
    putString("appName", launch.name)
    putString("versionId", launch.versionId)
    launch.companion?.let { companion ->
      putString("scope", companion.scope)
      companion.workspaceId?.let { putString("workspaceId", it) }
      putString("versionName", companion.versionName)
    }
    launch.iconPath?.let { putString("iconUri", "file://$it") }
    putBoolean("open", true)
  }

  fun resume() {
    if (surface == null || resumed) return
    reactHost?.onHostResume(activity, back)
    resumed = true
  }

  fun pause() {
    if (!resumed) return
    resumed = false
    reactHost?.onHostPause(activity)
  }

  /** Back goes to the companion while it takes every touch. */
  fun onBackPressed(): Boolean {
    if (surface == null || layer.touchMode != AppCompanionLayer.TouchMode.ALL) return false
    return reactHost?.onBackPressed() == true
  }

  fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
    if (surface != null) reactHost?.onActivityResult(activity, requestCode, resultCode, data)
  }

  fun onConfigurationChanged() {
    if (surface != null) reactHost?.onConfigurationChanged(activity)
  }

  fun onWindowFocusChange(hasFocus: Boolean) {
    if (resumed) reactHost?.onWindowFocusChange(hasFocus)
  }

  /**
   * OpenCuria's keyboard provider (react-native-keyboard-controller) learns of
   * the keyboard through a view it adds to the activity's window. The
   * companion has the keyboard in the overlay's, so the view moves there.
   */
  fun followKeyboard(from: ViewGroup, to: ViewGroup) {
    from.setOnHierarchyChangeListener(object : ViewGroup.OnHierarchyChangeListener {
      override fun onChildViewAdded(parent: View, child: View) {
        // The provider still holds on to the parent it added the view to.
        if (owns(child)) parent.post { move(child, to) }
      }

      override fun onChildViewRemoved(parent: View, child: View) = Unit
    })
  }

  private fun move(view: View, to: ViewGroup) {
    val from = view.parent as? ViewGroup ?: return
    from.removeView(view)
    to.addView(view, 0, 0)
    view.requestApplyInsets()
  }

  /** Whether a view, e.g. of a dialog the companion opened, is OpenCuria's and not the app's. */
  fun owns(view: View): Boolean {
    val own = reactHost?.currentReactContext ?: return false
    return reactContextOf(view) === own
  }

  private fun reactContextOf(view: View): Context? {
    var context: Context? = view.context
    while (context is ContextWrapper) {
      if (context is ThemedReactContext) return context.reactApplicationContext
      context = context.baseContext
    }
    // A dialog's own views come before those React Native put into it.
    if (view !is ViewGroup) return null
    return (0 until view.childCount).firstNotNullOfOrNull { reactContextOf(view.getChildAt(it)) }
  }

  fun destroy() {
    pause()
    surface?.let { current ->
      current.stop()
      current.view?.let(layer::removeView)
      current.detach()
    }
    surface = null
    reactHost?.onHostDestroy(activity)
    layer.setTouchMode(AppCompanionLayer.TouchMode.NONE)
  }

  /** Events the companion's JavaScript listens to (the runtime's native module). */
  interface Events {
    fun onCompanionOpen()
  }

  companion object {
    const val COMPONENT = "OpenCuriaAppCompanion"

    @Volatile var events: WeakReference<Events>? = null
  }
}
