import React from "react";
import { Platform, View, useWindowDimensions } from "react-native";
import {
  Button as SwiftButton,
  Host,
  Menu,
  NavigationSplitView,
  RNHostView,
  Toolbar,
  ToolbarItem,
} from "@expo/ui/swift-ui";
import {
  disabled,
  labelStyle,
  navigationBarTitleDisplayMode,
  navigationTitle,
} from "@expo/ui/swift-ui/modifiers";
import {
  NavigationContainer,
  NavigationIndependentTree,
} from "expo-router/react-navigation";
import {
  createNativeStackNavigator,
  type NativeStackHeaderItem,
} from "expo-router/native-stack";
import type { NativeSymbol } from "./controls.types";
import type { DrawerProps } from "./Drawer.types";
import { HeaderChromeInset, navigationTheme } from "./NativeScreen";
import { NavigationTitle } from "./NavigationTitle";
import { SlideDrawer } from "./SlideDrawer";
import { useTheme } from "./theme";
import { MenuActionButton } from "./MenuActionButton.ios";
import { definedProps } from "./definedProps";
import { useLatest } from "./useLatest";

type Routes = Record<"chat", undefined>;
const Stack = createNativeStackNavigator<Routes>();
/** iOS 26 bar items float as liquid glass above content; older systems blur the bar. */
const LIQUID_GLASS = Number.parseInt(String(Platform.Version), 10) >= 26;
/** Room a centered title leaves on each side for one bar button and its margins. */
const TITLE_SIDE_INSET = 68;

/**
 * iPhone: the sidebar slides in beneath the chat, whose transparent native bar
 * keeps its liquid-glass items. iPad keeps the adaptive split view.
 */
export function Drawer(props: DrawerProps): React.JSX.Element {
  return Platform.OS === "ios" && Platform.isPad ? (
    <SplitDrawer {...props} />
  ) : (
    <SlideDrawer
      open={props.visible}
      onOpen={props.onOpen}
      onClose={props.onClose}
      sidebar={props.navigation}
    >
      <ChatStack {...props} />
    </SlideDrawer>
  );
}

type LatestProps = () => DrawerProps;

/*
 * The bar items follow the props of the render that builds them; their
 * handlers read the latest props when pressed. (`latest()` during render
 * still returns the previous render's props.)
 */
function leftItems(
  props: DrawerProps,
  latest: LatestProps,
): NativeStackHeaderItem[] {
  const { detail } = props;
  return [
    detail
      ? {
          type: "button",
          label: "Back",
          icon: { type: "sfSymbol", name: "chevron.backward" },
          accessibilityLabel: `Back to ${detail.backTitle}`,
          onPress: () => latest().detail?.onBack(),
        }
      : {
          type: "button",
          label: "Open sidebar",
          icon: { type: "sfSymbol", name: "line.3.horizontal" },
          onPress: () => {
            latest().onOpen();
          },
        },
  ];
}

function chatItems(
  props: DrawerProps,
  latest: LatestProps,
): NativeStackHeaderItem[] {
  return [
    {
      type: "button",
      label: "New chat",
      icon: { type: "sfSymbol", name: "plus.bubble" },
      disabled: !props.canCreate,
      onPress: () => {
        latest().onCreate();
      },
    },
    {
      type: "button",
      label: "Git, Desktop, Terminal & Files",
      icon: { type: "sfSymbol", name: "arrow.triangle.branch" },
      disabled: !props.canOpenTools,
      onPress: () => {
        latest().onTools();
      },
    },
  ];
}

function overflowMenu(
  props: DrawerProps,
  latest: LatestProps,
): NativeStackHeaderItem {
  const { title, menuActions } = props;
  return {
    type: "menu",
    label: "More",
    icon: { type: "sfSymbol", name: "ellipsis" },
    changesSelectionAsPrimaryAction: false,
    menu: {
      title,
      // Native-stack otherwise makes this a single-selection menu, so
      // UIKit checks the last command the user ran.
      multiselectable: true,
      items: menuActions.map((action) => ({
        type: "action" as const,
        label: action.title,
        ...definedProps({
          icon: action.symbol
            ? { type: "sfSymbol" as const, name: action.symbol as NativeSymbol }
            : undefined,
          destructive: action.destructive,
          disabled: action.disabled,
        }),
        onPress: () => {
          latest().onMenuAction(action.id);
        },
      })),
    },
  };
}

function rightItems(
  props: DrawerProps,
  latest: LatestProps,
): NativeStackHeaderItem[] {
  const { detail, menuActions } = props;
  return [
    // A subagent page keeps only its overflow menu, like a pushed detail view.
    ...(detail ? [] : chatItems(props, latest)),
    // An empty menu (offline) is left out.
    ...(menuActions.length ? [overflowMenu(props, latest)] : []),
  ];
}

/** A single native-stack screen supplies the transparent bar and scroll edge. */
function ChatStack(props: DrawerProps): React.JSX.Element {
  const { theme } = useTheme();
  const { width } = useWindowDimensions();
  const latest = useLatest(props);
  const { detail } = props;
  return (
    <NavigationIndependentTree>
      <NavigationContainer theme={navigationTheme(theme)}>
        <Stack.Navigator
          screenOptions={{
            headerShadowVisible: false,
            headerTintColor: theme.text,
            contentStyle: { backgroundColor: theme.background },
          }}
        >
          <Stack.Screen
            name="chat"
            options={{
              title: "",
              headerBackVisible: false,
              headerTransparent: true,
              ...(LIQUID_GLASS
                ? {}
                : { headerBlurEffect: "systemChromeMaterial" as const }),
              scrollEdgeEffects: { top: "soft" },
              ...(detail
                ? {
                    headerTitle: () => (
                      <NavigationTitle
                        title={detail.title}
                        subtitle={detail.subtitle}
                        maxWidth={width - 2 * TITLE_SIDE_INSET}
                        testID="chat-detail-title"
                      />
                    ),
                  }
                : {}),
              unstable_headerLeftItems: () => leftItems(props, latest),
              unstable_headerRightItems: () => rightItems(props, latest),
            }}
          >
            {() => <HeaderChromeInset>{props.children}</HeaderChromeInset>}
          </Stack.Screen>
        </Stack.Navigator>
      </NavigationContainer>
    </NavigationIndependentTree>
  );
}

/** One icon-only bar button of the iPad detail column. */
function BarButton({
  label,
  symbol,
  onPress,
  testID,
  enabled,
}: {
  label: string;
  symbol: NativeSymbol;
  onPress: () => void;
  testID: string;
  enabled?: boolean;
}): React.JSX.Element {
  return (
    <SwiftButton
      label={label}
      systemImage={symbol}
      onPress={onPress}
      testID={testID}
      modifiers={[
        labelStyle("iconOnly"),
        ...(enabled === undefined ? [] : [disabled(!enabled)]),
      ]}
    />
  );
}

function DetailToolbarItems(props: DrawerProps): React.JSX.Element {
  const { detail } = props;
  return (
    <Toolbar.Content>
      <ToolbarItem placement="topBarLeading">
        <BarButton
          label="Open sidebar"
          symbol="sidebar.left"
          onPress={props.onOpen}
          testID="main-menu"
        />
      </ToolbarItem>
      {detail ? (
        <ToolbarItem placement="topBarLeading">
          <BarButton
            label={`Back to ${detail.backTitle}`}
            symbol="chevron.backward"
            onPress={detail.onBack}
            testID="chat-back"
          />
        </ToolbarItem>
      ) : null}
      {/* A subagent page keeps only its overflow menu. */}
      {detail ? null : (
        <ToolbarItem placement="topBarTrailing">
          <BarButton
            label="New chat"
            symbol="plus.bubble"
            onPress={props.onCreate}
            testID="new-chat"
            enabled={props.canCreate}
          />
        </ToolbarItem>
      )}
      {detail ? null : (
        <ToolbarItem placement="topBarTrailing">
          <BarButton
            label="Git, Desktop, Terminal & Files"
            symbol="arrow.triangle.branch"
            onPress={props.onTools}
            testID="workspace-tools"
            enabled={props.canOpenTools}
          />
        </ToolbarItem>
      )}
      {props.menuActions.length ? (
        <ToolbarItem placement="topBarTrailing">
          <Menu
            label="More"
            systemImage="ellipsis"
            modifiers={[labelStyle("iconOnly")]}
          >
            {props.menuActions.map((action) => (
              <MenuActionButton
                key={action.id}
                action={action}
                onSelect={props.onMenuAction}
              />
            ))}
          </Menu>
        </ToolbarItem>
      ) : null}
    </Toolbar.Content>
  );
}

/** UIKit manages adaptive sidebar columns and gestures on iPad. */
function SplitDrawer(props: DrawerProps): React.JSX.Element {
  const { theme } = useTheme();
  return (
    <Host
      style={{ flex: 1 }}
      colorScheme={theme.scheme}
      seedColor={theme.primary}
    >
      <NavigationSplitView
        columnVisibility={props.visible ? "all" : "detailOnly"}
        preferredCompactColumn={props.visible ? "sidebar" : "detail"}
        onColumnVisibilityChange={(visibility) => {
          if (visibility === "detailOnly") props.onClose();
          else props.onOpen();
        }}
        onPreferredCompactColumnChange={(column) => {
          if (column === "sidebar") props.onOpen();
          else props.onClose();
        }}
      >
        <NavigationSplitView.Sidebar>
          <Toolbar
            modifiers={[
              navigationTitle(""),
              navigationBarTitleDisplayMode("inline"),
            ]}
          >
            <RNHostView>
              <View testID="conversation-drawer" style={{ flex: 1 }}>
                {props.navigation}
              </View>
            </RNHostView>
          </Toolbar>
        </NavigationSplitView.Sidebar>
        <NavigationSplitView.Detail>
          <Toolbar
            modifiers={[
              navigationTitle(props.detail?.title ?? ""),
              navigationBarTitleDisplayMode("inline"),
            ]}
          >
            <RNHostView>
              <View style={{ flex: 1 }}>{props.children}</View>
            </RNHostView>
            <DetailToolbarItems {...props} />
          </Toolbar>
        </NavigationSplitView.Detail>
      </NavigationSplitView>
    </Host>
  );
}
