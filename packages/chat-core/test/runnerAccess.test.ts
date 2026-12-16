import { describe, expect, it } from "vitest";
import {
  canManageImageBuild,
  canManageRunner,
  isInstanceRunner,
} from "../src/runnerAccess";

const orgRunner = { organization_id: "org-1" };
const instanceRunner = { organization_id: null };
const orgAdmin = { isAdmin: true, isInstanceAdmin: false };
const instanceAdmin = { isAdmin: false, isInstanceAdmin: true };

describe("runnerAccess", () => {
  it("leaves instance runners to instance admins and organization runners to admins", () => {
    expect(isInstanceRunner(instanceRunner)).toBe(true);
    expect(isInstanceRunner(orgRunner)).toBe(false);
    expect(canManageRunner(orgRunner, orgAdmin)).toBe(true);
    expect(canManageRunner(orgRunner, instanceAdmin)).toBe(false);
    expect(canManageRunner(instanceRunner, orgAdmin)).toBe(false);
    expect(canManageRunner(instanceRunner, instanceAdmin)).toBe(true);
    const member = { isAdmin: false, isInstanceAdmin: false };
    expect(canManageRunner(orgRunner, member)).toBe(false);
    expect(canManageRunner(instanceRunner, member)).toBe(false);
  });

  it.each([
    {
      name: "a global recipe on an instance runner",
      owner: null,
      runner: instanceRunner,
      managers: { orgAdmin: false, instanceAdmin: true },
    },
    {
      name: "a global recipe on an organization runner",
      owner: null,
      runner: orgRunner,
      managers: { orgAdmin: true, instanceAdmin: false },
    },
    {
      name: "an organization recipe on an instance runner",
      owner: "org-1",
      runner: instanceRunner,
      managers: { orgAdmin: true, instanceAdmin: false },
    },
  ])(
    "lets the owner of $name manage its build",
    ({ owner, runner, managers }) => {
      const definition = { organization_id: owner };
      expect(canManageImageBuild(definition, runner, orgAdmin)).toBe(
        managers.orgAdmin,
      );
      expect(canManageImageBuild(definition, runner, instanceAdmin)).toBe(
        managers.instanceAdmin,
      );
    },
  );
});
