/** Windows product keys for the licensing settings tests. */
import type { WindowsProductKey } from '@opencuria/client/types/windowsLicensing'

export function productKey(overrides: Partial<WindowsProductKey> = {}): WindowsProductKey {
  return {
    id: 'key-1',
    label: 'Volume license',
    key_suffix: 'ABCDE',
    seats: 3,
    used_seats: 0,
    assignments: [],
    created_at: '2026-01-01T00:00:00Z',
    ...overrides,
  }
}
