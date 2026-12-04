import React, { useCallback, useEffect, useMemo, useState } from "react";
import { Platform, View, useWindowDimensions } from "react-native";
import {
  HeaderShownContext,
  NavigationContainer,
  NavigationIndependentTree,
  createNavigationContainerRef,
  useHeaderHeight,
} from "expo-router/react-navigation";
import {
  createNativeStackNavigator,
  type NativeStackHeaderItem,
  type NativeStackHeaderItemMenuAction,
  type NativeStackNavigationOptions,
} from "expo-router/native-stack";
import { ChromeInsetContext } from "./chromeInset";
import type { NativeSymbol } from "./controls.types";
import type { NativeMenuAction } from "./NativeMenu";
import { navigationTheme } from "./NativeScreen";
import { NavigationTitle } from "./NavigationTitle";
import type {
  SheetPage,
  SheetPageAction,
  SheetPageMenu,
  SheetStackProps,
} from "./SheetStack.types";
import { useTheme } from "./theme";
import { definedProps } from "./definedProps";
import { useLatest } from "./useLatest";

type Routes = Record<"root" | "detail", undefined>;
type PageKey = keyof Routes;
const Stack = createNativeStackNavigator<Routes>();
/** iOS 26 bar items float as liquid glass above content; older systems blur the bar. */
const LIQUID_GLASS = Number.parseInt(String(Platform.Version), 10) >= 26;
/** UIKit's bar margin, one bar item, and the space between item groups. */
const BAR_MARGIN = 16;
const ITEM_WIDTH = 44;
const ITEM_GAP = 8;

/** Room the trailing items take: one capsule, plus one per standalone item. */
function trailingWidth(page: SheetPage): number {
  const actions = page.actions ?? [];
  const items = actions.length + (page.menu ? 1 : 0);
  if (!items) return 0;
  const standalone = actions.filter((action) => action.standalone).length;
  const groups = standalone + (items > standalone ? 1 : 0);
  return items * ITEM_WIDTH + (groups - 1) * ITEM_GAP;
}

/** Widest a centered title may be without reaching the bar items. */
function titleWidth(width: number, page: SheetPage, back: boolean): number {
  const side = Math.max(back ? ITEM_WIDTH : 0, trailingWidth(page));
  return Math.max(0, width - 2 * (BAR_MARGIN + side + ITEM_GAP));
}

function menuAction(
  action: NativeMenuAction,
  onSelect: (id: string) => void,
): NativeStackHeaderItemMenuAction {
  return {
    type: "action",
    label: action.title,
    ...definedProps({
      description: action.subtitle,
      icon: action.symbol
        ? { type: "sfSymbol" as const, name: action.symbol as NativeSymbol }
        : undefined,
      destructive: action.destructive,
      disabled: action.disabled,
    }),
    // Commands carry no state; toggles show UIKit's checkmark.
    ...(action.selected === undefined
      ? {}
      : { state: action.selected ? ("on" as const) : ("off" as const) }),
    onPress: () => {
      onSelect(action.id);
    },
  };
}

type LatestSheetProps = () => SheetStackProps;

/** Reads the page's latest props, so items never call a stale handler. */
function pageOf(latest: LatestSheetProps, key: PageKey): SheetPage | undefined {
  return key === "root" ? latest().root : latest().detail;
}

function actionItem(
  latest: LatestSheetProps,
  key: PageKey,
  action: SheetPageAction,
): NativeStackHeaderItem {
  return {
    type: "button",
    label: action.label,
    icon: { type: "sfSymbol", name: action.symbol },
    ...definedProps({
      tintColor: action.tint,
      disabled: action.disabled,
      accessibilityHint: action.accessibilityHint,
    }),
    accessibilityLabel: action.label,
    ...(action.standalone ? { sharesBackground: false } : {}),
    onPress: () =>
      pageOf(latest, key)
        ?.actions?.find((item) => item.id === action.id)
        ?.onPress(),
  };
}

function menuItem(
  latest: LatestSheetProps,
  key: PageKey,
  menu: SheetPageMenu,
): NativeStackHeaderItem {
  const select = (id: string) => pageOf(latest, key)?.menu?.onSelect(id);
  return {
    type: "menu",
    label: menu.label,
    icon: { type: "sfSymbol", name: "ellipsis" },
    changesSelectionAsPrimaryAction: false,
    menu: {
      // Native-stack otherwise makes these single-selection menus, so
      // UIKit checks the last command the user ran.
      multiselectable: true,
      items: menu.sections
        .filter((section) => section.actions.length)
        .map((section) => ({
          type: "submenu" as const,
          label: section.title ?? "",
          inline: true,
          multiselectable: true,
          items: section.actions.map((action) => menuAction(action, select)),
        })),
    },
  };
}

function rightItems(
  latest: LatestSheetProps,
  key: PageKey,
  page: SheetPage,
): NativeStackHeaderItem[] {
  const menu = page.menu;
  return [
    ...(page.actions ?? []).map((action) => actionItem(latest, key, action)),
    ...(menu?.sections.some((section) => section.actions.length)
      ? [menuItem(latest, key, menu)]
      : []),
  ];
}

function pageOptions({
  latest,
  key,
  page,
  width,
}: {
  latest: LatestSheetProps;
  key: PageKey;
  page: SheetPage;
  width: number;
}): NativeStackNavigationOptions {
  const back = key === "detail";
  return {
    title: page.title,
    ...(page.subtitle
      ? {
          headerTitle: () => (
            <NavigationTitle
              title={page.title}
              subtitle={page.subtitle}
              maxWidth={titleWidth(width, page, back)}
              testID={page.testID ? `${page.testID}-title` : undefined}
            />
          ),
        }
      : {}),
    headerBackVisible: back,
    headerBackButtonDisplayMode: "minimal",
    headerTransparent: true,
    headerBlurEffect: LIQUID_GLASS ? undefined : "systemChromeMaterial",
    scrollEdgeEffects: { top: "soft" },
    unstable_headerRightItems: () => rightItems(latest, key, page),
  };
}

/**
 * The pages of a sheet in a UIKit navigation controller: a transparent bar
 * with the chat's scroll edge, glass bar items and the system's push, back
 * button and edge swipe. The bar sits below the sheet's grabber, never
 * beneath the status bar.
 */
export function SheetStack(props: SheetStackProps): React.JSX.Element {
  const { theme } = useTheme();
  const { width } = useWindowDimensions();
  const latest = useLatest(props);
  const navigation = useMemo(() => createNavigationContainerRef<Routes>(), []);
  const hasDetail = Boolean(props.detail);
  const showDetail = props.detailShown && hasDetail;

  // The stack follows `detailShown`; going back natively reports through
  // `onStateChange`, so both directions meet in the same state.
  const sync = useCallback(() => {
    if (!navigation.isReady()) return;
    const top = navigation.getCurrentRoute()?.name;
    if (showDetail && top !== "detail") navigation.navigate("detail");
    else if (!showDetail && top === "detail") navigation.goBack();
  }, [navigation, showDetail]);
  useEffect(sync, [sync]);
  const [initialState] = useState(() => ({
    index: showDetail ? 1 : 0,
    routes: showDetail
      ? [{ name: "root" as const }, { name: "detail" as const }]
      : [{ name: "root" as const }],
  }));
  const options = (key: PageKey, page: SheetPage) =>
    pageOptions({ latest, key, page, width });

  const reportBarHeight = useCallback(
    (height: number) => latest().onBarHeight?.(height),
    [latest],
  );
  const scene = (page: SheetPage) => (
    <SheetScene testID={page.testID} onBarHeight={reportBarHeight}>
      {page.children}
    </SheetScene>
  );

  return (
    <NavigationIndependentTree>
      <NavigationContainer
        ref={navigation}
        theme={navigationTheme(theme)}
        initialState={initialState}
        onReady={sync}
        onStateChange={(state) => {
          const shown = state?.routes[state.index]?.name === "detail";
          if (shown !== latest().detailShown)
            latest().onDetailShownChange(shown);
        }}
      >
        {/* The sheet's grabber strip, not the status bar, lies above the bar. */}
        <HeaderShownContext.Provider value>
          <Stack.Navigator
            screenOptions={{
              headerShadowVisible: false,
              headerTintColor: theme.text,
              contentStyle: { backgroundColor: theme.background },
            }}
          >
            <Stack.Screen name="root" options={options("root", props.root)}>
              {() => scene(props.root)}
            </Stack.Screen>
            {props.detail ? (
              <Stack.Screen
                name="detail"
                options={options("detail", props.detail)}
              >
                {() => (props.detail ? scene(props.detail) : null)}
              </Stack.Screen>
            ) : null}
          </Stack.Navigator>
        </HeaderShownContext.Provider>
      </NavigationContainer>
    </NavigationIndependentTree>
  );
}

/** Publishes the measured bar to content scrolling beneath it. */
function SheetScene({
  children,
  onBarHeight,
  testID,
}: React.PropsWithChildren<{
  onBarHeight: (height: number) => void;
  testID?: string | undefined;
}>): React.JSX.Element {
  const height = useHeaderHeight();
  useEffect(() => {
    onBarHeight(height);
  }, [height, onBarHeight]);
  return (
    <ChromeInsetContext.Provider value={height}>
      <View style={{ flex: 1 }} testID={testID}>
        {children}
      </View>
    </ChromeInsetContext.Provider>
  );
}
