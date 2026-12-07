import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { WORKSPACE_ICON_KEYS } from "@opencuria/chat-core/fileIcons";
import { FILE_ICON_SVGS } from "../src/components/fileIconSvgs.generated";
import { compactSvg, fileIconsModule } from "./generate-file-icons.mjs";

const GENERATED = new URL(
  "../src/components/fileIconSvgs.generated.ts",
  import.meta.url,
);

describe("generate-file-icons", () => {
  it("wrote the committed icons from the webapp's SVGs", async () => {
    // Run `node mobile/scripts/generate-file-icons.mjs` after icon changes.
    const { source, count } = await fileIconsModule();
    expect(readFileSync(GENERATED, "utf8")).toBe(source);
    expect(count).toBe(WORKSPACE_ICON_KEYS.length);
  });

  it("keeps exactly the icons the shared resolver can return", () => {
    expect(Object.keys(FILE_ICON_SVGS).sort()).toEqual(
      [...WORKSPACE_ICON_KEYS].sort(),
    );
  });

  it("puts an SVG on one line without its XML declaration", () => {
    expect(
      compactSvg(
        '<?xml version="1.0" encoding="UTF-8"?>\n<svg  viewBox="0 0 2 2">\n  <path d="M0 0"/>\n</svg>\n',
      ),
    ).toBe('<svg viewBox="0 0 2 2"> <path d="M0 0"/> </svg>');
  });
});
