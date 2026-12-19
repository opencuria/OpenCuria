/**
 * Complete desktop status values for tests;
 * each test overrides what it checks.
 */
import type { DesktopStatus } from "./desktopViewer";

/** @internal Test fixture. */
export function buildDesktopStatus(
  overrides: Partial<DesktopStatus> = {},
): DesktopStatus {
  return {
    active: false,
    proxy_url: null,
    epoch: null,
    revision: null,
    holder_count: 0,
    viewer_held: false,
    viewer_lease_state: "unknown",
    mcp_active: false,
    computer_use_active: false,
    user_control: false,
    own_control: false,
    ...overrides,
  };
}
