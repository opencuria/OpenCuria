import { describe, expect, it, vi } from "vitest";
import {
  autosaveSection,
  loadFailure,
  pendingSection,
  refreshError,
  withFooter,
} from "./sections";

const section = (id: string) => ({ id, rows: [] });

describe("withFooter", () => {
  it("puts the footer below the last section only", () => {
    expect(withFooter([section("a"), section("b")], "Saved")).toEqual([
      section("a"),
      { ...section("b"), footer: "Saved" },
    ]);
  });

  it("keeps sections without footer and adds no section", () => {
    const sections = [section("a")];
    expect(withFooter(sections, undefined)).toBe(sections);
    expect(withFooter(sections, "")).toBe(sections);
    expect(withFooter([], "Saved")).toEqual([]);
  });
});

describe("loadFailure", () => {
  it("offers Retry with the reason when the page could not load", () => {
    const reload = vi.fn(() => Promise.resolve());
    const empty = loadFailure("runners", { error: "Server down", reload });
    expect(empty).toMatchObject({
      title: "Couldn’t load runners",
      description: "Server down",
      action: { title: "Retry" },
    });
    empty?.action?.onPress();
    expect(reload).toHaveBeenCalledOnce();
  });

  it("shows no failure without error", () => {
    expect(
      loadFailure("runners", { error: null, reload: () => Promise.resolve() }),
    ).toBeUndefined();
  });
});

describe("refreshError", () => {
  const reload = vi.fn(() => Promise.resolve());

  it("shows a failed refresh above data the page still shows", () => {
    const sections = refreshError("runners", {
      data: [],
      error: "Server down",
      loading: true,
      reload,
    });
    expect(sections).toHaveLength(1);
    expect(sections[0]?.id).toBe("runners-refresh");
    expect(sections[0]?.rows).toMatchObject([
      { kind: "note", text: "Server down", tone: "danger" },
      { kind: "button", title: "Retry", busy: true },
    ]);
    const retry = sections[0]?.rows[1];
    if (retry?.kind === "button") retry.onPress();
    expect(reload).toHaveBeenCalledOnce();
  });

  it("shows nothing without error or before any data loaded", () => {
    expect(
      refreshError("runners", {
        data: [],
        error: null,
        loading: false,
        reload,
      }),
    ).toEqual([]);
    expect(
      refreshError("runners", {
        data: undefined,
        error: "Server down",
        loading: false,
        reload,
      }),
    ).toEqual([]);
  });
});

describe("pendingSection", () => {
  it("shows a busy note while loading and the reason with Retry after a failure", () => {
    const retry = vi.fn();
    expect(
      pendingSection("permissions", {
        loading: "Loading…",
        error: null,
        retry,
      }),
    ).toEqual({
      id: "permissions",
      rows: [
        {
          kind: "note",
          id: "permissions-loading",
          text: "Loading…",
          busy: true,
        },
      ],
    });
    const failed = pendingSection("permissions", {
      loading: "Loading…",
      error: "Denied",
      retry,
    });
    expect(failed.rows).toMatchObject([
      { kind: "note", text: "Denied" },
      { kind: "button", title: "Retry", onPress: retry },
    ]);
  });
});

describe("autosaveSection", () => {
  it("shows the save state as a muted footer", () => {
    const retry = vi.fn();
    expect(autosaveSection({ status: "saved", error: null, retry })).toEqual({
      id: "save-status",
      footer: "All changes saved",
      footerTone: "muted",
      rows: [],
    });
    expect(
      autosaveSection({ status: "saving", error: null, retry }, { id: "s" }),
    ).toMatchObject({ id: "s", footer: "Saving…" });
    expect(
      autosaveSection({ status: "saving", error: "Offline", retry }),
    ).toMatchObject({ footer: "Saving…", rows: [] });
  });

  it("shows the reason and Retry after a failed save", () => {
    const retry = vi.fn();
    const failed = autosaveSection({
      status: "error",
      error: "Offline",
      retry,
    });
    expect(failed.footer).toBeUndefined();
    expect(failed.rows).toMatchObject([
      { kind: "note", text: "Changes not saved: Offline" },
      { kind: "button", title: "Retry", onPress: retry },
    ]);
  });
});
