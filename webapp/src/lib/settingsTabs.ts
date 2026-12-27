/** Shared helpers for the global Settings sheet. */

/** Window event that opens Settings with context IDs (never a workspace form payload). */
export const OPEN_SETTINGS_EVENT = 'opencuria:open-settings'
export const CLOSE_SETTINGS_EVENT = 'opencuria:close-settings'
/** Window event fired after the sheet closed, so views can reload what Settings may change. */
export const SETTINGS_CLOSED_EVENT = 'opencuria:settings-closed'

/** Query param on `/` that opens the sheet via deep-link (`/?settings=<tab>`). */
export const SETTINGS_QUERY_PARAM = 'settings'

const SETTINGS_TABS = [
  'account',
  'general',
  'members',
  'provider',
  'agents',
  'credentials',
  'plugins',
  'api-keys',
  'connected-apps',
  'images',
  'runners',
  'credential-services',
  'image-definitions',
  'windows',
  'instance',
] as const

export type SettingsTabId = (typeof SETTINGS_TABS)[number]

/** Resolve event or deep-link input to a current tab, defaulting to General. */
export function resolveSettingsTab(tab: unknown): SettingsTabId {
  return SETTINGS_TABS.find((id) => id === tab) ?? 'general'
}

/** The page at `href` with the deep link that opens the sheet on `tab`. */
export function settingsTabHref(tab: SettingsTabId, href: string): string {
  const url = new URL(href)
  url.searchParams.set(SETTINGS_QUERY_PARAM, tab)
  return url.href
}
