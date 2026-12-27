/** The lists of one chat snapshot. */

import type {
  HarnessPermissionRequest,
  HarnessSession,
  HarnessSteer,
} from "@opencuria/chat-core/harness";
import {
  cloneQuestionRequest,
  cloneScheduledMessage,
  cloneSession,
  cloneTodo,
} from "./chatSnapshot";
import { SnapshotList } from "./snapshotList";

/** Each list keeps its copies until its items change. */
export class SnapshotLists {
  readonly sessions = new SnapshotList(cloneSession);
  readonly lineage = new SnapshotList<HarnessSession>((session) =>
    this.sessions.copy(session),
  );
  readonly todos = new SnapshotList(cloneTodo);
  readonly steers = new SnapshotList<HarnessSteer>((steer) => ({ ...steer }));
  readonly scheduled = new SnapshotList(cloneScheduledMessage);
  readonly permissions = new SnapshotList<HarnessPermissionRequest>(
    (request) => ({ ...request }),
  );
  readonly questions = new SnapshotList(cloneQuestionRequest);
}
