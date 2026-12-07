import React, { useState } from "react";
import { TextInput } from "react-native";
import { act, fireEvent, render, screen } from "@testing-library/react-native";
import type { MentionCandidate } from "@opencuria/chat-core/harnessMentions";
import type { Selection } from "./composerEditorModel";
import { useComposerEditor } from "./useComposerEditor";

type Editor = ReturnType<typeof useComposerEditor>;
type Options = Partial<Parameters<typeof useComposerEditor>[0]>;

const fileCandidate = (path: string): MentionCandidate => ({
  kind: "file",
  label: path,
  insert: path,
});
const skills = [
  { id: "review", name: "Review" },
  { id: "deploy", name: "Deploy" },
];

/** A host that owns the draft, with the editor's field mounted. */
function renderEditor(initial = "", options: Options = {}) {
  const current: { editor: Editor | null; setDraft: (draft: string) => void } =
    { editor: null, setDraft: () => undefined };
  const onDraftChange = jest.fn<undefined, [string, Selection]>();
  const clearError = jest.fn();
  const onParentDraft = jest.fn();
  function Host({ extra }: { extra: Options }): React.JSX.Element {
    const [draft, setDraft] = useState(initial);
    const editor = useComposerEditor({
      draft,
      onDraftChange: (value, selection) => {
        onDraftChange(value, selection);
        setDraft(value);
      },
      skills,
      steering: false,
      selectedSkillIds: [],
      clearError,
      onParentDraft,
      ...extra,
    });
    current.editor = editor;
    current.setDraft = setDraft;
    return (
      <TextInput
        key={editor.editorKey}
        ref={editor.inputRef}
        onSelectionChange={editor.onSelectionChange}
        testID="field"
      />
    );
  }
  const view = render(<Host extra={options} />);
  const editor = () => {
    if (!current.editor) throw new Error("editor not rendered");
    return current.editor;
  };
  return {
    editor,
    type: (text: string) => {
      act(() => {
        editor().changeText(text);
      });
    },
    hostDraft: (draft: string) => {
      act(() => {
        current.setDraft(draft);
      });
    },
    rerender: (extra: Options) => {
      view.rerender(<Host extra={extra} />);
    },
    unmount: view.unmount,
    onDraftChange,
    clearError,
    onParentDraft,
  };
}

// The field's native commands; React Native's Jest mock makes them spies.
const setSelection = jest.mocked(TextInput.prototype.setSelection);
const focus = jest.spyOn(TextInput.prototype, "focus");

beforeEach(() => {
  jest.useFakeTimers({ doNotFake: ["queueMicrotask"] });
  setSelection.mockClear();
  focus.mockClear();
});
afterEach(() => {
  jest.useRealTimers();
});

/** Lets a pending search answer reach the editor. */
async function settleSearch() {
  await act(async () => {
    jest.advanceTimersByTime(150);
    await Promise.resolve();
  });
}

describe("useComposerEditor mentions", () => {
  it("searches files for an @ query after a pause and lists agents first", async () => {
    const onSearchMentions = jest.fn(() =>
      Promise.resolve([
        fileCandidate("src/main.ts"),
        { kind: "agent" as const, label: "x", insert: "agent:x" },
      ]),
    );
    const view = renderEditor("", { onSearchMentions });
    view.type("Look at @e");
    expect(view.editor().query).toEqual({ kind: "mention", query: "e" });
    act(() => {
      jest.advanceTimersByTime(149);
    });
    expect(onSearchMentions).not.toHaveBeenCalled();
    await settleSearch();
    expect(onSearchMentions).toHaveBeenCalledWith("e");
    // Agents matching "e", then the found files (the search's agents dropped).
    expect(view.editor().candidates.map((item) => item.insert)).toEqual([
      "agent:general",
      "agent:explore",
      "src/main.ts",
    ]);
  });

  it("does not search files for an agent mention", async () => {
    const onSearchMentions = jest.fn(() => Promise.resolve([]));
    const view = renderEditor("", { onSearchMentions });
    view.type("@agent:pl");
    await settleSearch();
    expect(onSearchMentions).not.toHaveBeenCalled();
    expect(view.editor().candidates.map((item) => item.insert)).toEqual([
      "agent:plan",
      "agent:explore",
    ]);
  });

  it("shows no files when the search fails", async () => {
    const view = renderEditor("", {
      onSearchMentions: () => Promise.reject(new Error("offline")),
    });
    view.type("@zz");
    await settleSearch();
    expect(view.editor().candidates).toEqual([]);
  });

  it("drops the answer of a search the next keystroke replaced", async () => {
    let answer: (found: MentionCandidate[]) => void = () => undefined;
    const onSearchMentions = jest
      .fn<Promise<MentionCandidate[]>, [string]>()
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            answer = resolve;
          }),
      )
      .mockResolvedValue([fileCandidate("zz-new.ts")]);
    const view = renderEditor("", { onSearchMentions });
    view.type("@zz");
    act(() => {
      jest.advanceTimersByTime(150);
    });
    view.type("@zzn");
    await act(async () => {
      answer([fileCandidate("zz-old.ts")]);
      await Promise.resolve();
    });
    expect(view.editor().candidates).toEqual([]);
    await settleSearch();
    expect(view.editor().candidates).toEqual([fileCandidate("zz-new.ts")]);
  });

  it("takes the host's proposals over its own candidates", () => {
    const proposals = [fileCandidate("proposed.ts")];
    const view = renderEditor("", { proposals });
    expect(view.editor().candidates).toEqual([]);
    view.type("@a");
    expect(view.editor().candidates).toBe(proposals);
  });

  it("offers skills for a / query, but not while steering", () => {
    const view = renderEditor();
    view.type("/rev");
    expect(view.editor().query).toEqual({ kind: "skill", query: "rev" });
    expect(view.editor().candidates.map((item) => item.insert)).toEqual([
      "review",
    ]);
    view.rerender({ steering: true });
    view.type("/de");
    expect(view.editor().query).toBeNull();
  });

  it("ends the query when the caret leaves it or the chat changes", () => {
    const view = renderEditor();
    view.type("@src and more");
    expect(view.editor().query).toBeNull();
    fireEvent(screen.getByTestId("field"), "selectionChange", {
      nativeEvent: { selection: { start: 4, end: 4 } },
    });
    expect(view.editor().query).toEqual({ kind: "mention", query: "src" });
    act(() => {
      view.editor().resetForContext();
    });
    expect(view.editor().query).toBeNull();
  });

  it("searches nothing after unmounting", async () => {
    const onSearchMentions = jest.fn(() => Promise.resolve([]));
    const view = renderEditor("", { onSearchMentions });
    view.type("@a");
    view.unmount();
    jest.advanceTimersByTime(150);
    await Promise.resolve();
    expect(onSearchMentions).not.toHaveBeenCalled();
  });
});

describe("useComposerEditor candidates", () => {
  it("puts a picked file into the draft and the caret after it", () => {
    const view = renderEditor();
    view.type("See @ma");
    view.clearError.mockClear();
    act(() => {
      view.editor().selectCandidate(fileCandidate("src/main.ts"));
    });
    const [draft, selection] = view.onDraftChange.mock.lastCall ?? [];
    expect(draft).toContain("src/main.ts");
    expect(view.editor().query).toBeNull();
    expect(view.clearError).toHaveBeenCalled();
    expect(setSelection).not.toHaveBeenCalled();
    act(() => {
      jest.runOnlyPendingTimers();
    });
    // The field keeps the focus and shows the caret after the mention.
    expect(focus).toHaveBeenCalled();
    expect(setSelection).toHaveBeenCalled();
    expect(selection).toEqual({
      start: String(draft).length,
      end: String(draft).length,
    });
  });

  it("moves the caret without taking the focus when an edit removes a mention", () => {
    const view = renderEditor("Read @file:/workspace/src/main.ts now");
    fireEvent(screen.getByTestId("field"), "selectionChange", {
      nativeEvent: { selection: { start: 12, end: 12 } },
    });
    view.type("Read main.t now");
    expect(view.onDraftChange).toHaveBeenLastCalledWith("Read  now", {
      start: 5,
      end: 5,
    });
    act(() => {
      jest.runOnlyPendingTimers();
    });
    expect(setSelection).toHaveBeenLastCalledWith(5, 5);
    expect(focus).not.toHaveBeenCalled();
  });

  it("adds a picked skill once and consumes its / query", () => {
    const onSelectedSkillIdsChange = jest.fn();
    const view = renderEditor("", {
      onSelectedSkillIdsChange,
      selectedSkillIds: ["deploy"],
    });
    view.type("Ship /rev");
    act(() => {
      view.editor().selectCandidate({
        kind: "skill",
        label: "Review",
        insert: "review",
      });
    });
    expect(onSelectedSkillIdsChange).toHaveBeenCalledWith(["deploy", "review"]);
    expect(view.editor().model.draft).toBe("Ship ");

    view.type("/dep");
    act(() => {
      view.editor().selectCandidate({
        kind: "skill",
        label: "Deploy",
        insert: "deploy",
      });
    });
    expect(onSelectedSkillIdsChange).toHaveBeenCalledTimes(1);
  });

  it("ignores a pick without an open query", () => {
    const view = renderEditor("Hello");
    act(() => {
      view.editor().selectCandidate(fileCandidate("a.ts"));
    });
    expect(view.onDraftChange).not.toHaveBeenCalled();
  });
});

describe("useComposerEditor host drafts", () => {
  it("reports a draft the host replaced, not the echo of an edit", () => {
    const view = renderEditor("Hello");
    view.type("Hello there");
    expect(view.onParentDraft).not.toHaveBeenCalled();
    view.type("@sr");
    view.hostDraft("Prefilled");
    expect(view.onParentDraft).toHaveBeenCalledTimes(1);
    expect(view.editor().query).toBeNull();
    expect(view.editor().model.draft).toBe("Prefilled");
  });

  it("mounts a fresh field for a replaced draft and keeps it for typing", () => {
    const view = renderEditor("A long draft");
    const key = view.editor().editorKey;
    view.type("A long draft!");
    expect(view.editor().editorKey).toBe(key);
    act(() => {
      view.editor().setInputScrolls(true);
    });
    act(() => {
      view.editor().replaceDraft("", { start: 0, end: 0 });
    });
    expect(view.editor().editorKey).toBe(key + 1);
    expect(view.editor().inputScrolls).toBe(false);
  });

  it("focuses a prompt taken in for editing with the caret at its end", () => {
    const view = renderEditor("Fix the bug");
    view.rerender({ editingId: "m1" });
    expect(focus).not.toHaveBeenCalled();
    act(() => {
      jest.runOnlyPendingTimers();
    });
    expect(focus).toHaveBeenCalled();
    expect(setSelection).toHaveBeenLastCalledWith(11, 11);

    // Leaving the edit before the frame cancels it.
    focus.mockClear();
    view.rerender({ editingId: "m2" });
    view.rerender({ editingId: undefined });
    act(() => {
      jest.runOnlyPendingTimers();
    });
    expect(focus).not.toHaveBeenCalled();
  });
});
