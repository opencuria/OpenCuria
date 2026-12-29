import { describe, expect, it } from 'vitest'
import { MEMBER_ROLES, memberRole } from './memberRoles'

describe('memberRoles', () => {
  it('offers member first, then admin, each explained', () => {
    expect(MEMBER_ROLES.map((role) => role.value)).toEqual(['member', 'admin'])
    expect(MEMBER_ROLES.every((role) => role.label && role.description)).toBe(true)
  })

  it.each([
    ['admin', 'admin'],
    ['member', 'member'],
    ['owner', undefined],
    [undefined, undefined],
    [1, undefined],
  ])('reads %j as %j', (value, expected) => {
    expect(memberRole(value)).toBe(expected)
  })
})
