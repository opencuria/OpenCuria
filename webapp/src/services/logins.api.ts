/**
 * Test logins of the workspace's apps and the desktop browser's login menu (REST).
 */
import { createLoginsApi } from '@opencuria/client/logins'
import { getApiClient } from './api'

const logins = createLoginsApi(getApiClient)

/** Every repository's test logins, with the entries that were skipped. */
export const workspaceTestLogins = logins.workspace
/** The test logins of the workspace port a preview page shows. */
export const previewTestLogins = logins.preview
/** The test and website logins that fit the desktop browser's active tab. */
export const desktopLogins = logins.desktop
/** Fill a login into the desktop browser's active tab; agents wait meanwhile. */
export const fillDesktopLogin = logins.fillDesktop
