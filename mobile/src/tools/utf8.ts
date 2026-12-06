/** Shared by the terminal (PTY bytes) and the file viewer. */
/**
 * Base64 <-> UTF-8 for the PTY wire format. Output arrives as arbitrary byte
 * chunks, so the decoder keeps an incomplete multi-byte sequence until the
 * next chunk instead of emitting replacement characters mid-character.
 * Self-contained: Hermes does not guarantee `TextDecoder`.
 */

const ALPHABET =
  "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
const LOOKUP = new Uint8Array(256).fill(255);
for (let index = 0; index < ALPHABET.length; index += 1)
  LOOKUP[ALPHABET.charCodeAt(index)] = index;
LOOKUP["-".charCodeAt(0)] = 62;
LOOKUP["_".charCodeAt(0)] = 63;

/** Decode base64 (whitespace and padding tolerated) into bytes. */
export function base64ToBytes(input: string): Uint8Array {
  const bytes = new Uint8Array(Math.floor((input.length * 3) / 4) + 3);
  let length = 0;
  let buffer = 0;
  let bits = 0;
  for (let index = 0; index < input.length; index += 1) {
    const value = LOOKUP[input.charCodeAt(index)] ?? 255;
    if (value === 255) continue;
    buffer = (buffer << 6) | value;
    bits += 6;
    if (bits >= 8) {
      bits -= 8;
      bytes[length++] = (buffer >> bits) & 0xff;
    }
  }
  return bytes.subarray(0, length);
}

/** The base64 symbol of the six bits of `value` above `shift`. */
function symbol(value: number, shift: number): string {
  return ALPHABET.charAt((value >> shift) & 63);
}

/**
 * Encode bytes as standard padded base64.
 * @internal Exported for its tests.
 */
export function bytesToBase64(bytes: Uint8Array): string {
  let output = "";
  for (let index = 0; index < bytes.length; index += 3) {
    const rest = bytes.length - index;
    const value =
      ((bytes[index] ?? 0) << 16) |
      ((bytes[index + 1] ?? 0) << 8) |
      (bytes[index + 2] ?? 0);
    output +=
      symbol(value, 18) +
      symbol(value, 12) +
      (rest > 1 ? symbol(value, 6) : "=") +
      (rest > 2 ? symbol(value, 0) : "=");
  }
  return output;
}

/**
 * The code point at `index` and the UTF-16 units it spans; lone surrogates
 * become U+FFFD.
 */
function codePointAt(text: string, index: number): [number, number] {
  const code = text.charCodeAt(index);
  if (code < 0xd800 || code > 0xdfff) return [code, 1];
  const next = text.charCodeAt(index + 1);
  if (code <= 0xdbff && next >= 0xdc00 && next <= 0xdfff)
    return [0x10000 + ((code - 0xd800) << 10) + (next - 0xdc00), 2];
  return [0xfffd, 1];
}

function appendUtf8(bytes: number[], code: number): void {
  if (code < 0x80) bytes.push(code);
  else if (code < 0x800) bytes.push(0xc0 | (code >> 6), 0x80 | (code & 63));
  else if (code < 0x10000)
    bytes.push(
      0xe0 | (code >> 12),
      0x80 | ((code >> 6) & 63),
      0x80 | (code & 63),
    );
  else
    bytes.push(
      0xf0 | (code >> 18),
      0x80 | ((code >> 12) & 63),
      0x80 | ((code >> 6) & 63),
      0x80 | (code & 63),
    );
}

/**
 * UTF-8 bytes of a JavaScript string (lone surrogates become U+FFFD).
 * @internal Exported for its tests.
 */
export function utf8Encode(text: string): Uint8Array {
  const bytes: number[] = [];
  for (let index = 0; index < text.length; ) {
    const [code, units] = codePointAt(text, index);
    appendUtf8(bytes, code);
    index += units;
  }
  return Uint8Array.from(bytes);
}

/** Terminal input as the base64 UTF-8 payload the PTY expects. */
export function encodeTerminalInput(text: string): string {
  return bytesToBase64(utf8Encode(text));
}

/** Expected length of a UTF-8 sequence from its lead byte; 0 if invalid. */
function sequenceLength(lead: number): number {
  if (lead < 0x80) return 1;
  if (lead >= 0xc2 && lead <= 0xdf) return 2;
  if (lead >= 0xe0 && lead <= 0xef) return 3;
  if (lead >= 0xf0 && lead <= 0xf4) return 4;
  return 0;
}

const isContinuation = (byte: number) => (byte & 0xc0) === 0x80;

/** The code point of the sequence at `index`, or null if it is malformed. */
function sequenceAt(
  bytes: Uint8Array,
  index: number,
  length: number,
): number | null {
  let code = (bytes[index] ?? 0) & (0xff >> (length + 1));
  for (let next = 1; next < length; next += 1) {
    const byte = bytes[index + next];
    if (byte === undefined || !isContinuation(byte)) return null;
    code = (code << 6) | (byte & 63);
  }
  return code;
}

interface Decoded {
  text: string;
  /** Bytes the text came from. */
  used: number;
}

const REPLACEMENT: Decoded = { text: "\uFFFD", used: 1 };

/** The character at `index`, or null to wait for the rest of its bytes. */
function decodeAt(bytes: Uint8Array, index: number): Decoded | null {
  const lead = bytes[index] ?? 0;
  const length = sequenceLength(lead);
  if (length === 1) return { text: String.fromCharCode(lead), used: 1 };
  if (length === 0) return REPLACEMENT;
  // Keep a sequence split across chunks only if it is valid so far.
  if (
    index + length > bytes.length &&
    bytes.subarray(index + 1).every(isContinuation)
  )
    return null;
  const code = sequenceAt(bytes, index, length);
  if (code === null) return REPLACEMENT;
  return { text: String.fromCodePoint(code), used: length };
}

/** Streaming UTF-8 decoder: `decode(chunk)` returns the complete characters. */
export function createUtf8StreamDecoder(): {
  decode: (bytes: Uint8Array) => string;
  reset: () => void;
} {
  let pending: number[] = [];
  return {
    reset() {
      pending = [];
    },
    decode(chunk) {
      const bytes = pending.length
        ? Uint8Array.from([...pending, ...chunk])
        : chunk;
      pending = [];
      let output = "";
      let index = 0;
      while (index < bytes.length) {
        const decoded = decodeAt(bytes, index);
        if (!decoded) {
          pending = Array.from(bytes.subarray(index));
          break;
        }
        output += decoded.text;
        index += decoded.used;
      }
      return output;
    },
  };
}
