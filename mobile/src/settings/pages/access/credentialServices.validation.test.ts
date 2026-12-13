import { describe, expect, it } from "vitest";
import {
  emptyServiceForm,
  isServiceFormValid,
  validateServiceForm,
  type CredentialServiceForm,
} from "./credentialServices";

function form(next: Partial<CredentialServiceForm>): CredentialServiceForm {
  return { ...emptyServiceForm(), name: "GitHub", ...next };
}

describe("credential service validation", () => {
  it("accepts complete forms of each type", () => {
    expect(isServiceFormValid(form({ envVarName: "github_token" }))).toBe(true);
    expect(
      isServiceFormValid(
        form({ type: "file", targetPath: "~/.config/a.json" }),
      ),
    ).toBe(true);
    expect(
      isServiceFormValid(
        form({
          type: "mcp_oauth",
          oauthServerUrl: "https://mcp.example.com/mcp",
        }),
      ),
    ).toBe(true);
  });

  it("names the problem of a bad environment variable or path", () => {
    expect(validateServiceForm(form({ envVarName: "1TOKEN" }))).toEqual({
      envVarName:
        "Use letters, digits and underscores, starting with a letter, e.g. GITHUB_TOKEN.",
    });
    expect(
      validateServiceForm(form({ type: "file", targetPath: "~/" })).targetPath,
    ).toBe("The path must point to a file, not a folder.");
    expect(
      validateServiceForm(form({ type: "file", targetPath: "/a/../b" }))
        .targetPath,
    ).toBe("The path must not contain empty, “.” or “..” segments.");
  });

  it("rejects OAuth endpoints with credentials, spaces, control characters or bad ports", () => {
    const problem = (oauthServerUrl: string) =>
      validateServiceForm(form({ type: "mcp_oauth", oauthServerUrl }))
        .oauthServerUrl;
    expect(problem("https://mcp.example.com:8443/mcp")).toBeUndefined();
    expect(problem("https://user@mcp.example.com/mcp")).toBeDefined();
    expect(problem("https://mcp.example.com/m cp")).toBeDefined();
    expect(problem("https://mcp.example.com/m\u0007cp")).toBeDefined();
    expect(problem("https://mcp.example.com/m\u007fcp")).toBeDefined();
    expect(problem("https://mcp.example.com:70000/mcp")).toBeDefined();
    expect(problem("https://mcp.example.com/mcp?token=1")).toBeDefined();
    expect(problem("http://mcp.example.com/mcp")).toBeDefined();
  });

  it("checks only what is filled in and the name's letters", () => {
    expect(validateServiceForm(form({ envVarName: "" }))).toEqual({});
    expect(validateServiceForm(form({ name: "!!!" })).name).toBe(
      "Use letters or digits in the name.",
    );
  });
});
