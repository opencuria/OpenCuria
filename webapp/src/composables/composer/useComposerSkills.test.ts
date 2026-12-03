import { describe, expect, it } from 'vitest'
import type { SelectableSkill } from '@opencuria/chat-core/plugins'
import { useComposerSkills } from './useComposerSkills'

function skill(id: string): SelectableSkill {
  return {
    id,
    name: id,
    description: '',
    plugin_id: 'plugin',
    plugin_name: 'Plugin',
    scope: 'personal',
  }
}

const skills = [skill('review'), skill('deploy')]

describe('useComposerSkills', () => {
  it('adds each skill once, removes skills and lists the selected options', () => {
    const picked = useComposerSkills(() => skills, ['deploy'])
    picked.addSkill('review')
    picked.addSkill('review')
    expect(picked.selectedSkillIds.value).toEqual(['deploy', 'review'])
    expect(picked.selectedSkills.value.map((skill) => skill.id)).toEqual(['review', 'deploy'])

    picked.removeSkill('deploy')
    picked.addSkills(['review', 'missing'])
    expect(picked.selectedSkillIds.value).toEqual(['review', 'missing'])
    expect(picked.selectedSkills.value.map((skill) => skill.id)).toEqual(['review'])
  })

  it('selects nothing without skill options', () => {
    const picked = useComposerSkills(() => undefined, ['review'])
    expect(picked.selectedSkills.value).toEqual([])
  })
})
