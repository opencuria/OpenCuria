/** The route meta fields the router, its guard and the layout read. */
import 'vue-router'

declare module 'vue-router' {
  interface RouteMeta {
    /** Only signed-out users open the route (login, SSO callback). */
    guest?: boolean
    requiresAuth?: boolean
    /** The user needs an active organization. */
    requiresOrg?: boolean
    /** A signed-out user comes back here after the login (`loginTarget`). */
    returnAfterLogin?: boolean
    title?: string
    /** The layout hides its mobile top bar. */
    hideTopBar?: boolean
    /** The page fills the layout without padding. */
    fullBleed?: boolean
  }
}
