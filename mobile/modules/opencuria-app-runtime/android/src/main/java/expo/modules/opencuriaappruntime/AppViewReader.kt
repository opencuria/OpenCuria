package expo.modules.opencuriaappruntime

import android.graphics.PixelFormat
import android.graphics.Rect
import android.view.View
import android.view.ViewGroup
import android.widget.AbsListView
import android.widget.AdapterView
import android.widget.TextView
import com.facebook.react.R as ReactR
import kotlin.math.roundToInt

/** Reads what the views of the open app show: the control under a finger and the texts on screen. */
internal object AppViewReader {
  private const val MAX_TEXTS = 40
  private const val MAX_TEXT = 120
  /** Texts looked at before the first [MAX_TEXTS] in reading order are kept. */
  private const val MAX_FOUND = 400
  /** Texts this close in height count as one line. */
  private const val LINE_HEIGHT = 8
  private val INTERACTIVE_ROLES = setOf(
    "button", "link", "imagebutton", "togglebutton", "checkbox", "switch", "radio",
    "tab", "menuitem", "search", "adjustable", "combobox", "spinbutton"
  )
  private val SCROLLERS = listOf("ScrollView", "RecyclerView", "ViewPager", "ListView")
  private val textGetters = HashMap<Class<*>, java.lang.reflect.Method?>()

  /**
   * The control under a point (screen pixels) in the window of [root]: role,
   * texts, testID and bounds within [content].
   */
  fun describe(root: View, content: View, rawX: Float, rawY: Float): Map<String, Any?>? {
    // Visible rectangles are relative to the window.
    val (left, top) = IntArray(2).also(root::getLocationOnScreen)
    val hit = deepest(root, rawX.roundToInt() - left, rawY.roundToInt() - top) ?: return null
    var testId: String? = null
    var label: String? = null
    var interactive: View? = null
    var view: View? = hit
    while (view != null) {
      if (testId == null) testId = (view.getTag(ReactR.id.react_test_id) as? String)?.takeIf(String::isNotBlank)
      if (label == null) label = view.contentDescription?.toString()?.takeIf(String::isNotBlank)
      if (interactive == null && isInteractive(view)) interactive = view
      if (view === root) break
      view = view.parent as? View
    }
    val target = interactive ?: hit
    val text = (textOf(target) ?: textsUnder(target).joinToString(" ")).take(MAX_TEXT)
    val origin = IntArray(2).also(content::getLocationOnScreen)
    val location = IntArray(2).also(target::getLocationOnScreen)
    return buildMap {
      (roleOf(target) ?: if (textOf(target) != null) "text" else null)?.let { put("role", it) }
      label?.let { put("label", it.take(MAX_TEXT)) }
      text.takeIf(String::isNotBlank)?.let { put("text", it) }
      testId?.let { put("test_id", it.take(MAX_TEXT)) }
      put("type", target.javaClass.simpleName)
      put("interactive", interactive != null)
      put(
        "bounds",
        listOf(
          (location[0] - origin[0]).toDouble(),
          (location[1] - origin[1]).toDouble(),
          target.width.toDouble(),
          target.height.toDouble()
        )
      )
    }
  }

  private fun deepest(view: View, x: Int, y: Int): View? {
    if (!view.isShown) return null
    val bounds = Rect()
    if (!view.getGlobalVisibleRect(bounds) || !bounds.contains(x, y)) return null
    if (view is ViewGroup) {
      for (index in view.childCount - 1 downTo 0) {
        deepest(view.getChildAt(index), x, y)?.let { return it }
      }
    }
    return view
  }

  private fun roleOf(view: View): String? {
    val tagged = (view.getTag(ReactR.id.accessibility_role) ?: view.getTag(ReactR.id.role))
      ?.toString()?.lowercase()?.replace("_", "")
    if (!tagged.isNullOrBlank() && tagged != "none") return tagged
    val className = view.accessibilityClassName?.toString() ?: return null
    return when {
      className.endsWith("Button") -> "button"
      className.endsWith("EditText") -> "textfield"
      className.endsWith("ImageView") -> "image"
      view.parent is AbsListView -> "listitem"
      else -> null
    }
  }

  /**
   * React Native views that take taps are focusable (`accessible`) or have a
   * tap role. Scroll containers are focusable too, but only scroll. The rows
   * of a list, e.g. a menu's entries, leave their taps to it.
   */
  private fun isInteractive(view: View): Boolean {
    if (roleOf(view) in INTERACTIVE_ROLES) return true
    val name = view.javaClass.simpleName
    if (SCROLLERS.any(name::contains)) return false
    if (view.isClickable || view.parent is AdapterView<*>) return true
    return view is ViewGroup && view.isFocusable && textOf(view) == null
  }

  /** Text of a text view; React Native's prepared-layout text exposes `getText()`. */
  private fun textOf(view: View): String? {
    if (view is TextView) return view.text?.toString()?.trim()?.takeIf(String::isNotEmpty)
    if (!view.javaClass.name.contains("Text")) return null
    val getter = textGetters.getOrPut(view.javaClass) {
      try {
        view.javaClass.getMethod("getText").takeIf {
          CharSequence::class.java.isAssignableFrom(it.returnType)
        }
      } catch (_: NoSuchMethodException) {
        null
      }
    }
    return try {
      (getter?.invoke(view) as? CharSequence)?.toString()?.trim()?.takeIf(String::isNotEmpty)
    } catch (_: Exception) {
      null
    }
  }

  private fun textsUnder(view: View, into: MutableList<String> = mutableListOf()): List<String> {
    if (into.size >= 8 || !view.isShown) return into
    val text = textOf(view)
    if (text != null) {
      into += text
      return into
    }
    if (view is ViewGroup) for (index in 0 until view.childCount) textsUnder(view.getChildAt(index), into)
    return into
  }

  /**
   * Texts the user can see in the windows (back to front), those of the front
   * window first, each window's in reading order. Texts behind something
   * opaque, e.g. under a sheet, do not count.
   */
  fun visibleTexts(windows: List<View>): List<String> {
    val covered = mutableListOf<Rect>()
    return windows.asReversed()
      .flatMap { root -> textsInWindow(root, covered) }
      .distinct()
      .take(MAX_TEXTS)
  }

  /** From the front to the back, so [covered] holds what lies in front. */
  private fun textsInWindow(root: View, covered: MutableList<Rect>): List<String> {
    val (left, top) = IntArray(2).also(root::getLocationOnScreen)
    val found = mutableListOf<Pair<Rect, String>>()
    fun walk(view: View, solid: Boolean) {
      if (found.size >= MAX_FOUND || view.visibility != View.VISIBLE || view.alpha == 0f) return
      val bounds = Rect()
      if (!view.getGlobalVisibleRect(bounds)) return
      bounds.offset(left, top)
      val isSolid = solid && view.alpha == 1f
      val text = textOf(view)
      if (text != null) {
        if (covered.none { it.contains(bounds) }) {
          found += bounds to text.replace(Regex("\\s+"), " ").take(MAX_TEXT)
        }
      } else if (view is ViewGroup) {
        for (index in view.childCount - 1 downTo 0) walk(view.getChildAt(index), isSolid)
      }
      @Suppress("DEPRECATION") // Still what tells whether a background is see-through.
      if (isSolid && view.background?.opacity == PixelFormat.OPAQUE) covered += bounds
    }
    walk(root, true)
    return found
      .sortedWith(compareBy({ it.first.top / LINE_HEIGHT }, { it.first.left }))
      .map { it.second }
  }
}
