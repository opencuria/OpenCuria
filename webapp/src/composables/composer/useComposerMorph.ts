/**
 * Home → chat entrance of the composer: FLIP-morph its card from the armed
 * home position (centered, narrower) to the chat position (bottom, full
 * width), and fly a sent prompt's bubble from the composer text.
 */
import { ref } from 'vue'
import type { Ref } from 'vue'
import { COMPOSER_MORPH_MS, consumeComposerTransition } from '@/lib/composerTransition'
import { armPromptTransition } from '@/lib/promptTransition'

const EASING = 'cubic-bezier(0.22, 0.61, 0.21, 1)'

/** `container` holds the composer section (its card and text field). */
export function useComposerMorph(container: Ref<HTMLElement | null>) {
  /** True while the entrance animation plays. */
  const entering = ref(false)

  function find(selector: string): HTMLElement | null {
    return container.value?.querySelector<HTMLElement>(selector) ?? null
  }

  function animate(card: HTMLElement, from: DOMRect, dx: number, dy: number): void {
    entering.value = true
    card.style.transition = 'none'
    card.style.transform = `translate(${String(dx)}px, ${String(dy)}px)`
    card.style.width = `${String(from.width)}px`
    // Force reflow so the start state is applied before the transition begins.
    card.getBoundingClientRect()
    requestAnimationFrame(() => {
      card.style.transition = `transform ${String(COMPOSER_MORPH_MS)}ms ${EASING}, width ${String(COMPOSER_MORPH_MS)}ms ${EASING}`
      card.style.transform = ''
      card.style.width = ''
      window.setTimeout(() => {
        card.style.transition = ''
        entering.value = false
      }, COMPOSER_MORPH_MS + 60)
    })
  }

  /** Call synchronously in onMounted so the first paint shows the start state. */
  function start(): void {
    const from = consumeComposerTransition()
    if (!from) return
    const card = find('[data-testid="composer-card"]')
    if (!card) return
    const target = card.getBoundingClientRect()
    const dx = from.left - target.left
    const dy = from.top - target.top
    const dw = from.width - target.width
    if (Math.abs(dx) < 1 && Math.abs(dy) < 1 && Math.abs(dw) < 1) return
    animate(card, from, dx, dy)
  }

  /** Fly the next prompt's bubble from the composer text. */
  function armPrompt(): void {
    armPromptTransition(find('[data-testid="composer-textarea"]')?.getBoundingClientRect())
  }

  return { entering, start, armPrompt }
}
