import { isInstanceAdmin, isOrganizationAdmin } from "./profile";

jest.mock("../ui/toast", () => ({ showToast: jest.fn() }));

describe("profile", () => {
  it("derives admin from the active organization's role", () => {
    const organizations = [
      { id: "a", name: "A", slug: "a", role: "admin", created_at: "" },
      { id: "b", name: "B", slug: "b", role: "member", created_at: "" },
    ];
    expect(isOrganizationAdmin(organizations, "a")).toBe(true);
    expect(isOrganizationAdmin(organizations, "b")).toBe(false);
    expect(isOrganizationAdmin(organizations, null)).toBe(false);
  });

  it("reads the instance admin flag, absent on older servers", () => {
    expect(isInstanceAdmin({ is_instance_admin: true })).toBe(true);
    expect(isInstanceAdmin({ is_instance_admin: false })).toBe(false);
    expect(isInstanceAdmin({})).toBe(false);
  });
});
