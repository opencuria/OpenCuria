package expo.modules.opencuriaterminal

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Test

class TerminalOutputBufferTest {
  private val limit = 512 * 1024

  private fun bytes(count: Int, byte: Char) = ByteArray(count) { byte.code.toByte() }

  @Test
  fun startsEmptyAndKeepsWritesInOrder() {
    val buffer = TerminalOutputBuffer()
    assertEquals(0, buffer.data.size)
    buffer.write("ls\n".toByteArray(), reset = false)
    buffer.write("src\n".toByteArray(), reset = false)
    assertEquals("ls\nsrc\n", String(buffer.data))
  }

  @Test
  fun aResetDropsTheHistoryBeforeTheWrite() {
    val buffer = TerminalOutputBuffer()
    buffer.write("old".toByteArray(), reset = false)
    buffer.write("new".toByteArray(), reset = true)
    assertEquals("new", String(buffer.data))
  }

  @Test
  fun keepsWritesContiguousAcrossItsChunks() {
    val buffer = TerminalOutputBuffer()
    val expected = ByteArray(40_000) { (it % 97 + 32).toByte() }
    expected.toList().chunked(7_000).forEach { buffer.write(it.toByteArray(), reset = false) }
    assertArrayEquals(expected, buffer.data)
  }

  @Test
  fun keepsOnlyTheNewestHalfMebibyte() {
    val buffer = TerminalOutputBuffer()
    buffer.write(bytes(100_000, 'a'), reset = false)
    buffer.write(bytes(limit - 50_000, 'b'), reset = false)
    val data = buffer.data
    assertEquals(limit, data.size)
    assertArrayEquals(bytes(50_000, 'a'), data.copyOfRange(0, 50_000))
    assertArrayEquals(bytes(limit - 50_000, 'b'), data.copyOfRange(50_000, limit))
  }

  @Test
  fun aWriteOfTheWholeLimitReplacesTheHistory() {
    val buffer = TerminalOutputBuffer()
    buffer.write("old".toByteArray(), reset = false)
    val incoming = bytes(limit + 10, 'c')
    incoming[10] = 'd'.code.toByte()
    buffer.write(incoming, reset = false)
    val data = buffer.data
    assertEquals(limit, data.size)
    assertEquals('d'.code.toByte(), data[0])
  }

  @Test
  fun neverStartsInsideAMultiByteCharacter() {
    val buffer = TerminalOutputBuffer()
    // "aé" is 3 bytes; the trim drops "a" and the first byte of "é".
    buffer.write("aé".toByteArray(), reset = false)
    buffer.write(bytes(limit - 1, 'b'), reset = false)
    assertArrayEquals(bytes(limit - 1, 'b'), buffer.data)
  }

  @Test
  fun aLongWriteStartsAtACharacterBoundary() {
    val buffer = TerminalOutputBuffer()
    val incoming = "é".toByteArray() + bytes(limit - 1, 'c')
    buffer.write(incoming, reset = false)
    assertArrayEquals(bytes(limit - 1, 'c'), buffer.data)
  }
}
