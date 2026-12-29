/**
 * Components whose code loads when they are first shown, and what the user
 * sees when it does not load. Vue's `defineAsyncComponent` alone renders
 * nothing then; every lazily loaded component goes through this module
 * (eslint.shared.ts bans the call elsewhere).
 */
import { defineAsyncComponent, h, type AsyncComponentLoader, type Component } from 'vue'
import LazyLoadError from './LazyLoadError.vue'
import { isModuleLoadFailure } from '@/lib/moduleLoad'
import { useNotificationStore } from '@/stores/notifications'

/** The page the user is on, which loads anew what did not load. */
function currentHref(): string {
  return window.location.href
}

/**
 * Tell the user that `title`'s target did not open. Code that did not load
 * gets a Reload action that loads `href` anew; other failures can be retried.
 */
export function notifyOpenFailure(
  title: string,
  error: unknown,
  href: string,
  duration = 15000,
): void {
  const notifications = useNotificationStore()
  if (!isModuleLoadFailure(error)) {
    notifications.error(title, 'Please try again.')
    return
  }
  notifications.add('error', title, {
    message: 'Its code did not load. Check your connection and reload.',
    duration,
    action: {
      label: 'Reload',
      onClick: () => {
        window.location.assign(href)
      },
    },
  })
}

/**
 * A view that loads its code on first render. A failed load shows in its
 * place with a Reload button that opens `reloadHref()` (default: this page).
 */
export function lazyComponent<T extends Component>(
  loader: AsyncComponentLoader<T>,
  reloadHref: () => string = currentHref,
): T {
  return defineAsyncComponent({
    loader,
    errorComponent: (props: { error: unknown }) =>
      h(LazyLoadError, {
        error: props.error,
        onReload: () => {
          window.location.assign(reloadHref())
        },
      }),
  })
}

/**
 * A dialog that loads its code when it first opens. It has no place of its
 * own on the page, so a failed load is reported as a notice instead.
 */
export function lazyDialog<T extends Component>(loader: AsyncComponentLoader<T>): T {
  return defineAsyncComponent({
    loader,
    onError: (error, _retry, fail) => {
      notifyOpenFailure('Could not open the dialog', error, currentHref())
      fail()
    },
  })
}
