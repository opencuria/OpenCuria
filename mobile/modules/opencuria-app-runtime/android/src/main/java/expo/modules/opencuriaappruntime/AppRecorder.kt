package expo.modules.opencuriaappruntime

import android.graphics.Bitmap
import android.view.MotionEvent
import android.view.View
import org.json.JSONObject
import java.io.File
import java.io.FileOutputStream
import java.util.concurrent.Executors
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt

/**
 * What the app companion records of the open app (`useAppRecording` in
 * JavaScript): the app's latest log lines, errors and requests, reported by
 * its inspector script ([AppInspectorModule]), and, while a recording
 * observes the app, its touches with the control under the finger and
 * frames of its windows. Coordinates are device pixels within the content.
 */
internal object AppRecorder {
  /** Receives what a recording observes; the companion's native module. */
  interface Listener {
    fun onAppTouch(event: Map<String, Any?>)
    fun onAppEvent(event: Map<String, Any?>)
    /** Something that frames cannot show came over the app or went away. */
    fun onAppCoverChange()
  }

  /** Whether a press uses the app or, kept from it, only points at something. */
  enum class TouchMode(val id: String) { USE("use"), POINT("point") }

  /** What covers the app without being part of its windows. */
  enum class Cover(val id: String) {
    KEYBOARD("keyboard"),
    /** Another app's or the system's screen, e.g. a permission or photo picker. */
    SYSTEM("system")
  }

  private const val MAX_EVENTS = 300
  private const val MAX_MESSAGE = 1000
  /** Longest side of a frame; enough to read text, small enough to upload. */
  private const val MAX_FRAME_SIDE = 1280f
  private const val JPEG_QUALITY = 72
  private const val MOVE_INTERVAL_MS = 100L
  private const val THUMB_WIDTH = 72
  private const val THUMB_HEIGHT = 160

  @Volatile var listener: Listener? = null
  private val events = ArrayDeque<Map<String, Any?>>()
  private val encoder = Executors.newSingleThreadExecutor()
  private var observing: String? = null
  private var framesDir: File? = null
  private var lastMove = 0L

  /** An event of the app's inspector script (JSON); kept and, while observing, sent on. */
  fun report(json: String) {
    val source = try {
      JSONObject(json)
    } catch (_: Exception) {
      return
    }
    val kind = source.optString("kind").takeIf { it == "log" || it == "error" || it == "network" } ?: return
    val event = buildMap<String, Any?> {
      put("t", source.optDouble("t", System.currentTimeMillis().toDouble()))
      put("kind", kind)
      source.optString("level").takeIf(String::isNotEmpty)?.let { put("level", it) }
      source.optString("message").take(MAX_MESSAGE).takeIf(String::isNotEmpty)?.let { put("message", it) }
      if (kind == "network") {
        put("method", source.optString("method").take(12))
        put("url", source.optString("url").take(500))
        if (source.has("status")) put("status", source.optInt("status"))
        if (source.has("durationMs")) put("durationMs", source.optDouble("durationMs"))
      }
    }
    record(event)
  }

  /** A fatal JavaScript error the runtime caught. */
  fun reportFatal(message: String) {
    record(
      mapOf(
        "t" to System.currentTimeMillis().toDouble(),
        "kind" to "error",
        "level" to "error",
        "message" to "Fatal: ${message.take(MAX_MESSAGE)}"
      )
    )
  }

  private fun record(event: Map<String, Any?>) {
    val observed = synchronized(events) {
      events.addLast(event)
      while (events.size > MAX_EVENTS) events.removeFirst()
      observing != null
    }
    if (observed) listener?.onAppEvent(event)
  }

  /** The kept events since [since] (epoch milliseconds). */
  fun recentEvents(since: Double): List<Map<String, Any?>> =
    synchronized(events) { events.filter { (it["t"] as? Double ?: 0.0) >= since } }

  /** A new app opened: earlier apps' events are not its own. */
  fun reset() {
    synchronized(events) {
      events.clear()
      observing = null
    }
  }

  /** Start observing for recording [id]; frames go to its own cache folder. */
  fun start(cacheDir: File, id: String) {
    require(AppSandbox.isValidId(id)) { "Invalid recording" }
    val directory = File(cacheDir, "opencuria-app-recordings/$id/frames").apply { mkdirs() }
    synchronized(events) {
      observing = id
      framesDir = directory
    }
  }

  fun stop() {
    synchronized(events) {
      observing = null
      framesDir = null
    }
  }

  val isObserving: Boolean
    get() = observing != null

  /** Whether something covers the app changed; a frame can tell from now on. */
  fun coverChanged() {
    if (isObserving) listener?.onAppCoverChange()
  }

  /** A touch, before any view handles it, in the window of [root]. */
  fun onTouch(event: MotionEvent, content: View, root: View?, mode: TouchMode) {
    if (!isObserving) return
    val phase = when (event.actionMasked) {
      MotionEvent.ACTION_DOWN -> "down"
      MotionEvent.ACTION_MOVE -> "move"
      MotionEvent.ACTION_UP -> "up"
      MotionEvent.ACTION_CANCEL -> "cancel"
      else -> return
    }
    if (phase == "move") {
      val now = System.currentTimeMillis()
      if (now - lastMove < MOVE_INTERVAL_MS) return
      lastMove = now
    }
    report(phase, event, content, root, mode)
  }

  /** A press in a window that only tells where it started, e.g. a menu's. */
  fun onPress(event: MotionEvent, content: View, root: View) {
    if (!isObserving) return
    report("down", event, content, root, TouchMode.USE)
    report("up", event, content, root, TouchMode.USE)
  }

  private fun report(phase: String, event: MotionEvent, content: View, root: View?, mode: TouchMode) {
    if (content.width == 0) return
    val (left, top) = IntArray(2).also(content::getLocationOnScreen)
    listener?.onAppTouch(
      buildMap {
        put("t", System.currentTimeMillis().toDouble())
        put("phase", phase)
        put("x", (event.rawX - left).toDouble())
        put("y", (event.rawY - top).toDouble())
        put("mode", mode.id)
        if (phase == "down" && root != null) {
          AppViewReader.describe(root, content, event.rawX, event.rawY)?.let { put("element", it) }
        }
      }
    )
  }

  /**
   * Capture the app's windows, back to front, within its [content] (main
   * thread) as frame [index]: unchanged when it matches [previousFrameId],
   * else a JPEG in the recording's folder.
   */
  fun capture(
    windows: List<AppWindow>,
    content: View,
    background: Int,
    covers: Set<Cover>,
    index: Int,
    previousFrameId: String?,
    resolve: (Map<String, Any?>) -> Unit,
    reject: (Throwable) -> Unit
  ) {
    val directory = synchronized(events) { framesDir }
    if (directory == null || windows.isEmpty() || content.width == 0 || content.height == 0) {
      reject(IllegalStateException("The app is not being recorded."))
      return
    }
    val capturedAt = System.currentTimeMillis().toDouble()
    val scale = min(1f, MAX_FRAME_SIDE / max(content.width, content.height))
    val width = max(1, (content.width * scale).roundToInt())
    val height = max(1, (content.height * scale).roundToInt())
    val layers = AppFramePainter.layers(windows, content)
    val texts = AppViewReader.visibleTexts(windows.map(AppWindow::root))
    val coveredBy = covers.map(Cover::id)
    encoder.execute {
      try {
        val bitmap = AppFramePainter.paint(layers, width, height, scale, background)
        // Texts count too: a small label that changes barely moves the pixels.
        val frameId = "${fingerprint(bitmap)}-${Integer.toHexString((texts + coveredBy).hashCode())}"
        if (frameId == previousFrameId) {
          resolve(mapOf("unchanged" to true, "capturedAt" to capturedAt))
        } else {
          val file = File(directory, "%06d.jpg".format(index))
          FileOutputStream(file).use { bitmap.compress(Bitmap.CompressFormat.JPEG, JPEG_QUALITY, it) }
          resolve(
            mapOf(
              "uri" to "file://${file.absolutePath}",
              "width" to width,
              "height" to height,
              "frameId" to frameId,
              "capturedAt" to capturedAt,
              "texts" to texts,
              "coveredBy" to coveredBy
            )
          )
        }
        bitmap.recycle()
      } catch (error: Throwable) {
        reject(error)
      }
    }
  }

  /** Coarse pixels of a frame, so anti-aliasing noise counts as unchanged. */
  private fun fingerprint(bitmap: Bitmap): String {
    val small = Bitmap.createScaledBitmap(bitmap, THUMB_WIDTH, THUMB_HEIGHT, true)
    val pixels = IntArray(THUMB_WIDTH * THUMB_HEIGHT)
    small.getPixels(pixels, 0, THUMB_WIDTH, 0, 0, THUMB_WIDTH, THUMB_HEIGHT)
    if (small !== bitmap) small.recycle()
    var hash = 1125899906842597L
    for (pixel in pixels) hash = 31 * hash + (pixel and 0xF8F8F8)
    return "${bitmap.width}x${bitmap.height}-${java.lang.Long.toHexString(hash)}"
  }

  /** Delete what recording [id] left in the cache, e.g. when it was discarded. */
  fun discard(cacheDir: File, id: String) {
    if (AppSandbox.isValidId(id)) File(cacheDir, "opencuria-app-recordings/$id").deleteRecursively()
  }
}
