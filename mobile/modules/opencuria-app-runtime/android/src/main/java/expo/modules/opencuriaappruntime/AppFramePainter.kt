package expo.modules.opencuriaappruntime

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Rect
import android.graphics.RectF
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.view.PixelCopy
import android.view.SurfaceView
import android.view.View
import android.view.ViewGroup
import android.view.Window
import android.view.WindowManager.LayoutParams
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.math.max
import kotlin.math.roundToInt

/**
 * Paints the open app as the user sees it: its windows from back to front,
 * each with the shade it puts over those behind it. Pixels come from what the
 * windows really drew (`PixelCopy`), so videos, blur and shadows are included.
 */
internal object AppFramePainter {
  private const val COPY_TIMEOUT_MS = 1_000L
  private val BLACK = Paint().apply { color = Color.BLACK }
  private val main = Handler(Looper.getMainLooper())

  /** A window with its place in the frame, read on the main thread. */
  class Layer(
    val view: View,
    val window: Window?,
    val bounds: Rect,
    val alpha: Float,
    val shade: Float,
    val surfaces: List<Surface>
  )

  /** A `SurfaceView` (video, camera, map): it draws behind a hole in its window. */
  class Surface(val view: SurfaceView, val bounds: Rect)

  /** Main thread: what [paint] copies, relative to [content]. */
  fun layers(windows: List<AppWindow>, content: View): List<Layer> {
    val (left, top) = IntArray(2).also(content::getLocationOnScreen)
    return windows.map { window ->
      val params = window.params
      val bounds = window.bounds.apply { offset(-left, -top) }
      Layer(
        view = window.root,
        window = window.window,
        bounds = bounds,
        alpha = params.alpha,
        shade = if (params.flags and LayoutParams.FLAG_DIM_BEHIND != 0) params.dimAmount else 0f,
        surfaces = mutableListOf<Surface>().also { collectSurfaces(window.root, bounds, it) }
      )
    }
  }

  private fun collectSurfaces(view: View, window: Rect, into: MutableList<Surface>) {
    if (view.visibility != View.VISIBLE || view.width == 0 || view.height == 0) return
    if (view is SurfaceView && view.holder.surface.isValid) {
      val (left, top) = IntArray(2).also(view::getLocationInWindow)
      into += Surface(
        view,
        Rect(left, top, left + view.width, top + view.height).apply { offset(window.left, window.top) }
      )
    }
    if (view is ViewGroup) for (index in 0 until view.childCount) collectSurfaces(view.getChildAt(index), window, into)
  }

  /**
   * Any thread but the main one, which hands over the copies: paint [layers]
   * scaled onto [background]. Fails when the app's own window has no pixels.
   */
  fun paint(layers: List<Layer>, width: Int, height: Int, scale: Float, background: Int): Bitmap {
    val image = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
    val canvas = Canvas(image)
    canvas.drawColor(background)
    layers.forEachIndexed { index, layer ->
      canvas.drawColor(Color.argb((layer.shade * 255).roundToInt(), 0, 0, 0))
      for (surface in layer.surfaces) {
        // What a surface leaves empty is black, e.g. a video that has not started.
        canvas.drawRect(surface.bounds.scaled(scale), BLACK)
        val pixels = bitmapFor(surface.bounds, scale)
        if (copySurface(surface.view, pixels)) canvas.draw(pixels, surface.bounds, scale, 1f)
      }
      val pixels = bitmapFor(layer.bounds, scale)
      if (copyWindow(layer, pixels) || drawViews(layer, pixels)) {
        canvas.draw(pixels, layer.bounds, scale, layer.alpha)
      } else {
        // Dialogs and menus may close meanwhile; the app itself has to be there.
        check(index > 0) { "The app's window has nothing to copy." }
      }
    }
    return image
  }

  private fun bitmapFor(bounds: Rect, scale: Float) = Bitmap.createBitmap(
    max(1, (bounds.width() * scale).roundToInt()),
    max(1, (bounds.height() * scale).roundToInt()),
    Bitmap.Config.ARGB_8888
  )

  private fun Rect.scaled(scale: Float) = RectF(left * scale, top * scale, right * scale, bottom * scale)

  private fun Canvas.draw(pixels: Bitmap, bounds: Rect, scale: Float, alpha: Float) {
    val paint = Paint().apply { this.alpha = (alpha * 255).roundToInt() }
    drawBitmap(pixels, bounds.left * scale, bounds.top * scale, paint)
  }

  private fun copyWindow(layer: Layer, into: Bitmap): Boolean {
    val area = Rect(0, 0, layer.bounds.width(), layer.bounds.height())
    return when {
      layer.window != null && Build.VERSION.SDK_INT >= Build.VERSION_CODES.O ->
        copied { done -> PixelCopy.request(layer.window, area, into, done, main) }
      Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE ->
        copied { done ->
          val request = PixelCopy.Request.Builder.ofWindow(layer.view)
            .setSourceRect(area)
            .setDestinationBitmap(into)
            .build()
          PixelCopy.request(request, Runnable::run) { done.onPixelCopyFinished(it.status) }
        }
      else -> false
    }
  }

  private fun copySurface(view: SurfaceView, into: Bitmap): Boolean =
    copied { done -> PixelCopy.request(view, into, done, main) }

  private fun copied(request: (PixelCopy.OnPixelCopyFinishedListener) -> Unit): Boolean {
    var status = PixelCopy.ERROR_UNKNOWN
    return awaited { done ->
      try {
        request { status = it; done() }
      } catch (_: IllegalArgumentException) {
        done() // The window or surface is gone.
      }
    } && status == PixelCopy.SUCCESS
  }

  /** Older Android versions, menus before Android 14 and hidden windows: draw the views again, without their surfaces. */
  private fun drawViews(layer: Layer, into: Bitmap): Boolean {
    var drawn = false
    return awaited { done ->
      main.post {
        try {
          val canvas = Canvas(into)
          canvas.scale(into.width / layer.bounds.width().toFloat(), into.height / layer.bounds.height().toFloat())
          layer.view.draw(canvas)
          drawn = true
        } catch (_: RuntimeException) {
          // E.g. bitmaps that only the graphics hardware can draw.
        }
        done()
      }
    } && drawn
  }

  private fun awaited(start: (done: () -> Unit) -> Unit): Boolean {
    val latch = CountDownLatch(1)
    start(latch::countDown)
    return latch.await(COPY_TIMEOUT_MS, TimeUnit.MILLISECONDS)
  }
}
