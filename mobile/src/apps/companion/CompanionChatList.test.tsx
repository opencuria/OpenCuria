import { render, screen } from "@testing-library/react-native";
import type { HarnessConversation } from "@opencuria/chat-core/harness";
import { ThemeProvider } from "../../ui/theme";
import { buildConversation } from "../../workspaceChat/workspaceChat.fixtures";
import { CompanionChatList } from "./CompanionChatList";

interface RowProps {
  conversation: HarnessConversation;
  inbox: boolean;
  selected: boolean;
  actionsDisabled: boolean;
  offline: boolean;
  onPress: () => void;
  onAction: (action: string) => void;
}
const mockRows: RowProps[] = [];
jest.mock("../../components/SidebarRows", () => ({
  ConversationRow: (props: RowProps) => {
    mockRows.push(props);
    return null;
  },
}));

function list(
  conversations: HarnessConversation[],
  overrides: { offline?: boolean; actionsDisabled?: boolean } = {},
) {
  const onSelect = jest.fn();
  const onAction = jest.fn();
  render(
    <ThemeProvider>
      <CompanionChatList
        conversations={conversations}
        activeSessionId="s2"
        offline={overrides.offline ?? false}
        actionsDisabled={overrides.actionsDisabled ?? false}
        onSelect={onSelect}
        onAction={onAction}
      />
    </ThemeProvider>,
  );
  return { onSelect, onAction };
}

beforeEach(() => {
  mockRows.length = 0;
});

describe("CompanionChatList", () => {
  it("lists the workspace's chats as sidebar rows, marking the open one", () => {
    const first = buildConversation("s1");
    const second = buildConversation("s2");
    const { onSelect, onAction } = list([first, second], {
      actionsDisabled: true,
    });
    expect(
      mockRows.map((row) => [row.conversation.session_id, row.selected]),
    ).toEqual([
      ["s1", false],
      ["s2", true],
    ]);
    expect(mockRows[0]).toMatchObject({
      inbox: false,
      actionsDisabled: true,
      offline: false,
    });
    mockRows[0]?.onPress();
    mockRows[1]?.onAction("rename");
    expect(onSelect).toHaveBeenCalledWith(first);
    expect(onAction).toHaveBeenCalledWith(second, "rename");
  });

  it("says when there are no chats, offline those saved here", () => {
    list([]);
    expect(screen.getByText("No chats yet.")).toBeTruthy();
    list([], { offline: true });
    expect(screen.getByText("No chats are saved on this device.")).toBeTruthy();
  });
});
