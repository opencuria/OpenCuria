import type { MentionCandidate } from "@opencuria/chat-core/harnessMentions";
import type { ComposerAttachment } from "../../platform/pickers";
import type { NativeMenuAction } from "../../ui/NativeMenu";
import type { ComposerVoice } from "../../voice/composerVoice";
import type {
  ComposerGates,
  ComposerNotice,
  ComposerQueue,
} from "./ComposerSheets.types";

export interface ComposerSkill {
  id: string;
  name: string;
  description?: string;
}
export interface ComposerSettingsSummary {
  harness?: string;
  /** "plan" or "build" for the built-in modes; engines may name others. */
  mode?: string;
  model?: string;
  effort?: string;
}
/** The workspace a new chat's prompt goes to, and the menu to change it. */
export interface ComposerWorkspace {
  name: string;
  /** One action per workspace; `selected` marks the current one. */
  actions: NativeMenuAction[];
  onSelect: (id: string) => void;
}

/** A sent prompt the field holds for editing. */
interface ComposerEditing {
  /** The edited message; a new id focuses the field again. */
  id: string;
  onCancel: () => void;
}

/** What the composer hands to its host when sending or scheduling. */
export interface ComposerSubmission {
  text: string;
  skillIds: string[];
  attachments: ComposerAttachment[];
}

export interface ChatComposerProps {
  draft: string;
  onDraftChange: (
    draft: string,
    selection: { start: number; end: number },
  ) => void;
  /**
   * Takes the draft over; the composer is empty meanwhile. The host reports a
   * failure and then puts the text back into the draft.
   */
  onSend: (value: ComposerSubmission) => void | Promise<void>;
  /**
   * Schedules the draft like `onSend` sends it. Enables "Send later" on a
   * long press of the send button.
   */
  onSchedule?: (
    value: ComposerSubmission,
    sendAt: Date,
  ) => void | Promise<void>;
  onStop?: () => void | Promise<void>;
  /** A run or a send is in progress: Stop is available. */
  busy?: boolean;
  /**
   * The agent is working: a message steers the running turn, so the composer
   * offers Send next to a compact Stop while there is a draft.
   */
  steering?: boolean;
  disabled?: boolean;
  /**
   * False keeps the draft editable but neither sends it nor adds attachments,
   * e.g. offline.
   */
  canSend?: boolean;
  /** A new chat has no model yet: the draft stays, Send waits for one. */
  missingModel?: boolean;
  placeholder?: string;
  /** Workspace picker above the editor; hosts pass it only for new chats. */
  workspace?: ComposerWorkspace;
  /** Summary shown on the model control; pressing it calls `onSettings`. */
  settings?: ComposerSettingsSummary;
  onSettings?: () => void;
  skills?: ComposerSkill[];
  selectedSkillIds?: string[];
  onSelectedSkillIdsChange?: (ids: string[]) => void;
  attachments?: ComposerAttachment[];
  onAttachmentsChange?: (files: ComposerAttachment[]) => void;
  /** Optional parent-owned asynchronous workspace file lookup for `@` queries. */
  onSearchMentions?: (query: string) => Promise<MentionCandidate[]>;
  /** Parent may pass freshly fetched mention/skill results while a query is active. */
  proposals?: MentionCandidate[] | undefined;
  /** Changes when the owning chat/workspace context changes; invalidates transient work. */
  contextKey?: string | number;
  /** Native platform adapters return selected records; the parent owns permissions and upload. */
  onTakePhoto?: () => Promise<ComposerAttachment | ComposerAttachment[] | null>;
  onChoosePhotos?: () => Promise<
    ComposerAttachment | ComposerAttachment[] | null
  >;
  onChooseFiles?: () => Promise<
    ComposerAttachment | ComposerAttachment[] | null
  >;
  /** Pending questions and permissions, shown as sheets above the editor. */
  gates?: ComposerGates | undefined;
  /** Queued steers and scheduled messages, shown as a sheet above the editor. */
  queue?: ComposerQueue;
  /** The chat's failed or stopped run, shown as a sheet above the editor. */
  notice?: ComposerNotice | undefined;
  /**
   * The draft is a sent prompt being edited: a banner above the field cancels
   * it, and `onSend` receives the edit.
   */
  editing?: ComposerEditing;
  /**
   * Dictation: a microphone takes the send button's place while the draft is
   * empty. Transcripts of this chat arrive at the end of the draft.
   */
  voice?: ComposerVoice;
  testID?: string;
}
