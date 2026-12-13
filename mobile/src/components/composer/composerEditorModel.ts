/** The composer editor's text state between renders, without React. */
import type { MentionCandidate } from "@opencuria/chat-core/harnessMentions";
import {
  applyMentionCandidate,
  consumeSlashQuery,
} from "@opencuria/chat-core/harnessMentions";
import {
  applyDisplayEdit,
  composerDisplay,
  displayOffset,
  draftSelection,
  type ComposerDisplay,
} from "./composerDisplay";

export interface Selection {
  start: number;
  end: number;
}

/** A change of the draft: its text, selection and where the caret goes. */
export interface DraftChange {
  draft: string;
  selection: Selection;
  /**
   * Shown-text offset to move the native caret to, when the field must show
   * the draft again (a mention went away whole or got a separator).
   */
  caret: number | null;
}

/**
 * The draft and its selection as the native input last reported them. The
 * native input owns the caret: re-rendering on focus would race the keyboard
 * animation, so the selection is not React state.
 */
export class ComposerEditorModel {
  draft: string;
  selection: Selection;
  /** The last selection came from the native input. */
  private nativeSelection = false;
  /** The draft that native selection belongs to. */
  private nativeEditText: string | null = null;
  /** The last native selection, in the coordinates of the shown text. */
  private nativeShown: Selection = { start: 0, end: 0 };
  private cache: ComposerDisplay;

  constructor(draft: string) {
    this.draft = draft;
    this.selection = { start: draft.length, end: draft.length };
    this.cache = composerDisplay(draft);
  }

  /** The field shows file mentions by name; the draft keeps their tokens. */
  displayOf(text: string): ComposerDisplay {
    if (this.cache.source !== text) this.cache = composerDisplay(text);
    return this.cache;
  }

  /** No native selection carries over (send, dictation, another chat). */
  forgetNative(): void {
    this.nativeSelection = false;
    this.nativeEditText = null;
  }

  /** JavaScript replaced the draft, e.g. on send or for dictation. */
  replace(text: string, selection: Selection): void {
    this.forgetNative();
    this.draft = text;
    this.selection = selection;
  }

  /** The native input changed its text to `shown`. */
  edit(shown: string): DraftChange {
    const previous = this.displayOf(this.draft);
    const edit = applyDisplayEdit(
      this.draft,
      shown,
      displayOffset(previous, this.selection.start),
    );
    const next = this.displayOf(edit.draft);
    // Android reports the caret before the text, so it already belongs to
    // this edit; otherwise the caret follows the edited range.
    const nativeSelectionIsForThisEdit =
      this.nativeSelection &&
      this.nativeEditText === this.draft &&
      next.text === shown;
    const selection = nativeSelectionIsForThisEdit
      ? draftSelection(next, this.nativeShown)
      : { start: edit.cursor, end: edit.cursor };
    this.forgetNative();
    this.draft = edit.draft;
    this.selection = selection;
    return {
      draft: edit.draft,
      selection,
      caret: next.text === shown ? null : displayOffset(next, edit.cursor),
    };
  }

  /** Inserts a mention or consumes a `/` query for a skill. */
  insert(candidate: MentionCandidate): DraftChange {
    const result =
      candidate.kind === "skill"
        ? consumeSlashQuery(this.draft, this.selection.end)
        : applyMentionCandidate(this.draft, this.selection.end, candidate);
    const selection = { start: result.cursor, end: result.cursor };
    this.draft = result.text;
    this.forgetNative();
    this.selection = selection;
    return {
      draft: result.text,
      selection,
      caret: displayOffset(this.displayOf(result.text), result.cursor),
    };
  }

  /** The native input moved its selection to `shown`. */
  select(shown: Selection): Selection {
    this.nativeSelection = true;
    this.nativeEditText = this.draft;
    this.nativeShown = shown;
    this.selection = draftSelection(this.displayOf(this.draft), shown);
    return this.selection;
  }

  /**
   * The host's draft changed. True when the host replaced it (reset or
   * prefill), which is distinct from the native edit it echoes.
   */
  follow(draft: string): boolean {
    if (this.nativeSelection) {
      if (this.draft !== draft) {
        this.draft = draft;
        this.nativeEditText = draft;
      }
      return false;
    }
    if (this.draft === draft) return false;
    this.draft = draft;
    this.forgetNative();
    this.selection = { start: draft.length, end: draft.length };
    return true;
  }
}
