/** The skills a composer offers: loaded with its page and again after an interruption. */
import { computed, onMounted, onUnmounted } from 'vue'
import { onReconnect } from '@/services/socket'
import { useSkillStore } from '@/stores/skills'

export function useSelectableSkills() {
  const store = useSkillStore()
  let release: (() => void) | undefined

  function load(): void {
    void store.fetchSkills()
  }

  onMounted(() => {
    load()
    release = onReconnect(load)
  })
  onUnmounted(() => {
    release?.()
  })

  return computed(() => store.skills)
}
