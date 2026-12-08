package expo.modules.opencuriaterminal

import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class TerminalFrameTest {
  private class Cell(val foreground: Int, val background: Int, val flags: Int, val text: String)

  /** A frame as libghostty's renderer writes it (little endian). */
  private fun frame(
    cols: Int,
    rows: Int,
    cells: List<Cell>,
    magic: Int = 0x54563354,
    version: Int = 1,
    cursorX: Int = 3,
  ): ByteArray {
    val header = ByteBuffer.allocate(32).order(ByteOrder.LITTLE_ENDIAN)
    header.putInt(magic).putShort(version.toShort())
    header.putShort(cols.toShort()).putShort(rows.toShort())
    header.putShort(cursorX.toShort()).putShort(1)
    header.put(1).put(2).put(0).put(0)
    header.putInt(0xFFEEEEEE.toInt()).putInt(0xFF101010.toInt()).putInt(0xFF00FF00.toInt())
    val out = ByteArrayOutputStream()
    out.write(header.array(), 0, 30)
    for (cell in cells) {
      val text = cell.text.toByteArray(Charsets.UTF_8)
      val head = ByteBuffer.allocate(12).order(ByteOrder.LITTLE_ENDIAN)
      head.putInt(cell.foreground).putInt(cell.background)
      head.putShort(cell.flags.toShort()).putShort(text.size.toShort())
      out.write(head.array())
      out.write(text)
    }
    return out.toByteArray()
  }

  private val cells = listOf(Cell(1, 2, 0x8001, "é"), Cell(3, 4, 0, ""))

  @Test
  fun decodesTheCursorColorsAndEveryCell() {
    val decoded = TerminalFrame.decode(frame(2, 1, cells))
    assertNotNull(decoded)
    decoded!!
    assertEquals(2, decoded.cols)
    assertEquals(1, decoded.rows)
    assertEquals(3, decoded.cursorX)
    assertEquals(1, decoded.cursorY)
    assertTrue(decoded.cursorVisible)
    assertEquals(2, decoded.cursorStyle)
    assertFalse(decoded.cursorBlinking)
    assertEquals(0xFFEEEEEE.toInt(), decoded.foreground)
    assertEquals(0xFF101010.toInt(), decoded.background)
    assertEquals(0xFF00FF00.toInt(), decoded.cursorColor)
    assertArrayEquals(intArrayOf(1, 3), decoded.cellForegrounds)
    assertArrayEquals(intArrayOf(2, 4), decoded.cellBackgrounds)
    assertArrayEquals(intArrayOf(0x8001, 0), decoded.cellFlags)
    assertArrayEquals(arrayOf("é", ""), decoded.cellText)
  }

  @Test
  fun readsSizesAndPositionsAsUnsigned() {
    val decoded = TerminalFrame.decode(frame(2, 1, cells, cursorX = 40_000))
    assertEquals(40_000, decoded?.cursorX)
  }

  @Test
  fun refusesShortOrForeignData() {
    assertNull(TerminalFrame.decode(ByteArray(31)))
    // A valid header shorter than the 32 bytes of a frame is refused too.
    assertNull(TerminalFrame.decode(frame(0, 0, emptyList()).copyOf(31)))
    assertNull(TerminalFrame.decode(frame(2, 1, cells, magic = 0x12345678)))
    assertNull(TerminalFrame.decode(frame(2, 1, cells, version = 2)))
  }

  @Test
  fun refusesAFrameWithMissingCells() {
    assertNull(TerminalFrame.decode(frame(3, 1, cells)))
    val truncatedText = frame(2, 1, listOf(Cell(1, 2, 0, "abc"), Cell(3, 4, 0, "")))
    assertNull(TerminalFrame.decode(truncatedText.copyOf(30 + 12 + 1)))
  }
}
