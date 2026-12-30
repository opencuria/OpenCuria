package expo.modules.opencuriaappruntime

import android.view.WindowManager.LayoutParams
import org.junit.Assert.assertEquals
import org.junit.Test

class AppWindowsTest {
  private val activity = Any()
  private val base = PlacedWindow("base", LayoutParams.TYPE_BASE_APPLICATION, activity, activity)

  /** A dialog belongs to its activity; popups belong to the dialog's own token. */
  private fun dialog(name: String, owner: Any = activity) =
    PlacedWindow(name, LayoutParams.TYPE_APPLICATION, owner, "$name's own")

  private fun menu(name: String, of: PlacedWindow<String>) =
    PlacedWindow(name, LayoutParams.TYPE_APPLICATION_PANEL, of.token, "$name's own")

  @Test
  fun `dialogs lie above the activity's window in the order they were added`() {
    // Android does not promise the activity's window comes first.
    val windows = listOf(dialog("sheet"), base, dialog("alert"))
    assertEquals(listOf("base", "sheet", "alert"), stackedWindows(windows, activity))
  }

  @Test
  fun `a popup lies right above the window it belongs to`() {
    val sheet = dialog("sheet")
    val baseMenu = menu("base menu", base)
    val sheetMenu = menu("sheet menu", sheet)
    val windows = listOf(base, sheet, sheetMenu, baseMenu, menu("submenu", sheetMenu))
    assertEquals(
      listOf("base", "base menu", "sheet", "sheet menu", "submenu"),
      stackedWindows(windows, activity)
    )
  }

  @Test
  fun `windows of other activities are left out`() {
    val other = Any()
    val otherBase = PlacedWindow("other base", LayoutParams.TYPE_BASE_APPLICATION, other, other)
    val windows = listOf(otherBase, base, dialog("other sheet", other), menu("other menu", otherBase))
    assertEquals(listOf("base"), stackedWindows(windows, activity))
  }

  @Test
  fun `there are no windows before the activity has one`() {
    assertEquals(emptyList<String>(), stackedWindows(listOf(base), null))
  }

  @Test
  fun `only dialogs added after the overlay cover it`() {
    val overlay = dialog("overlay")
    val later = dialog("alert")
    val windows = listOf(
      base, dialog("sheet"), overlay, menu("menu", base), later, dialog("elsewhere", Any())
    )
    assertEquals(listOf("alert"), windowsAbove(windows, "overlay", activity))
    assertEquals(emptyList<String>(), windowsAbove(windows, "alert", activity))
  }

  @Test
  fun `nothing covers a window that does not show`() {
    assertEquals(emptyList<String>(), windowsAbove(listOf(base, dialog("sheet")), "overlay", activity))
  }
}
