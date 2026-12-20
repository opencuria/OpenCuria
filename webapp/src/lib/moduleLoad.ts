/**
 * Lazily loaded code (pages, settings tabs, panels, dialogs) fails to load when
 * the network drops or an update replaced the files of the running version;
 * only loading the page anew helps then.
 */

/**
 * Browsers' messages when a lazily loaded module cannot be fetched (Chromium,
 * Firefox, Safari), and Vite's when the module's stylesheet cannot.
 */
const MODULE_LOAD_FAILURE =
  /dynamically imported module|Importing a module script failed|Unable to preload CSS/

/** Whether `error` says that lazily loaded code did not load. */
export function isModuleLoadFailure(error: unknown): error is Error {
  return error instanceof Error && MODULE_LOAD_FAILURE.test(error.message)
}
