import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { TextInput, TextInputSelectionChangeEvent } from "react-native";
import {
  detectMentionQuery,
  detectSlashQuery,
  filterMentionCandidates,
  filterSkillCandidates,
  type MentionCandidate,
} from "@opencuria/chat-core/harnessMentions";
import { useLatest } from "../../ui/useLatest";
import type { ChatComposerProps, ComposerSkill } from "./ChatComposer.types";
import { ComposerEditorModel, type Selection } from "./composerEditorModel";

interface ActiveQuery {
  kind: "mention" | "skill";
  query: string;
}

/** Shared empty result, so clearing an empty list does not re-render. */
const NO_CANDIDATES: MentionCandidate[] = [];

/** The editor grows with its draft up to this height, then scrolls. */
export const INPUT_MAX_HEIGHT = 170;

/** Proposals win; skills for `/`; agents and found files for `@`. */
function queryCandidates({
  query,
  proposals,
  skills,
  searched,
}: {
  query: ActiveQuery | null;
  proposals: MentionCandidate[] | undefined;
  skills: ComposerSkill[];
  searched: MentionCandidate[];
}): MentionCandidate[] {
  if (!query) return [];
  if (proposals) return proposals;
  if (query.kind === "skill") return filterSkillCandidates(query.query, skills);
  const matchedFiles = searched.filter(
    (candidate) => candidate.kind === "file",
  );
  const agentCandidates = filterMentionCandidates(query.query, []);
  return [...agentCandidates, ...matchedFiles].slice(0, 10);
}

/**
 * The `@` mention or `/` skill query at the caret and its candidates; file
 * mentions are searched after a short pause.
 */
function useMentionQuery({
  onSearchMentions,
  proposals,
  skills,
  steering,
}: {
  onSearchMentions: ChatComposerProps["onSearchMentions"] | undefined;
  proposals: MentionCandidate[] | undefined;
  skills: ComposerSkill[];
  steering: boolean;
}) {
  const [query, setQuery] = useState<ActiveQuery | null>(null);
  const [searched, setSearched] = useState<MentionCandidate[]>(NO_CANDIDATES);
  const search = useRef({ generation: 0, mounted: true });
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const candidates = useMemo(
    () => queryCandidates({ query, proposals, skills, searched }),
    [proposals, query, searched, skills],
  );
  const cancelSearch = useCallback(() => {
    search.current.generation += 1;
    if (timer.current) clearTimeout(timer.current);
    timer.current = null;
  }, []);
  /** Ends the `@` or `/` query and any file search for it. */
  const clearQuery = useCallback(() => {
    setQuery(null);
    setSearched(NO_CANDIDATES);
    cancelSearch();
  }, [cancelSearch]);
  useEffect(() => {
    const state = search.current;
    state.mounted = true;
    return () => {
      state.mounted = false;
      cancelSearch();
    };
  }, [cancelSearch]);
  const searchFiles = useCallback(
    (mention: string) => {
      if (!onSearchMentions || mention.toLowerCase().startsWith("agent:"))
        return;
      const generation = search.current.generation;
      const current = () =>
        search.current.mounted && generation === search.current.generation;
      timer.current = setTimeout(() => {
        timer.current = null;
        void onSearchMentions(mention)
          .then((next) => {
            if (current()) setSearched(next);
          })
          .catch(() => {
            if (current()) setSearched(NO_CANDIDATES);
          });
      }, 150);
    },
    [onSearchMentions],
  );
  const refreshQuery = useCallback(
    (text: string, cursor: number) => {
      cancelSearch();
      setSearched(NO_CANDIDATES);
      const mention = detectMentionQuery(text, cursor);
      if (mention !== null) {
        setQuery({ kind: "mention", query: mention });
        searchFiles(mention);
        return;
      }
      // Skills apply when a turn starts; a steer cannot carry them.
      const slash = steering ? null : detectSlashQuery(text, cursor);
      setQuery(slash === null ? null : { kind: "skill", query: slash });
    },
    [cancelSearch, searchFiles, steering],
  );
  return { query, candidates, cancelSearch, clearQuery, refreshQuery };
}

/** Moves the native caret, and the focus with `focus`, after the frame. */
function placeCaret(
  input: { readonly current: TextInput | null },
  caret: number,
  focus: boolean,
): void {
  // A command, not `setNativeProps`: Fabric would keep re-applying a
  // selection prop on every later render and pull the caret back.
  requestAnimationFrame(() => {
    if (focus) input.current?.focus();
    input.current?.setSelection(caret, caret);
  });
}

/**
 * Fabric sizes a multiline TextInput from the text native last reported, so
 * text replaced from JavaScript keeps the old height (react-native#59744):
 * a long draft cleared on send would leave a tall, empty composer. A fresh
 * editor (new key) measures the new draft; sending closes the keyboard anyway.
 * Native edits report their text (`showNatively`), so they keep the editor.
 */
function useEditorRemount(draft: string) {
  const [inputScrolls, setInputScrolls] = useState(false);
  const [editor, setEditor] = useState({ key: 0, draft, text: draft });
  if (editor.draft !== draft) {
    const remount = editor.text !== draft;
    setEditor({ key: editor.key + (remount ? 1 : 0), draft, text: draft });
    if (remount) setInputScrolls(false);
  }
  const showNatively = useCallback((text: string) => {
    setEditor((current) => ({ ...current, text }));
  }, []);
  return { editorKey: editor.key, inputScrolls, setInputScrolls, showNatively };
}

interface ComposerEditorOptions {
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
}

/**
 * A prompt taken in for editing opens the keyboard, the caret at its end.
 * The frame lets the editor that measures the new draft mount first.
 */
function useEditingFocus(
  editingId: string | undefined,
  model: ComposerEditorModel,
  input: { readonly current: TextInput | null },
): void {
  useEffect(() => {
    if (!editingId) return;
    const frame = requestAnimationFrame(() => {
      if (!input.current) return;
      const end = model.displayOf(model.draft).text.length;
      input.current.focus();
      input.current.setSelection(end, end);
    });
    return () => {
      cancelAnimationFrame(frame);
    };
  }, [editingId, input, model]);
}

interface EditDeps {
  model: ComposerEditorModel;
  inputRef: { readonly current: TextInput | null };
  onDraftChange: ChatComposerProps["onDraftChange"];
  showNatively: (text: string) => void;
  latest: () => { clearError: () => void };
}

/** A native edit of the field: the draft follows, the query too. */
function useNativeEdit({
  model,
  inputRef,
  onDraftChange,
  showNatively,
  latest,
  refreshQuery,
}: EditDeps & {
  refreshQuery: (text: string, cursor: number) => void;
}): (shown: string) => void {
  return useCallback(
    (shown: string) => {
      const change = model.edit(shown);
      showNatively(change.draft);
      latest().clearError();
      onDraftChange(change.draft, change.selection);
      refreshQuery(change.draft, change.selection.end);
      if (change.caret !== null) placeCaret(inputRef, change.caret, false);
    },
    [inputRef, latest, model, onDraftChange, refreshQuery, showNatively],
  );
}

/** A picked candidate goes into the draft (a skill also into the skills). */
function useCandidatePick({
  model,
  inputRef,
  onDraftChange,
  showNatively,
  latest,
  query,
  clearQuery,
  selectedSkillIds,
  onSelectedSkillIdsChange,
}: EditDeps & {
  query: ActiveQuery | null;
  clearQuery: () => void;
  selectedSkillIds: string[];
  onSelectedSkillIdsChange: ((ids: string[]) => void) | undefined;
}): (candidate: MentionCandidate) => void {
  return useCallback(
    (candidate: MentionCandidate) => {
      if (!query) return;
      if (
        candidate.kind === "skill" &&
        !selectedSkillIds.includes(candidate.insert)
      )
        onSelectedSkillIdsChange?.([...selectedSkillIds, candidate.insert]);
      const change = model.insert(candidate);
      // Keeps the focused editor; its next native edit corrects the height.
      showNatively(change.draft);
      clearQuery();
      latest().clearError();
      onDraftChange(change.draft, change.selection);
      if (change.caret !== null) placeCaret(inputRef, change.caret, true);
    },
    [
      clearQuery,
      inputRef,
      latest,
      model,
      onDraftChange,
      onSelectedSkillIdsChange,
      query,
      selectedSkillIds,
      showNatively,
    ],
  );
}

/**
 * The controlled editor of the composer: the draft shown with file mentions by
 * name, its selection (the native input owns the caret, see
 * `ComposerEditorModel`) and the `@` mention and `/` skill queries with their
 * candidates.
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
}: ComposerEditorOptions) {
  const inputRef = useRef<TextInput>(null);
  const [model] = useState(() => new ComposerEditorModel(draft));
  const mentions = useMentionQuery({
    onSearchMentions,
    proposals,
    skills,
    steering,
  });
  const { cancelSearch, clearQuery, refreshQuery, query } = mentions;
  const { showNatively, ...remount } = useEditorRemount(draft);
  const latest = useLatest({ clearError, onParentDraft });
  const display = useMemo(() => model.displayOf(draft), [draft, model]);

  /** Replaces the draft from JavaScript, e.g. on send or for dictation. */
  const replaceDraft = useCallback(
    (text: string, selection: Selection) => {
      model.replace(text, selection);
      onDraftChange(text, selection);
    },
    [model, onDraftChange],
  );
  /** The chat changed: no native selection or query carries over. */
  const resetForContext = useCallback(() => {
    model.forgetNative();
    clearQuery();
  }, [clearQuery, model]);
  const edits = { model, inputRef, onDraftChange, showNatively, latest };
  const changeText = useNativeEdit({ ...edits, refreshQuery });
  const selectCandidate = useCandidatePick({
    ...edits,
    query,
    clearQuery,
    selectedSkillIds,
    onSelectedSkillIdsChange,
  });
  useEffect(() => {
    if (!model.follow(draft)) return;
    // Never leave a stale @/slash proposal anchored to a prior draft.
    latest().onParentDraft();
    clearQuery();
    latest().clearError();
  }, [clearQuery, draft, latest, model]);
  useEditingFocus(editingId, model, inputRef);
  const onSelectionChange = useCallback(
    (event: TextInputSelectionChangeEvent) => {
      const next = model.select(event.nativeEvent.selection);
      refreshQuery(model.draft, next.end);
    },
    [model, refreshQuery],
  );

  return {
    inputRef,
    display,
    query,
    candidates: mentions.candidates,
    ...remount,
    model,
    changeText,
    selectCandidate,
    onSelectionChange,
    replaceDraft,
    clearQuery,
    resetForContext,
    cancelSearch,
  };
}
