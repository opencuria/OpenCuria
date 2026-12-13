import React from "react";
import { Text } from "react-native";
import { render } from "@testing-library/react-native";
import { useChromeTopInset } from "./chromeInset";
import { SheetStack } from "./SheetStack";
import type { SheetPage, SheetStackProps } from "./SheetStack.types";
import { ThemeProvider } from "./theme";

/** Shows the bar inset a page's content scrolls beneath. */
function Inset({ name }: { name: string }) {
  return React.createElement(
    Text,
    { testID: `${name}-inset` },
    useChromeTopInset(),
  );
}

/** A chat list as the first page. */
export const rootPage: SheetPage = {
  title: "Chats",
  children: React.createElement(Inset, { name: "root" }),
  testID: "chats",
};

/** A chat pushed onto the list, with the workspace as subtitle. */
export const detailPage: SheetPage = {
  title: "Fix tests",
  subtitle: "backend",
  children: React.createElement(Inset, { name: "detail" }),
  testID: "chat",
};

/** Renders a stack of `rootPage`; returns its handlers and a rerender. */
export function renderSheetStack(
  props: Partial<SheetStackProps> = {},
  mode: "dark" | "light" = "dark",
) {
  const handlers = { onDetailShownChange: jest.fn(), onBarHeight: jest.fn() };
  const element = (extra: Partial<SheetStackProps>) =>
    React.createElement(
      ThemeProvider,
      { initialMode: mode },
      React.createElement(SheetStack, {
        root: rootPage,
        detailShown: false,
        ...handlers,
        ...props,
        ...extra,
      }),
    );
  const view = render(element({}));
  return {
    ...handlers,
    rerender: (extra: Partial<SheetStackProps>) => {
      view.rerender(element(extra));
    },
  };
}
