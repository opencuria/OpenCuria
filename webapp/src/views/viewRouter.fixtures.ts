/** A memory router with the routes the sign-in views navigate between. */
import { createMemoryHistory, createRouter } from 'vue-router'

const Page = { template: '<div />' }

export async function signInRouter(path: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: Page },
      { path: '/login', component: Page },
      { path: '/create-organization', component: Page },
      { path: '/sso/callback', component: Page },
      { path: '/preview/:key', component: Page },
      { path: '/oauth/authorize', component: Page },
    ],
  })
  await router.push(path)
  return router
}
