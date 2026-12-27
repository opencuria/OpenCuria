/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** REST base URL when the server provides no runtime config (dev). */
  readonly VITE_API_BASE_URL?: string
  /** Socket.IO base URL when the server provides no runtime config (dev). */
  readonly VITE_WS_BASE_URL?: string
  /** The release this build belongs to (Dockerfile); absent in development. */
  readonly VITE_OPENCURIA_VERSION?: string
}

/**
 * Every window carries the constructors of its own realm: an iframe's
 * `contentWindow.HTMLElement` is not the parent's, and `instanceof` checks of
 * the frame's nodes need the frame's classes. lib.dom types them only on
 * `globalThis`; these are the ones the webapp reads from other windows.
 */
interface Window {
  readonly Blob: typeof Blob
  readonly ClipboardItem: typeof ClipboardItem
  readonly Element: typeof Element
  readonly Event: typeof Event
  readonly HTMLElement: typeof HTMLElement
  readonly KeyboardEvent: typeof KeyboardEvent
  readonly SVGElement: typeof SVGElement
  readonly XMLHttpRequest: typeof XMLHttpRequest
}
