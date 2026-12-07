import {
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import type { HarnessPermissionRequest } from "@opencuria/chat-core/harness";
import { ThemeProvider } from "../../ui/theme";
import { PermissionSheet } from "./PermissionSheet";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const permission = (
  id: string,
  overrides: Partial<HarnessPermissionRequest> = {},
): HarnessPermissionRequest => ({
  request_id: id,
  session_id: "s1",
  workspace_id: "w1",
  tool: "bash",
  pattern: "rm -rf build",
  title: "Clean the build folder",
  ...overrides,
});

function sheet(
  requests: HarnessPermissionRequest[],
  options: { resolving?: boolean; collapsed?: boolean } = {},
  onResolve: jest.Mock = jest.fn(() => Promise.resolve()),
) {
  const onToggleCollapsed = jest.fn();
  render(
    <ThemeProvider>
      <PermissionSheet
        requests={requests}
        resolving={options.resolving ?? false}
        onResolve={onResolve}
        collapsed={options.collapsed ?? false}
        onToggleCollapsed={onToggleCollapsed}
      />
    </ThemeProvider>,
  );
  return { onResolve, onToggleCollapsed };
}

describe("PermissionSheet", () => {
  it("shows the tool, its title and the command it would run", () => {
    sheet([permission("p1")]);
    expect(screen.getByText("Permission required")).toBeTruthy();
    expect(
      screen.getByText("The agent wants to run a tool that needs approval."),
    ).toBeTruthy();
    expect(screen.getByText("bash")).toBeTruthy();
    expect(screen.getByText("Clean the build folder")).toBeTruthy();
    expect(screen.getByText("rm -rf build")).toBeTruthy();
  });

  it("names the subagent that asks and leaves out an empty pattern", () => {
    sheet([permission("p1", { agent_name: "explore", pattern: "" })]);
    expect(
      screen.getByText(/^The .* wants to run a tool/),
    ).not.toHaveTextContent(
      "The agent wants to run a tool that needs approval.",
    );
    // No empty command block: the pattern is the only selectable text.
    expect(screen.UNSAFE_queryAllByProps({ selectable: true })).toHaveLength(0);
  });

  it.each([
    ["Reject", "reject"],
    ["Approve once", "once"],
    ["Always allow", "always"],
  ])("answers %s for the shown request", async (title, response) => {
    const { onResolve } = sheet([permission("p1"), permission("p2")]);
    fireEvent.press(screen.getByRole("button", { name: "Next permission" }));
    fireEvent.press(screen.getByRole("button", { name: title }));
    await waitFor(() => {
      expect(onResolve).toHaveBeenCalledWith("p2", response);
    });
  });

  it("answers nothing while a decision is on its way", () => {
    const { onResolve } = sheet([permission("p1")], { resolving: true });
    expect(screen.getByRole("button", { name: "Reject" })).toBeDisabled();
    fireEvent.press(screen.getByRole("button", { name: "Always allow" }));
    expect(onResolve).not.toHaveBeenCalled();
  });

  it("keeps a failed decision quiet for the host to report", async () => {
    const onResolve = jest.fn(() => Promise.reject(new Error("Offline")));
    sheet([permission("p1")], {}, onResolve);
    fireEvent.press(screen.getByRole("button", { name: "Reject" }));
    await waitFor(() => {
      expect(onResolve).toHaveBeenCalled();
    });
  });

  it("folds to its header and shows nothing without requests", () => {
    sheet([permission("p1")], { collapsed: true });
    expect(screen.queryByText("Clean the build folder")).toBeNull();
    expect(
      screen.getByRole("button", { name: "Show permission required" }),
    ).toBeTruthy();
    sheet([]);
    expect(screen.queryByTestId("composer-permission-sheet")).toBeNull();
  });
});
