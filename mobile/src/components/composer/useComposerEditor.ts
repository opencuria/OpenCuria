import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  TextInput,
  type NativeSyntheticEvent,
  type TextInputSelectionChangeEventData,
} from "react-native";
import {
  applyMentionCandidate,
  consumeSlashQuery,
  detectMentionQuery,
  detectSlashQuery,
  filterMentionCandidates,
  filterSkillCandidates,
  type MentionCandidate,
} from "@opencuria/chat-core/harnessMentions";
import {
  applyDisplayEdit,
  composerDisplay,
  displayOffset,
  draftSelection,
  type ComposerDisplay,
} from "./composerDisplay";
import type { ChatComposerProps, ComposerSkill } from "./ChatComposer.types";

interface ActiveQuery {
  kind: "mention" | "skill";
  query: string;
}

/** Shared empty result, so clearing an empty list does not re-render. */
const NO_CANDIDATES: MentionCandidate[] = [];

/** The editor grows with its draft up to this height, then scrolls. */
export const INPUT_MAX_HEIGHT = 170;

/**
 * The controlled editor of the composer: the draft shown with file mentions by
 * name, its selection (kept in refs, the native input owns the caret) and the
 * `@` mention and `/` skill queries with their candidates.
 */
export function useComposerEditor({
  draft,
  onDraftChange,
  onSearchMentions,
  proposals,
  skills,
  steering,
  selectedSkillIds,
  onSelectedSkillIdsChange,
  editingId,
  clearError,
  onParentDraft,
}: {
  draft: string;
  onDraftChange: ChatComposerProps["onDraftChange"];
  onSearchMentions?: ChatComposerProps["onSearchMentions"];
  proposals?: MentionCandidate[] | undefined;
  skills: ComposerSkill[];
  steering: boolean;
  selectedSkillIds: string[];
  onSelectedSkillIdsChange?: ((ids: string[]) => void) | undefined;
  /** A sent prompt taken in for editing; a new id focuses the field. */
  editingId?: string | undefined;
  clearError: () => void;
  /** The host replaced the draft (reset or prefill), not a native edit. */
  onParentDraft: () => void;
}) {
  const [query, setQuery] = useState<ActiveQuery | null>(null);
  const [searched, setSearched] = useState<MentionCandidate[]>(NO_CANDIDATES);
  const [inputScrolls, setInputScrolls] = useState(false);
  const inputRef = useRef<TextInput>(null);
  // Selection lives in refs: re-rendering on focus would race the keyboard
  // animation, and the native input owns the caret anyway.
  const selectionRef = useRef({ start: draft.length, end: draft.length });
  const nativeSelectionRef = useRef(false);
  const nativeEditTextRef = useRef<string | null>(null);
  // The last native selection, in the coordinates of the shown text.
  const nativeShownSelectionRef = useRef({ start: 0, end: 0 });
  const draftRef = useRef(draft);
  const queryGeneration = useRef(0);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mounted = useRef(true);
  // Text the mounted editor shows natively, and its mount generation.
  const editorTextRef = useRef(draft);
  const [editorKey, setEditorKey] = useState(0);
  const clearErrorRef = useRef(clearError);
  clearErrorRef.current = clearError;
  const onParentDraftRef = useRef(onParentDraft);
  onParentDraftRef.current = onParentDraft;
  // The field shows file mentions by name; the draft keeps their tokens.
  const display = useMemo(() => composerDisplay(draft), [draft]);
  const displayCache = useRef(display);
  const displayOf = useCallback((text: string): ComposerDisplay => {
    if (displayCache.current.source !== text)
      displayCache.current = composerDisplay(text);
    return displayCache.current;
  }, []);

  const candidates = useMemo(() => {
    if (!query) return [];
    if (proposals) return proposals;
    if (query.kind === "skill")
      return filterSkillCandidates(query.query, skills);
    const matchedFiles = searched.filter(
      (candidate) => candidate.kind === "file",
    );
    const agentCandidates = filterMentionCandidates(query.query, []);
    return [...agentCandidates, ...matchedFiles].slice(0, 10);
  }, [proposals, query, searched, skills]);

  const cancelSearch = useCallback(() => {
    queryGeneration.current += 1;
    if (timerRef.current) clearTimeout(timerRef.current);
    timerRef.current = null;
  }, []);

  /** Ends the `@` or `/` query and any file search for it. */
  const clearQuery = useCallback(() => {
    setQuery(null);
    setSearched(NO_CANDIDATES);
    cancelSearch();
  }, [cancelSearch]);

  /** Replaces the draft from JavaScript, e.g. on send or for dictation. */
  const replaceDraft = useCallback(
    (text: string, selection: { start: number; end: number }) => {
      nativeSelectionRef.current = false;
      nativeEditTextRef.current = null;
      draftRef.current = text;
      selectionRef.current = selection;
      onDraftChange(text, selection);
    },
    [onDraftChange],
  );

  /** The chat changed: no native selection or query carries over. */
  const resetForContext = useCallback(() => {
    nativeSelectionRef.current = false;
    nativeEditTextRef.current = null;
    clearQuery();
  }, [clearQuery]);

  const refreshQuery = useCallback(
    (text: string, cursor: number) => {
      cancelSearch();
      const mention = detectMentionQuery(text, cursor);
      if (mention !== null) {
        setQuery({ kind: "mention", query: mention });
        setSearched(NO_CANDIDATES);
        if (onSearchMentions && !mention.toLowerCase().startsWith("agent:")) {
          const generation = queryGeneration.current;
          timerRef.current = setTimeout(() => {
            timerRef.current = null;
            void onSearchMentions(mention)
              .then((next) => {
                if (mounted.current && generation === queryGeneration.current)
                  setSearched(next);
              })
              .catch(() => {
                if (mounted.current && generation === queryGeneration.current)
                  setSearched(NO_CANDIDATES);
              });
          }, 150);
        }
        return;
      }
      // Skills apply when a turn starts; a steer cannot carry them.
      const slash = steering ? null : detectSlashQuery(text, cursor);
      if (slash !== null) {
        setSearched(NO_CANDIDATES);
        setQuery({ kind: "skill", query: slash });
      } else {
        setQuery(null);
        setSearched(NO_CANDIDATES);
      }
    },
    [cancelSearch, onSearchMentions, steering],
  );

  const changeText = useCallback(
    (shown: string) => {
      const previous = displayOf(draftRef.current);
      const edit = applyDisplayEdit(
        draftRef.current,
        shown,
        displayOffset(previous, selectionRef.current.start),
      );
      const next = displayOf(edit.draft);
      // Android reports the caret before the text, so it already belongs to
      // this edit; otherwise the caret follows the edited range.
      const nativeSelectionIsForThisEdit =
        nativeSelectionRef.current &&
        nativeEditTextRef.current === draftRef.current &&
        next.text === shown;
      const native = nativeShownSelectionRef.current;
      const nextSelection = nativeSelectionIsForThisEdit
        ? draftSelection(next, native)
        : { start: edit.cursor, end: edit.cursor };
      nativeSelectionRef.current = false;
      nativeEditTextRef.current = null;
      draftRef.current = edit.draft;
      editorTextRef.current = edit.draft;
      selectionRef.current = nextSelection;
      clearErrorRef.current();
      onDraftChange(edit.draft, nextSelection);
      refreshQuery(edit.draft, nextSelection.end);
      if (next.text !== shown) {
        // A mention went away whole or got a separator: the field shows the
        // draft again, with the caret where the edit left it.
        const caret = displayOffset(next, edit.cursor);
        requestAnimationFrame(() =>
          inputRef.current?.setSelection(caret, caret),
        );
      }
    },
    [displayOf, onDraftChange, refreshQuery],
  );

  const selectCandidate = useCallback(
    (candidate: MentionCandidate) => {
      if (!query) return;
      const currentSelection = selectionRef.current;
      const result =
        candidate.kind === "skill"
          ? consumeSlashQuery(draftRef.current, currentSelection.end)
          : applyMentionCandidate(
              draftRef.current,
              currentSelection.end,
              candidate,
            );
      if (
        candidate.kind === "skill" &&
        !selectedSkillIds.includes(candidate.insert)
      ) {
        onSelectedSkillIdsChange?.([...selectedSkillIds, candidate.insert]);
      }
      draftRef.current = result.text;
      // Keeps the focused editor; its next native edit corrects the height.
      editorTextRef.current = result.text;
      const nextSelection = { start: result.cursor, end: result.cursor };
      nativeSelectionRef.current = false;
      nativeEditTextRef.current = null;
      selectionRef.current = nextSelection;
      setQuery(null);
      setSearched(NO_CANDIDATES);
      clearErrorRef.current();
      cancelSearch();
      onDraftChange(result.text, nextSelection);
      const caret = displayOffset(displayOf(result.text), result.cursor);
      // A command, not `setNativeProps`: Fabric would keep re-applying a
      // selection prop on every later render and pull the caret back.
      requestAnimationFrame(() => {
        inputRef.current?.focus();
        inputRef.current?.setSelection(caret, caret);
      });
    },
    [
      cancelSearch,
      displayOf,
      onDraftChange,
      onSelectedSkillIdsChange,
      query,
      selectedSkillIds,
    ],
  );

  useEffect(() => {
    if (nativeSelectionRef.current) {
      if (draftRef.current !== draft) {
        draftRef.current = draft;
        nativeEditTextRef.current = draft;
      }
      return;
    }
    if (draftRef.current === draft) return;
    // Parent reset/prefill is distinct from a native edit; never leave a stale
    // @/slash proposal anchored to a prior draft or impose its old selection.
    onParentDraftRef.current();
    draftRef.current = draft;
    nativeSelectionRef.current = false;
    const next = { start: draft.length, end: draft.length };
    nativeEditTextRef.current = null;
    selectionRef.current = next;
    setQuery(null);
    setSearched(NO_CANDIDATES);
    clearErrorRef.current();
    cancelSearch();
  }, [cancelSearch, draft]);

  // Fabric sizes a multiline TextInput from the text native last reported, so
  // text replaced from JavaScript keeps the old height (react-native#59744):
  // a long draft cleared on send would leave a tall, empty composer. A fresh
  // editor measures the new draft; sending closes the keyboard anyway.
  useLayoutEffect(() => {
    if (editorTextRef.current === draft) return;
    editorTextRef.current = draft;
    setInputScrolls(false);
    setEditorKey((key) => key + 1);
  }, [draft]);

  // A prompt taken in for editing opens the keyboard, the caret at its end.
  // The frame lets the editor that measures the new draft mount first.
  useEffect(() => {
    if (!editingId) return;
    const frame = requestAnimationFrame(() => {
      const input = inputRef.current;
      if (!input) return;
      const end = displayOf(draftRef.current).text.length;
      input.focus();
      input.setSelection(end, end);
    });
    return () => {
      cancelAnimationFrame(frame);
    };
  }, [displayOf, editingId]);

  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      cancelSearch();
    };
  }, [cancelSearch]);

  const onSelectionChange = useCallback(
    (event: NativeSyntheticEvent<TextInputSelectionChangeEventData>) => {
      const shown = event.nativeEvent.selection;
      nativeSelectionRef.current = true;
      nativeEditTextRef.current = draftRef.current;
      nativeShownSelectionRef.current = shown;
      const next = draftSelection(displayOf(draftRef.current), shown);
      selectionRef.current = next;
      refreshQuery(draftRef.current, next.end);
    },
    [displayOf, refreshQuery],
  );

  return {
    inputRef,
    display,
    query,
    candidates,
    editorKey,
    inputScrolls,
    setInputScrolls,
    draftRef,
    selectionRef,
    changeText,
    selectCandidate,
    onSelectionChange,
    replaceDraft,
    clearQuery,
    resetForContext,
  };
}
