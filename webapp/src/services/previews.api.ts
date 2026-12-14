/**
 * Web previews of workspace processes (REST).
 */
import { createPreviewsApi } from '@opencuria/client/previews'
import { getApiClient } from './api'

const previews = createPreviewsApi(getApiClient)

/** The preview of a persistent process (UUID or name), assigned on first use. */
export const openPreview = previews.open
/** A single-use URL that logs this browser into a preview at `path`. */
export const previewEntry = previews.entry
