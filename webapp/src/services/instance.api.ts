/** The installation: its version and the hint at a newer one. */
import { createInstanceApi } from '@opencuria/client/settings'
import { getApiClient } from './api'

export const {
  version: getServerVersion,
  getUpdate: getInstanceUpdate,
  changeUpdate: changeInstanceUpdate,
} = createInstanceApi(getApiClient)
