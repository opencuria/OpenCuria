import { Text } from "react-native";
import { render } from "@testing-library/react-native";
import { Drawer } from "./Drawer";
import type { DrawerProps } from "./Drawer.types";
import { ThemeProvider } from "./theme";

/** A subagent chat inside the drawer. */
export const subagent = {
  title: "Map the API",
  subtitle: "Explorer · Working…",
  backTitle: "Fix tests",
};

/** Renders the drawer around a chat with spied handlers; returns them. */
export function renderDrawer(
  props: Partial<DrawerProps> = {},
  mode: "dark" | "light" = "dark",
) {
  const handlers = {
    onOpen: jest.fn(),
    onClose: jest.fn(),
    onCreate: jest.fn(),
    onTools: jest.fn(),
    onMenuAction: jest.fn(),
  };
  const element = (extra: Partial<DrawerProps>) => (
    <ThemeProvider initialMode={mode}>
      <Drawer
        visible={false}
        title="backend"
        navigation={<Text>Workspaces</Text>}
        canCreate
        canOpenTools
        menuActions={[
          { id: "rename", title: "Rename", symbol: "pencil" },
          { id: "delete", title: "Delete", destructive: true, disabled: true },
        ]}
        {...handlers}
        {...props}
        {...extra}
      >
        <Text>Transcript</Text>
      </Drawer>
    </ThemeProvider>
  );
  const view = render(element({}));
  return {
    ...handlers,
    rerender: (extra: Partial<DrawerProps>) => {
      view.rerender(element(extra));
    },
  };
}
