/**
 * Where a sign-in continues: back to the page that asked for it, if it is one
 * of ours that may, else home. A web preview's entry page, an app's consent
 * page and an invitation send signed-out users through the login (password or
 * SSO) this way; any other target, other sites included, lands on the home page.
 */

/** Pages that get the user back after the login. */
const RETURN_PAGES: readonly RegExp[] = [
  /^\/preview\/[a-z0-9]+(-\d+)?(\?|$)/,
  /^\/oauth\/authorize\?[^#\\]*$/,
  /^\/invite\/[A-Za-z0-9_-]+$/,
]

/** The page to open after the login for the `next` it was asked with. */
export function loginTarget(next: unknown): string {
  return typeof next === 'string' && RETURN_PAGES.some((page) => page.test(next)) ? next : '/'
}
