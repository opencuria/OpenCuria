import { Text } from "react-native";
import { fireEvent, render, screen } from "@testing-library/react-native";
import type { WorkspaceConversationGroup } from "@opencuria/chat-core/conversationGroups";
import type { HarnessConversation } from "@opencuria/chat-core/harness";
import { buildHarnessConversation } from "@opencuria/chat-core/harness.fixtures";
import type { Workspace } from "@opencuria/client/types/workspaces";
import { buildWorkspace } from "@opencuria/client/types/workspaces.fixtures";
import { field, prop } from "../ui/testing.fixtures";
import { ThemeProvider } from "../ui/theme";
import { ConversationRow, SectionHeader, WorkspaceHeader } from "./SidebarRows";

// Every icon is a View named after it.
jest.mock("lucide-react-native", () => {
  const React = require("react") as typeof import("react");
  const { View } = require("react-native") as typeof import("react-native");
  return new Proxy(
    {},
    {
      get: (_target, name) => () =>
        React.createElement(View, { testID: `icon-${String(name)}` }),
    },
  );
});

function wrap(node: React.JSX.Element) {
  return render(<ThemeProvider>{node}</ThemeProvider>);
}

const now = Date.now();
const fiveMinutesAgo = new Date(now - 5 * 60_000).toISOString();

function row(
  patch: Partial<HarnessConversation> = {},
  options: {
    inbox?: boolean;
    offline?: boolean;
    actionsDisabled?: boolean;
  } = {},
) {
  const onPress = jest.fn();
  const onAction = jest.fn();
  const conversation = buildHarnessConversation({
    session_id: "s1",
    title: "Fix login",
    workspace_name: "Billing",
    last_message_at: fiveMinutesAgo,
    ...patch,
  });
  wrap(
    <ConversationRow
      conversation={conversation}
      inbox={options.inbox ?? false}
      selected={false}
      actionsDisabled={options.actionsDisabled ?? false}
      offline={options.offline ?? false}
      onPress={onPress}
      onAction={onAction}
    />,
  );
  return { onPress, onAction };
}

/** The accessibility action names of the row. */
function actionNames(testID: string): unknown[] {
  const actions = prop(screen.getByTestId(testID), "accessibilityActions");
  return Array.isArray(actions)
    ? actions.map((action) => field(action, "name"))
    : [];
}

describe("ConversationRow", () => {
  it("shows the title and the time since the last message and opens the chat", () => {
    const { onPress } = row();
    expect(screen.getByText("Fix login")).toBeTruthy();
    expect(screen.getByText("5m")).toBeTruthy();
    expect(screen.getByLabelText("Fix login, 5m")).toBeTruthy();
    fireEvent.press(screen.getByTestId("s1"));
    expect(onPress).toHaveBeenCalledTimes(1);
  });

  it("names the workspace instead of the time in the inbox", () => {
    row({}, { inbox: true });
    expect(screen.getByTestId("inbox-s1")).toBeTruthy();
    expect(screen.getByLabelText("Fix login, Billing")).toBeTruthy();
  });

  it("falls back to a title for an untitled chat", () => {
    row({ title: "  " });
    expect(screen.getByText("New chat")).toBeTruthy();
  });

  it.each<[Partial<HarnessConversation>, string, string]>([
    [
      { needs_attention: true, attention_kind: "question" },
      "Question waiting",
      "icon-MessageCircleQuestion",
    ],
    [
      { needs_attention: true, attention_kind: "permission" },
      "Permission required",
      "icon-ShieldAlert",
    ],
    [
      { needs_attention: true, attention_kind: "both" },
      "Permission and question waiting",
      "icon-CircleAlert",
    ],
    [
      { needs_attention: true, attention_kind: "" },
      "Action required",
      "icon-CircleAlert",
    ],
    [{ status: "busy" }, "Working", ""],
    [{ unread: true }, "Unread", "icon-MessageCircle"],
  ])("announces the state %j", (patch, status, icon) => {
    row({ ...patch, unread: patch.unread ?? false });
    expect(screen.getByLabelText(`Fix login, ${status}, 5m`)).toBeTruthy();
    if (icon) expect(screen.getByTestId(icon)).toBeTruthy();
    else expect(screen.queryByTestId("icon-MessageCircle")).toBeNull();
  });

  it("puts waiting and unread chats in bold", () => {
    row({ unread: true });
    expect(screen.getByText("Fix login")).toHaveStyle({ fontWeight: "600" });
    screen.unmount();
    row();
    expect(screen.getByText("Fix login")).toHaveStyle({ fontWeight: "400" });
  });

  it("offers rename, mark as unread and delete in its menu and runs the choice", () => {
    const { onAction } = row();
    expect(actionNames("s1")).toEqual(["rename", "read", "delete"]);
    fireEvent.press(screen.getByLabelText("Actions for Fix login"));
    fireEvent.press(screen.getByLabelText("Mark as unread"));
    expect(onAction).toHaveBeenCalledWith("read");
  });

  it("offers marking an unread chat as read", () => {
    row({ unread: true });
    fireEvent.press(screen.getByLabelText("Actions for Fix login"));
    expect(screen.getByLabelText("Mark as read")).toBeTruthy();
  });

  it("leaves only marking while workspace operations disable the menu", () => {
    const { onAction } = row({}, { actionsDisabled: true });
    expect(actionNames("s1")).toEqual(["read"]);
    fireEvent.press(screen.getByLabelText("Actions for Fix login"));
    expect(screen.getByLabelText("Rename")).toBeDisabled();
    fireEvent(screen.getByTestId("s1"), "accessibilityAction", {
      nativeEvent: { actionName: "read" },
    });
    expect(onAction).toHaveBeenCalledWith("read");
  });

  it("offers no menu and no actions offline", () => {
    row({}, { offline: true });
    expect(actionNames("s1")).toEqual([]);
    expect(screen.queryByLabelText("Actions for Fix login")).toBeNull();
  });
});

describe("WorkspaceHeader", () => {
  function group(
    workspace: Workspace | null,
    patch: Partial<WorkspaceConversationGroup<Workspace>> = {},
  ): WorkspaceConversationGroup<Workspace> {
    return {
      workspaceId: "w1",
      name: "Billing",
      workspace,
      online: true,
      conversations: [],
      ...patch,
    };
  }

  function header(
    target: WorkspaceConversationGroup<Workspace>,
    options: { expanded?: boolean; offline?: boolean } = {},
  ) {
    const onToggle = jest.fn();
    const onCreate = jest.fn();
    wrap(
      <WorkspaceHeader
        group={target}
        expanded={options.expanded ?? true}
        offline={options.offline ?? false}
        active={false}
        onToggle={onToggle}
        onCreate={onCreate}
      />,
    );
    return { onToggle, onCreate };
  }

  const newChat = () => screen.getByLabelText("New chat in Billing");

  it("collapses and starts a chat in a ready workspace", () => {
    const { onToggle, onCreate } = header(group(buildWorkspace()));
    fireEvent.press(screen.getByLabelText("Collapse workspace Billing"));
    expect(onToggle).toHaveBeenCalledTimes(1);
    fireEvent.press(newChat());
    expect(onCreate).toHaveBeenCalledTimes(1);
    expect(screen.queryByTestId("workspace-busy-w1")).toBeNull();
  });

  it("offers expanding a collapsed workspace", () => {
    header(group(buildWorkspace()), { expanded: false });
    expect(screen.getByLabelText("Expand workspace Billing")).toBeTruthy();
    expect(screen.getByTestId("icon-ChevronRight")).toBeTruthy();
  });

  it("names a running operation, spins and starts no chat meanwhile", () => {
    header(group(buildWorkspace({ active_operation: "capturing_image" })));
    expect(screen.getByText("capturing image")).toBeTruthy();
    expect(screen.getByTestId("workspace-busy-w1")).toBeTruthy();
    expect(newChat()).toBeDisabled();
  });

  it("spins while a chat works or a session is active", () => {
    header(
      group(buildWorkspace(), {
        conversations: [buildHarnessConversation({ status: "busy" })],
      }),
    );
    expect(screen.getByTestId("workspace-busy-w1")).toBeTruthy();
    screen.unmount();
    header(group(buildWorkspace({ has_active_session: true })));
    expect(screen.getByTestId("workspace-busy-w1")).toBeTruthy();
  });

  it("says Offline for a workspace whose runner is gone and starts no chat", () => {
    header(group(buildWorkspace({ runner_online: false }), { online: false }));
    expect(screen.getByText("Offline")).toBeTruthy();
    expect(newChat()).toBeDisabled();
  });

  it("starts no chat in a stopped workspace", () => {
    header(group(buildWorkspace({ status: "stopped" })));
    expect(newChat()).toBeDisabled();
    expect(screen.queryByText("Offline")).toBeNull();
  });

  it("reports chats of an unknown workspace without offering a new one", () => {
    header(
      group(null, {
        online: false,
        conversations: [buildHarnessConversation({ status: "busy" })],
      }),
    );
    expect(screen.getByText("Offline")).toBeTruthy();
    expect(screen.getByTestId("workspace-busy-w1")).toBeTruthy();
    expect(newChat()).toBeDisabled();
  });

  it("shows no states and no new chat for saved chats offline", () => {
    header(
      group(buildWorkspace({ active_operation: "starting" }), {
        online: false,
        conversations: [buildHarnessConversation({ status: "busy" })],
      }),
      { offline: true },
    );
    expect(screen.queryByText("Offline")).toBeNull();
    expect(screen.queryByText("starting")).toBeNull();
    expect(screen.queryByTestId("workspace-busy-w1")).toBeNull();
    expect(screen.queryByLabelText("New chat in Billing")).toBeNull();
  });
});

describe("SectionHeader", () => {
  it("shows its title, count and trailing control", () => {
    wrap(
      <SectionHeader
        title="Inbox"
        count={3}
        trailing={<Text>Mark all</Text>}
      />,
    );
    expect(screen.getByText("Inbox")).toBeTruthy();
    expect(screen.getByText("3")).toBeTruthy();
    expect(screen.getByText("Mark all")).toBeTruthy();
  });
});
