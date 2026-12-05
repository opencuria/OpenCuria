/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** REST base URL when the server provides no runtime config (dev). */
  readonly VITE_API_BASE_URL?: string
  /** Socket.IO base URL when the server provides no runtime config (dev). */
  readonly VITE_WS_BASE_URL?: string
}
