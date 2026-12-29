import { describe, expect, it } from "vitest";

import {
  emptyWebsiteLoginForm,
  parseOrigins,
  websiteLoginComplete,
  websiteLoginInput,
} from "@opencuria/chat-core/websiteLogins";

describe("website login forms", () => {
  it("parses one origin per line or comma, without blanks or repeats", () => {
    expect(
      parseOrigins(" https://a.test\n\nhttps://b.test, https://a.test ,"),
    ).toEqual(["https://a.test", "https://b.test"]);
  });

  it("needs a password and an origin for a new login", () => {
    const form = emptyWebsiteLoginForm();
    expect(websiteLoginComplete(form)).toBe(false);
    expect(websiteLoginComplete({ ...form, password: "pw" })).toBe(false);
    expect(
      websiteLoginComplete({
        ...form,
        password: "pw",
        origins: "https://a.test",
      }),
    ).toBe(true);
  });

  it("sends everything for a new login", () => {
    const form = {
      ...emptyWebsiteLoginForm(" me@a.test "),
      password: "pw",
      origins: "https://a.test",
    };
    expect(websiteLoginInput(form, false)).toEqual({
      username: "me@a.test",
      allowed_origins: ["https://a.test"],
      password: "pw",
      totp_seed: null,
    });
    expect(
      websiteLoginInput({ ...form, totpSeed: " JBSWY3DP " }, false),
    ).toMatchObject({ totp_seed: "JBSWY3DP" });
  });

  it("keeps blank secrets on edit and removes the seed on request", () => {
    const form = emptyWebsiteLoginForm("me", ["https://a.test"]);
    expect(form.origins).toBe("https://a.test");
    expect(websiteLoginInput(form, true)).toEqual({
      username: "me",
      allowed_origins: ["https://a.test"],
    });
    expect(
      websiteLoginInput(
        { ...form, totpSeed: "ignored", removeTotp: true },
        true,
      ),
    ).toMatchObject({ totp_seed: "" });
    expect(
      websiteLoginInput({ ...form, password: "new", totpSeed: "SEED" }, true),
    ).toMatchObject({ password: "new", totp_seed: "SEED" });
  });
});
