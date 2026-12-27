import type {
  ComposerSheet,
  NoticeSheetState,
} from "@opencuria/chat-core/composerSheets";
import type {
  HarnessPermissionRequest,
  HarnessPermissionResponse,
  HarnessQuestionRequest,
  HarnessScheduledMessage,
  HarnessSteer,
} from "@opencuria/chat-core/harness";
import type { MentionCandidate } from "@opencuria/chat-core/harnessMentions";

/** Pending agent gates; the host owns their transport and reports failures. */
export interface ComposerGates {
  questions: HarnessQuestionRequest[];
  permissions: HarnessPermissionRequest[];
  /** An answer to a pending question is on its way. */
  submitting?: boolean;
  /** A permission decision is on its way. */
  resolving?: boolean;
  onSubmitQuestion: (
    requestId: string,
    answers: string[],
  ) => void | Promise<void>;
  onSkipQuestion: (requestId: string) => void | Promise<void>;
  onResolvePermission: (
    requestId: string,
    response: HarnessPermissionResponse,
  ) => void | Promise<void>;
}

/** Actions on outgoing messages; the host owns their transport. */
export interface ComposerQueue {
  /** Messages queued for the running turn (FIFO). */
  steers: HarnessSteer[];
  /** Messages on their way that the server has not answered yet. */
  sending?: readonly HarnessSteer[];
  /** Messages scheduled for later, earliest first. */
  scheduled: HarnessScheduledMessage[];
  /** False while the chat cannot take a message, e.g. a stopped workspace. */
  canSendNow?: boolean;
  /** Puts a queued message back into the composer. */
  onWithdrawSteer: (steerId: string) => void | Promise<void>;
  onSendNow: (messageId: string) => void | Promise<void>;
  onReschedule: (messageId: string, sendAt: Date) => void | Promise<void>;
  /** Puts a scheduled message back into the composer. */
  onEdit: (messageId: string) => void | Promise<void>;
  onDelete: (messageId: string) => void | Promise<void>;
}

/** The open chat's failed or stopped run (`runNotice`); the host dismisses it. */
export interface ComposerNotice {
  notice: NoticeSheetState | null;
  onDismiss?: (messageId: string) => void | Promise<void>;
}

export interface ComposerSheetStackProps {
  /** Ordered by `buildComposerSheets`; only the first sheet is interactive. */
  sheets: ComposerSheet[];
  gates?: ComposerGates | undefined;
  queue?: ComposerQueue | undefined;
  onDismissNotice?: ComposerNotice["onDismiss"];
  /** Opens a date and time picker for a scheduled message. */
  onChangeTime?: (message: HarnessScheduledMessage) => void;
  onSelectCandidate: (candidate: MentionCandidate) => void;
  testID?: string;
}
