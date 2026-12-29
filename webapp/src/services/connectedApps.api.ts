/** Apps connected through OAuth, the MCP endpoint they use and app consent. */

import { createConnectedAppsApi } from '@opencuria/client/settings'
import { getApiClient } from './api'

export const {
  list: listConnectedApps,
  revoke: revokeConnectedApp,
  consent: getConsent,
  decide: decideConsent,
} = createConnectedAppsApi(getApiClient)
