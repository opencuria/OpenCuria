import { describe, expect, it } from "vitest";
import {
  imageDefinitionForm,
  imageDefinitionPayload,
  isImageDefinitionFormValid,
} from "../src/imageDefinitionLifecycle";

describe("image definition form", () => {
  it("round-trips a definition and keeps unknown distros as custom", () => {
    const form = imageDefinitionForm({
      name: "Dev",
      base_distro: "debian:12",
      packages: ["git", "curl"],
      env_vars: { A: "1" },
    });
    expect(form).toMatchObject({
      baseDistroPreset: "custom",
      customBaseDistro: "debian:12",
      packages: "git, curl",
      envVars: "A=1",
    });
    expect(isImageDefinitionFormValid({ ...form, envVars: "=x" })).toBe(false);
    // QEMU builds need an Ubuntu cloud image or Windows 11.
    expect(isImageDefinitionFormValid(form)).toBe(false);
    expect(
      isImageDefinitionFormValid({ ...form, customBaseDistro: "ubuntu:25.04" }),
    ).toBe(true);
    expect(imageDefinitionPayload(form)).toEqual({
      name: "Dev",
      description: "",
      base_distro: "debian:12",
      packages: ["git", "curl"],
      env_vars: { A: "1" },
      custom_init_script: "",
    });
  });
});
