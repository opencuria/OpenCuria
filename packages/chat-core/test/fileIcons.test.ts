import { describe, expect, it } from "vitest";

import { DEFAULT_FILE_ICON, resolveFileIconKey } from "../src/fileIcons";

describe("fileIcons resolver", () => {
  it("resolves common source extensions to colored keys", () => {
    expect(resolveFileIconKey({ path: "/workspace/src/main.ts" })).toBe(
      "typescript",
    );
    expect(resolveFileIconKey({ path: "/workspace/src/app.js" })).toBe(
      "javascript",
    );
    expect(resolveFileIconKey({ path: "/workspace/src/App.vue" })).toBe("vue");
    expect(resolveFileIconKey({ name: "Component.tsx" })).toBe("react_ts");
    expect(resolveFileIconKey({ name: "widget.jsx" })).toBe("react");
    expect(resolveFileIconKey({ path: "/workspace/server.py" })).toBe("python");
    expect(resolveFileIconKey({ path: "/workspace/main.go" })).toBe("go");
    expect(resolveFileIconKey({ path: "/workspace/main.rs" })).toBe("rust");
    expect(resolveFileIconKey({ name: "Main.java" })).toBe("java");
    expect(resolveFileIconKey({ name: "style.scss" })).toBe("sass");
  });

  it("prefers exact file names over extensions", () => {
    expect(resolveFileIconKey({ path: "/workspace/package.json" })).toBe(
      "nodejs",
    );
    expect(resolveFileIconKey({ name: "Dockerfile" })).toBe("docker");
    expect(resolveFileIconKey({ name: "docker-compose.yml" })).toBe("docker");
    expect(resolveFileIconKey({ name: "Makefile" })).toBe("makefile");
    expect(resolveFileIconKey({ name: "README.md" })).toBe("readme");
    expect(resolveFileIconKey({ name: "LICENSE" })).toBe("license");
    expect(resolveFileIconKey({ name: "vite.config.ts" })).toBe("vite");
    expect(resolveFileIconKey({ name: "vitest.config.ts" })).toBe("vitest");
    expect(resolveFileIconKey({ name: "tsconfig.app.json" })).toBe("tsconfig");
    expect(resolveFileIconKey({ name: "go.mod" })).toBe("go-mod");
    expect(resolveFileIconKey({ name: "requirements.txt" })).toBe(
      "python-misc",
    );
    expect(resolveFileIconKey({ name: "pyproject.toml" })).toBe("python-misc");
    expect(resolveFileIconKey({ name: ".gitignore" })).toBe("git");
    expect(resolveFileIconKey({ name: ".nvmrc" })).toBe("nodejs");
    expect(resolveFileIconKey({ name: ".env.local" })).toBe("tune");
    expect(resolveFileIconKey({ name: "eslint.config.js" })).toBe("eslint");
    expect(resolveFileIconKey({ name: "yarn.lock" })).toBe("yarn");
    expect(resolveFileIconKey({ name: "CHANGELOG.md" })).toBe("changelog");
  });

  it("is case-insensitive and falls back to the generic file icon", () => {
    expect(resolveFileIconKey({ name: "APP.VUE" })).toBe("vue");
    expect(resolveFileIconKey({ name: "README.MD" })).toBe("readme");
    expect(resolveFileIconKey({ name: "mystery.unknownext" })).toBe(
      DEFAULT_FILE_ICON,
    );
    expect(resolveFileIconKey({ name: "noextension" })).toBe(DEFAULT_FILE_ICON);
    expect(resolveFileIconKey({})).toBe(DEFAULT_FILE_ICON);
  });
});
