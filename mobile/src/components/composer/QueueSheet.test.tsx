import { Linking } from "react-native";
import {
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import type { NoticeSheetState } from "@opencuria/chat-core/composerSheets";
import type {
  HarnessScheduledMessage,
  HarnessSteer,
} from "@opencuria/chat-core/harness";
import { buildScheduledMessage } from "@opencuria/chat-core/harness.fixtures";
import { formatSendTime } from "@opencuria/chat-core/sendLater";
import { ThemeProvider } from "../../ui/theme";
import type { ComposerQueue } from "./ComposerSheets.types";
import { NoticeSheet, QueueSheet } from "./QueueSheet";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const SEND_AT = "2099-01-05T09:00:00.000Z";
const WHEN = formatSendTime(SEND_AT);

function queueOf(overrides: Partial<ComposerQueue> = {}): ComposerQueue {
  return {
    steers: [],
    scheduled: [],
    onWithdrawSteer: jest.fn(() => Promise.resolve()),
    onSendNow: jest.fn(() => Promise.resolve()),
    onReschedule: jest.fn(() => Promise.resolve()),
    onEdit: jest.fn(() => Promise.resolve()),
    onDelete: jest.fn(() => Promise.resolve()),
    ...overrides,
  };
}

function renderQueue(
  scheduled: HarnessScheduledMessage[],
  options: {
    queue?: ComposerQueue;
    sending?: HarnessSteer[];
    onChangeTime?: (message: HarnessScheduledMessage) => void;
  } = {},
) {
  const queue = options.queue ?? queueOf();
  render(
    <ThemeProvider>
      <QueueSheet
        steers={[]}
        sending={options.sending ?? []}
        scheduled={scheduled}
        queue={queue}
        onChangeTime={options.onChangeTime}
      />
    </ThemeProvider>,
  );
  return queue;
}

const later = buildScheduledMessage({
  id: "later-1",
  content: "Check\n  the   deploy ",
  send_at: SEND_AT,
});

describe("QueueSheet", () => {
  it("shows what is on its way to the server without actions", () => {
    renderQueue([], {
      sending: [
        {
          id: "message-1",
          content: "Use\npnpm",
          skill_ids: [],
          client_message_ids: [],
          created_at: "2026-12-26T08:00:00Z",
        },
      ],
    });
    expect(screen.getByTestId("composer-sending-row")).toBeTruthy();
    expect(screen.getByText("Sending…")).toBeTruthy();
    expect(screen.getByText("Use pnpm")).toBeTruthy();
    expect(screen.queryAllByRole("button")).toEqual([]);
  });

  it("previews a message on one line and names its time in the menu", () => {
    renderQueue([later]);
    // Exact texts: the queries' default normalizer collapses whitespace too.
    const exact = { normalizer: (text: string) => text };
    expect(screen.getByText("Check the deploy", exact)).toBeTruthy();
    expect(screen.getByText(WHEN)).toBeTruthy();
    expect(screen.getByTestId("composer-scheduled-menu-later-1")).toHaveProp(
      "accessibilityLabel",
      `${WHEN}: Check the deploy`,
    );
  });

  it("offers Change time only when the host can change it", () => {
    const onChangeTime = jest.fn();
    renderQueue([later], { onChangeTime });
    fireEvent.press(screen.getByTestId("composer-scheduled-menu-later-1"));
    expect(screen.getByRole("button", { name: "Send now" })).toBeEnabled();
    fireEvent.press(screen.getByRole("button", { name: "Change time" }));
    expect(onChangeTime).toHaveBeenCalledWith(later);
  });

  it("has no Change time without a host for it", () => {
    renderQueue([later]);
    fireEvent.press(screen.getByTestId("composer-scheduled-menu-later-1"));
    expect(screen.getByRole("button", { name: "Edit" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Change time" })).toBeNull();
  });

  it("sends a pending message now", async () => {
    const queue = renderQueue([later]);
    fireEvent.press(screen.getByTestId("composer-scheduled-menu-later-1"));
    fireEvent.press(screen.getByRole("button", { name: "Send now" }));
    await waitFor(() => {
      expect(queue.onSendNow).toHaveBeenCalledWith("later-1");
    });
    expect(queue.onDelete).not.toHaveBeenCalled();
  });

  it("shows a failed message's time when the error is empty", () => {
    renderQueue([
      buildScheduledMessage({
        id: "failed-1",
        content: "Run",
        send_at: SEND_AT,
        status: "failed",
        error: "",
      }),
    ]);
    expect(screen.getByText(`Not sent · ${WHEN}`)).toBeTruthy();
    expect(
      screen.getByRole("button", { name: `Not sent · ${WHEN}: Run` }),
    ).toBeTruthy();
  });

  it("keeps a failed action quiet for the host to report", async () => {
    const queue = queueOf({
      onDelete: jest.fn(() => Promise.reject(new Error("Offline"))),
    });
    renderQueue([later], { queue });
    fireEvent.press(screen.getByTestId("composer-scheduled-menu-later-1"));
    fireEvent.press(screen.getByRole("button", { name: "Delete" }));
    await waitFor(() => {
      expect(queue.onDelete).toHaveBeenCalledWith("later-1");
    });
    expect(screen.getByText("Check the deploy")).toBeTruthy();
  });
});

describe("NoticeSheet", () => {
  function renderNotice(
    notice: NoticeSheetState,
    onDismiss?: (messageId: string) => Promise<void>,
  ) {
    render(
      <ThemeProvider>
        <NoticeSheet notice={notice} onDismiss={onDismiss} />
      </ThemeProvider>,
    );
  }

  it("shows a stopped run as information without a failure caption", () => {
    renderNotice({ messageId: "m1", text: "Stopped by you", tone: "info" });
    expect(screen.getByTestId("composer-notice-sheet")).toHaveProp(
      "accessibilityRole",
      "alert",
    );
    expect(screen.getByText("Stopped by you")).toBeTruthy();
    expect(screen.queryByText("Run failed")).toBeNull();
  });

  it("keeps a long error selectable for copying", () => {
    renderNotice({ messageId: "m1", text: "Rate limited", tone: "error" });
    expect(screen.getByText("Run failed")).toBeTruthy();
    expect(screen.getByTestId("composer-notice-text")).toHaveProp(
      "selectable",
      true,
    );
  });

  describe("of a reached limit", () => {
    const usage = "https://chatgpt.com/settings/usage";
    const limit: NoticeSheetState = {
      messageId: "m1",
      text: `Limit reached. Usage: ${usage}`,
      tone: "error",
    };

    beforeEach(() => {
      jest.useFakeTimers({ now: new Date(2026, 10, 18, 14) });
    });
    afterEach(() => {
      jest.useRealTimers();
    });

    it.each([
      ["today", new Date(2026, 10, 18, 18, 40), /: Today, 0?(18|6):40/],
      ["tomorrow", new Date(2026, 10, 19, 1, 40), /: Tomorrow, 0?1:40/],
    ])("says that it resets %s", (_day, retryAt, expected) => {
      renderNotice({ ...limit, retryAt: retryAt.toISOString() });
      expect(screen.getByTestId("composer-notice-retry")).toHaveTextContent(
        expected,
      );
    });

    it("names no time when none is known", () => {
      renderNotice(limit);
      expect(screen.getByTestId("composer-notice-text")).toHaveTextContent(
        limit.text,
      );
      expect(screen.queryByTestId("composer-notice-retry")).toBeNull();
    });

    it("opens the usage page in the browser", () => {
      const open = jest
        .spyOn(Linking, "openURL")
        .mockRejectedValue(new Error("no browser"));
      renderNotice(limit);
      fireEvent.press(screen.getByRole("link", { name: usage }));
      expect(open).toHaveBeenCalledWith(usage);
    });
  });

  it("can be dismissed only when the host handles it", async () => {
    renderNotice({ messageId: "m1", text: "Rate limited", tone: "error" });
    expect(screen.queryByRole("button", { name: "Dismiss" })).toBeNull();

    const onDismiss = jest.fn(() => Promise.resolve());
    renderNotice({ messageId: "m2", text: "Gone", tone: "error" }, onDismiss);
    fireEvent.press(screen.getByRole("button", { name: "Dismiss" }));
    await waitFor(() => {
      expect(onDismiss).toHaveBeenCalledWith("m2");
    });
  });
});
