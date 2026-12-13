import { describe, expect, it } from "vitest";
import {
  classifyWorkspaceFile,
  resolveWorkspaceFilePath,
  resolveWorkspaceLinkPath,
} from "../src/workspaceFileRefs";

describe("workspaceFileRefs", () => {
  it("classifies files by extension and mime type", () => {
    expect(classifyWorkspaceFile("image.png")).toBe("image");
    expect(classifyWorkspaceFile("clip.mov")).toBe("video");
    expect(classifyWorkspaceFile("readme.md")).toBe("text");
    expect(classifyWorkspaceFile("archive.bin")).toBe("binary");
    expect(classifyWorkspaceFile("noext", "text/plain")).toBe("text");
  });

  it("keeps literal file paths as they are and rejects escapes", () => {
    expect(resolveWorkspaceFilePath("/workspace/my shot.png")).toBe(
      "/workspace/my shot.png",
    );
    expect(resolveWorkspaceFilePath("/workspace/100%25 #1?.png")).toBe(
      "/workspace/100%25 #1?.png",
    );
    expect(resolveWorkspaceFilePath("/workspace/../etc/passwd.png")).toBeNull();
    expect(resolveWorkspaceFilePath("/workspace/a\u0000.png")).toBeNull();
  });

  it.each([
    ["cat.png", "/workspace/cat.png"],
    ["./cat.png", "/workspace/cat.png"],
    [
      "sb-laden-konzept/sb-laden-konzept.pdf",
      "/workspace/sb-laden-konzept/sb-laden-konzept.pdf",
    ],
    ["./docs/../README.md", "/workspace/README.md"],
    ["/workspace/docs/plan.pdf", "/workspace/docs/plan.pdf"],
    ["docs/plan.pdf?download=1#page=2", "/workspace/docs/plan.pdf"],
    ["docs/Updated%20plan%20%C3%A4.pdf", "/workspace/docs/Updated plan ä.pdf"],
    ["docs/Updated plan.pdf", "/workspace/docs/Updated plan.pdf"],
    [
      "docs/100%25%20done%23final%3F.pdf",
      "/workspace/docs/100% done#final?.pdf",
    ],
    ["docs/%252e%252e.pdf", "/workspace/docs/%2e%2e.pdf"],
  ])("resolves a local anchor href %s", (href, path) => {
    expect(resolveWorkspaceLinkPath(href)).toBe(path);
  });

  it.each([
    ["images/photo.png", "/workspace/repo/docs/images/photo.png"],
    ["./images/photo.png", "/workspace/repo/docs/images/photo.png"],
    ["../assets/photo.png", "/workspace/repo/assets/photo.png"],
    ["/workspace/assets/photo.png", "/workspace/assets/photo.png"],
    [
      "../assets/Photo%20%C3%A4%23final.png?v=1#preview",
      "/workspace/repo/assets/Photo ä#final.png",
    ],
    ["../../../etc/passwd.png", null],
    ["%2e%2e/%2e%2e/%2e%2e/etc/passwd.png", null],
    ["https://example.com/photo.png", null],
    ["//example.com/photo.png", null],
    ["javascript:alert(1)", null],
  ])("resolves document URL %s within the workspace", (href, path) => {
    expect(resolveWorkspaceLinkPath(href, "/workspace/repo/docs")).toBe(path);
  });

  it.each([
    "",
    "#section",
    "?query=only",
    "https://example.com/plan.pdf",
    "//example.com/plan.pdf",
    "mailto:hello@example.com",
    "tel:123",
    "file:///workspace/plan.pdf",
    "data:application/pdf;base64,AAAA",
    "blob:abc",
    "javascript:alert(1)",
    "../etc/passwd",
    "/workspace/../etc/passwd",
    "/workspace-other/plan.pdf",
    "/tmp/plan.pdf",
    "/workspace/%2e%2e/etc/passwd",
    "%2e%2e/etc/passwd",
    "%2Ftmp/plan.pdf",
    "%2F%2Fexample.com/plan.pdf",
    "%68ttps%3Aexample.com",
    "bad%ZZ.pdf",
    "bad%E0%A4.pdf",
    "bad%00.pdf",
    "bad%0a.pdf",
    "docs%5cplan.pdf",
  ])("does not treat %s as a workspace file link", (href) => {
    expect(resolveWorkspaceLinkPath(href)).toBeNull();
  });
});
