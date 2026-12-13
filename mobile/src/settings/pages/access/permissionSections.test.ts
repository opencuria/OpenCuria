import { describe, expect, it, vi } from "vitest";
import type { NativeFormRow } from "../../../ui/NativeForm.types";
import { permissions } from "./apiKeys.fixtures";
import { permissionSections } from "./permissionSections";

const orgServices = {
  value: "org_credential_services:read",
  label: "",
  description: "Read services",
  group: "org_credential_services",
};
const available = [...permissions, orgServices];

function toggle(row: NativeFormRow | undefined) {
  if (row?.kind !== "toggle") throw new Error("not a toggle row");
  return row;
}

describe("permissionSections", () => {
  it("shows only the Full access switch for an unrestricted key", () => {
    const onChange = vi.fn();
    const sections = permissionSections(
      { full: true, selected: [] },
      available,
      onChange,
    );
    expect(sections).toHaveLength(1);
    expect(sections[0]?.footer).toBe(
      "This key can access all operations. Turn off to restrict it.",
    );
    toggle(sections[0]?.rows[0]).onChange(false);
    expect(onChange).toHaveBeenCalledWith({
      full: false,
      selected: ["org_credential_services:read", "skills:read", "skills:write"],
    });
  });

  it("lists the permissions by group for a restricted key", () => {
    const onChange = vi.fn();
    const sections = permissionSections(
      { full: false, selected: ["skills:read", "skills:write"] },
      available,
      onChange,
      { footer: "Pick what n8n may do." },
    );
    expect(sections.map((section) => section.title)).toEqual([
      "Permissions",
      "Skills",
      "Org credential services",
    ]);
    expect(sections[0]?.footer).toBe("Pick what n8n may do.");
    const [read, write] = sections[1]?.rows ?? [];
    expect(toggle(read)).toMatchObject({
      label: "skills:read",
      subtitle: "Read skills",
      value: true,
      disabled: false,
    });
    expect(toggle(sections[2]?.rows[0]).value).toBe(false);
    toggle(write).onChange(false);
    expect(onChange).toHaveBeenCalledWith({
      full: false,
      selected: ["skills:read"],
    });
  });

  it("locks the last selected permission and every row while disabled", () => {
    const single = permissionSections(
      { full: false, selected: ["skills:read"] },
      available,
      vi.fn(),
    );
    expect(single[0]?.footer).toBe(
      "This key can only use the selected operations.",
    );
    expect(toggle(single[1]?.rows[0]).disabled).toBe(true);
    expect(toggle(single[1]?.rows[1]).disabled).toBe(false);
    const disabled = permissionSections(
      { full: false, selected: ["skills:read", "skills:write"] },
      available,
      vi.fn(),
      { disabled: true },
    );
    expect(toggle(disabled[0]?.rows[0]).disabled).toBe(true);
    expect(toggle(disabled[1]?.rows[1]).disabled).toBe(true);
  });
});
