/** Escape sequences for a terminal emulator whose shell is gone. */

/**
 * Leaves the alternate screen and ends colours, a hidden cursor, mouse and
 * paste modes. The cursor stays behind the last output: leaving the alternate
 * screen restores a saved position, so the sequence saves one first (inside
 * the alternate screen that changes nothing).
 */
export const PLAIN_SCREEN =
  '\x1b[?1049h\x1b[?1049l\x1b[!p\x1b[0m\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?2004l'
