/** Skills picked for the next run, shown as chips above the composer text. */
import { computed, ref } from 'vue'
import type { SelectableSkill } from '@opencuria/chat-core/plugins'

export function useComposerSkills(options: () => SelectableSkill[] | undefined, initial: string[]) {
  const selectedSkillIds = ref<string[]>([...initial])
  const selectedSkills = computed(() =>
    (options() ?? []).filter((skill) => selectedSkillIds.value.includes(skill.id)),
  )

  /** Add every id that is not selected yet, keeping the order of the selection. */
  function addSkills(ids: string[]): void {
    const missing = ids.filter((id) => !selectedSkillIds.value.includes(id))
    if (missing.length) selectedSkillIds.value = [...selectedSkillIds.value, ...missing]
  }

  function addSkill(id: string): void {
    addSkills([id])
  }

  function removeSkill(id: string): void {
    selectedSkillIds.value = selectedSkillIds.value.filter((skillId) => skillId !== id)
  }

  return { selectedSkillIds, selectedSkills, addSkill, addSkills, removeSkill }
}
