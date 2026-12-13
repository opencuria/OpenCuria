import {
  buildCapturedImage,
  buildImageInstance,
} from "@opencuria/client/types/images.fixtures";
import {
  hasRow,
  pressRow,
  rowIds,
  rowOfKind,
} from "../../../ui/formRows.fixtures";
import { image } from "./infrastructure.fixtures";
import {
  canDeleteVersion,
  capturedImageSections,
  capturedImageSubtitle,
  nativeTone,
  versionName,
  versionRow,
} from "./images";

const GIB = 1024 ** 3;

describe("versions", () => {
  it("name a version by its number", () => {
    expect(versionName({ version: 3 })).toBe("v3");
    expect(versionName({ version: null })).toBe("v?");
  });

  it("describe a version without naming the workspaces that use it", () => {
    const row = versionRow(
      buildImageInstance({
        id: "v2",
        version: 2,
        status: "ready",
        retention: "expires_when_unused",
        message: "Installed Playwright",
        created_at: "2026-11-04T12:00:00Z",
        size_bytes: 2 * GIB,
        workspace_count: 2,
      }),
      "node-dev",
      false,
      jest.fn(),
    );
    expect(row.title).toBe("v2 · Removed when unused");
    expect(row.subtitle).toMatch(
      /^Installed Playwright · .*2026 · 2\.0 GiB · Used by 2 workspaces$/,
    );
    expect(row.busy).toBe(false);
    expect(row.actions).toBeUndefined();
    expect(row.trailingSwipe).toBeUndefined();
  });

  it("show a version being captured or built as busy", () => {
    const building = versionRow(
      buildImageInstance({ version: 4, status: "building", message: "" }),
      "node-dev",
      false,
      jest.fn(),
    );
    expect(building).toMatchObject({ title: "v4 · Building…", busy: true });
    expect(building.subtitle).toMatch(/^No description · /);
    expect(
      versionRow(
        buildImageInstance({ version: 5, status: "capturing" }),
        "node-dev",
        false,
        jest.fn(),
      ).title,
    ).toBe("v5 · Capturing…");
  });

  it("open the deletion page of a deletable version", () => {
    const open = jest.fn();
    const row = versionRow(
      buildImageInstance({ id: "v1", version: 1 }),
      "node-dev",
      true,
      open,
    );
    expect(row.actions?.[0]).toMatchObject({
      title: "Delete v1",
      destructive: true,
    });
    expect(row.trailingSwipe?.[0]).toMatchObject({ id: "delete" });
    row.onAction?.("delete");
    expect(open).toHaveBeenCalledWith(
      `deletion:image:v1:${encodeURIComponent("node-dev · v1")}`,
    );
  });

  it("let older versions of an active image be deleted, never busy or deleted ones", () => {
    const older = buildImageInstance({ status: "ready", is_latest: false });
    expect(canDeleteVersion(older, true)).toBe(true);
    expect(canDeleteVersion(older, false)).toBe(false);
    expect(canDeleteVersion({ ...older, is_latest: true }, true)).toBe(false);
    for (const status of [
      "capturing",
      "building",
      "pending_deletion",
      "deleting",
      "deleted",
    ])
      expect(canDeleteVersion({ ...older, status }, true)).toBe(false);
  });

  it("map status tones to row colors", () => {
    expect(nativeTone("progress")).toBe("accent");
    expect(nativeTone("danger")).toBe("danger");
  });
});

describe("capturedImageSubtitle", () => {
  it("sums up versions, size, use and states", () => {
    expect(capturedImageSubtitle({ ...image, runner_online: true })).toBe(
      "v2 · 2 versions · 3.0 GiB · used by 1 workspace",
    );
    expect(
      capturedImageSubtitle(
        buildCapturedImage({
          latest_version: null,
          total_size_bytes: 0,
          workspace_count: 0,
          status: "pending_deletion",
          runner_online: false,
          versions: [buildImageInstance({ status: "capturing" })],
        }),
      ),
    ).toBe(
      "No ready version · 1 version · 0 B · Capturing… · Deleting when unused · Runner offline",
    );
  });
});

describe("capturedImageSections", () => {
  it("offers a new workspace from the latest version, renaming and deletion", () => {
    const newWorkspace = jest.fn();
    const push = jest.fn();
    const sections = capturedImageSections(
      { ...image, status: "active", runner_online: true },
      newWorkspace,
      push,
    );
    expect(sections.map((section) => section.id)).toEqual([
      "image",
      "versions",
      "delete",
    ]);
    expect(rowIds(sections[0]?.rows)).toEqual(["new-workspace", "rename"]);
    expect(rowOfKind(sections, "rename", "link").route).toBe(
      "captured-image-rename:img",
    );
    pressRow(sections, "new-workspace");
    expect(newWorkspace).toHaveBeenCalledWith("v2");
    expect(rowOfKind(sections, "version-v2", "item").actions).toBeUndefined();
    expect(rowOfKind(sections, "version-v1", "item").actions).toHaveLength(1);
    expect(sections[1]?.footer).toMatch(/^Swipe or long-press/);
    pressRow(sections, "delete-image");
    expect(push).toHaveBeenCalledWith("deletion:captured_image:img:node-dev");
  });

  it("keeps an image that is being deleted or on an offline runner read-only", () => {
    const sections = capturedImageSections(
      { ...image, status: "pending_deletion", runner_online: false },
      jest.fn(),
      jest.fn(),
    );
    expect(hasRow(sections, "rename")).toBe(false);
    expect(rowOfKind(sections, "new-workspace", "button").disabled).toBe(true);
    expect(rowOfKind(sections, "version-v1", "item").actions).toBeUndefined();
    expect(sections[1]?.footer).toBeUndefined();
  });

  it("offers no new workspace without a latest version", () => {
    const sections = capturedImageSections(
      { ...image, latest_id: null },
      jest.fn(),
      jest.fn(),
    );
    expect(hasRow(sections, "new-workspace")).toBe(false);
  });
});
