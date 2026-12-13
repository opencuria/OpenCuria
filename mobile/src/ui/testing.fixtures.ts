/**
 * Test support for React Native views under Jest: an async act helper, a
 * typed prop reader and module mock factories, used as
 * `jest.mock(name, () => jest.requireActual<Fixtures>(path).factory())`.
 */
import React from "react";
import {
  Animated,
  Image,
  ScrollView,
  Text,
  View,
  type ImageProps,
  type ScrollViewProps,
  type ViewProps,
} from "react-native";
import { requireNativeModule } from "expo";
import { act, fireEvent, screen } from "@testing-library/react-native";

/** An element the queries return. */
type HostElement = ReturnType<typeof screen.getByText>;

/**
 * Runs `work` in an async act scope, so the updates of the promises it
 * settles apply before the test goes on.
 */
export async function actAsync(work: () => void): Promise<void> {
  await act(() => {
    work();
    return Promise.resolve();
  });
}

/**
 * Lets `Animated.timing` animations finish at once (call it in `beforeEach`;
 * `jest.restoreAllMocks()` undoes it), so what runs at their end happens in
 * the act() of the update that started them, not later on a real timer.
 */
export function finishTimingAnimationsAtOnce(): void {
  jest.spyOn(Animated, "timing").mockImplementation(() => ({
    start: (done?: (result: { finished: boolean }) => void) => {
      done?.({ finished: true });
    },
    stop: () => undefined,
    reset: () => undefined,
  }));
}

/** `value[key]` when `value` is an object, to narrow or compare in a test. */
export function field(value: unknown, key: string): unknown {
  return typeof value === "object" && value !== null
    ? Reflect.get(value, key)
    : undefined;
}

/** The first item; the test fails when there is none. */
export function first<T>(items: readonly T[]): T {
  const [item] = items;
  if (item === undefined) throw new Error("Expected at least one item.");
  return item;
}

/** An element's prop, to narrow or compare in a test. */
export function prop(element: HostElement, name: string): unknown {
  return field(element.props, name);
}

/** An asymmetric matcher such as `expect.any(Function)`. */
function isMatcher(
  value: unknown,
): value is { asymmetricMatch: (actual: unknown) => boolean } {
  return (
    typeof value === "object" &&
    value !== null &&
    typeof field(value, "asymmetricMatch") === "function"
  );
}

/** The keys of an object's own properties that hold a value. */
function definedKeys(value: object): string[] {
  return Object.keys(value).filter(
    (key) => Reflect.get(value, key) !== undefined,
  );
}

/**
 * Deep equality like Jest's `toEqual`: exact for primitives (`true` is not
 * `1`), properties without a value ignored, object classes not compared
 * (Expo UI's modifiers are class instances), asymmetric matchers anywhere.
 */
function sameValue(actual: unknown, expected: unknown): boolean {
  if (isMatcher(expected)) return expected.asymmetricMatch(actual);
  if (Object.is(actual, expected)) return true;
  if (Array.isArray(expected))
    return (
      Array.isArray(actual) &&
      actual.length === expected.length &&
      expected.every((item, index) => sameValue(actual[index], item))
    );
  if (!isPlainValue(expected) || !isPlainValue(actual)) return false;
  const keys = new Set([...definedKeys(actual), ...definedKeys(expected)]);
  return [...keys].every((key) =>
    sameValue(Reflect.get(actual, key), Reflect.get(expected, key)),
  );
}

/** An object that is not an array, compared by its properties. */
function isPlainValue(value: unknown): value is object {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/**
 * The native views (host elements) of `@expo/ui` and React Native whose
 * props include `match`, compared deeply (or by an asymmetric matcher such
 * as `expect.any(Function)`), in render order. Expo UI renders
 * its SwiftUI views as host elements with their props and modifiers, so a
 * test can read them and fire their events (`onButtonPress`, ...).
 */
export function nativeViews(match: Record<string, unknown>): HostElement[] {
  return screen.UNSAFE_root.findAll(
    (node) =>
      typeof node.type === "string" &&
      Object.entries(match).every(([key, value]) =>
        sameValue(field(node.props, key), value),
      ),
  );
}

/** Whether a component of the given type renders the native view. */
export function renderedBy(view: HostElement, component: unknown): boolean {
  for (let node = view.parent; node; node = node.parent)
    if (node.type === component) return true;
  return false;
}

/** The native views a component (e.g. Expo UI's `ProgressView`) renders. */
export function viewsRenderedBy(component: unknown): HostElement[] {
  return screen.UNSAFE_root.findAll(
    (node) => typeof node.type === "string" && renderedBy(node, component),
  );
}

/** The object entries of a list (e.g. a prop of unknown shape) as records. */
export function records(value: unknown): Record<string, unknown>[] {
  return Array.isArray(value)
    ? value.filter(
        (entry): entry is Record<string, unknown> =>
          typeof entry === "object" && entry !== null,
      )
    : [];
}

/** The modifiers (`{ $type, ... }` records) of an Expo UI view. */
export function modifiersOf(element: HostElement): Record<string, unknown>[] {
  return records(prop(element, "modifiers"));
}

/** The modifier of a type on an Expo UI view, if it has one. */
export function modifierOf(
  element: HostElement,
  type: string,
): Record<string, unknown> | undefined {
  return modifiersOf(element).find((entry) => entry["$type"] === type);
}

/** The Expo UI views that carry a modifier of a type, in render order. */
export function viewsWithModifier(type: string): HostElement[] {
  return screen.UNSAFE_root.findAll(
    (node) =>
      typeof node.type === "string" && modifierOf(node, type) !== undefined,
  );
}

/** The SwiftUI views spoken as `label` (an accessibilityLabel modifier). */
export function spokenAs(label: string): HostElement[] {
  return viewsWithModifier("accessibilityLabel").filter(
    (view) => modifierOf(view, "accessibilityLabel")?.["label"] === label,
  );
}

/** The Compose views described as `description` (a semantics modifier). */
export function describedAs(description: string): HostElement[] {
  return viewsWithModifier("semantics").filter(
    (view) =>
      modifierOf(view, "semantics")?.["contentDescription"] === description,
  );
}

/** Reports an Expo UI modifier's event (e.g. `searchable`) as SwiftUI does. */
export function fireModifierEvent(
  element: HostElement,
  type: string,
  params: unknown,
): void {
  fireEvent(element, "globalEvent", { nativeEvent: { [type]: params } });
}

/** Reports a Compose modifier's event (e.g. `selectable`) as Android does. */
export function fireComposeModifierEvent(
  element: HostElement,
  type: string,
  params: unknown = {},
): void {
  fireEvent(element, "globalEvent", {
    nativeEvent: { payload: [type, params] },
  });
}

/** Expo UI's native state class as test/setup.cjs stands it in. */
interface ObservableStates {
  ObservableState: {
    prototype: { setValue: (update: { value: unknown }) => void };
  };
}

/**
 * Records what the app writes into Expo UI's native states (`useNativeState`
 * `set`, e.g. a field's text replaced from outside); the returned reader
 * lists the written values in order, from this call on.
 */
export function recordNativeStateWrites(): () => unknown[] {
  const { prototype } =
    requireNativeModule<ObservableStates>("ExpoUI").ObservableState;
  const setValue = jest.spyOn(prototype, "setValue");
  setValue.mockClear();
  return () => setValue.mock.calls.map(([update]) => update.value);
}

/** The SwiftUI toolbar slots (ToolbarItem placements) rendered, in order. */
export function toolbarPlacements(): unknown[] {
  return nativeViews({ name: "item" }).map((item) =>
    field(prop(item, "extraProps"), "placement"),
  );
}

/**
 * Calls a callback of a built gesture (`Gesture.Pan()...`) as the native
 * handler does; worklets run as JavaScript in Jest.
 */
export function callGesture(
  gesture: unknown,
  callback: string,
  ...args: unknown[]
): void {
  const handler = field(field(gesture, "handlers"), callback);
  if (typeof handler !== "function") throw new Error(`No ${callback}.`);
  Reflect.apply(handler, undefined, args);
}

/**
 * ./androidIcons with every icon named by its symbol (`{ uri: "icon:<symbol>"
 * }`): Jest loads every vector drawable as the same stub, so a test could not
 * tell which icon a view draws. Which symbols have an icon stays the app's.
 */
export function namedAndroidIcons() {
  const actual =
    jest.requireActual<typeof import("./androidIcons")>("./androidIcons");
  const named = (symbol: string) => ({ uri: `icon:${symbol}` });
  return {
    ...actual,
    androidIcon: (symbol: string | undefined) =>
      symbol && actual.androidIcon(symbol) ? named(symbol) : null,
    bundledIcon: named,
    WORKSPACE_ICON: named("server.rack"),
  };
}

/** lucide-react-native: every icon is a View with the icon's props. */
export function lucideIconViews(): object {
  const icon = (props: ViewProps) => React.createElement(View, props);
  return new Proxy({}, { get: () => icon });
}

/** react-native-svg: the drawing and its circles and paths as Views. */
export function svgShapes() {
  const shape = (props: ViewProps) => React.createElement(View, props);
  return {
    __esModule: true,
    default: shape,
    Circle: shape,
    Path: shape,
    Polygon: shape,
  };
}

/** lucide-react-native: every icon renders nothing. */
export function lucideIconsHidden(): object {
  return new Proxy({}, { get: () => () => null });
}

/** remend: the markdown as it is. */
export function remendUnchanged() {
  return { __esModule: true, default: (markdown: string) => markdown };
}

/** react-native-enriched-markdown: the markdown as plain text. */
export function enrichedMarkdownText() {
  return {
    EnrichedMarkdownText: ({ markdown }: { markdown: string }) =>
      React.createElement(Text, null, markdown),
  };
}

/**
 * components/ChatMarkdown: the markdown as text; each render's props go to
 * the list `records` returns (a getter: the factory runs before the test
 * module's own constants exist).
 */
export function chatMarkdownRecorder(records: () => { markdown: string }[]) {
  return {
    ChatMarkdown: (props: { markdown: string }) => {
      records().push(props);
      return React.createElement(Text, { testID: "markdown" }, props.markdown);
    },
  };
}

/** expo-image: React Native's Image. */
export function expoImage() {
  return {
    Image: (props: ImageProps) => React.createElement(Image, props),
  };
}

/** expo-video: the player holds its source, the view is a View. */
export function expoVideoViews() {
  return {
    useVideoPlayer: (source: string) => ({ source }),
    VideoView: (props: ViewProps) => React.createElement(View, props),
  };
}

/** expo-clipboard: copying always succeeds. */
export function expoClipboard() {
  return { setStringAsync: jest.fn(() => Promise.resolve(true)) };
}

/** react-native-safe-area-context without insets. */
export function noSafeAreaInsets() {
  return {
    useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
  };
}

/** What a test controls of the mocked `KeyboardAwareLegendList`. */
export interface LegendListControl {
  scrollToEnd: () => Promise<void>;
  nearEnd: { current: boolean };
  nearEndListeners: Set<(nearEnd: boolean) => void>;
  /** The exact end: at it, or how far away (unknown when absent). */
  atEnd?: {
    current: boolean;
    distance: number;
    listeners: Set<(atEnd: boolean) => void>;
  };
}

interface ListRow {
  id: string;
}

type RenderRow = (info: { item: ListRow; index: number }) => React.ReactNode;

interface RowProps {
  item: ListRow;
  index: number;
  extraData: unknown;
  renderItem: RenderRow;
}

interface MockListProps extends ScrollViewProps {
  data: ListRow[];
  renderItem: RenderRow;
  extraData?: unknown;
  ListHeaderComponent?: React.ReactNode;
  onViewableItemsChanged?: (info: {
    viewableItems: { item: ListRow; isViewable: boolean }[];
  }) => void;
  ref?: React.Ref<unknown>;
}

function ListRowView({ item, index, renderItem }: RowProps): React.ReactNode {
  return renderItem({ item, index });
}

/**
 * Like LegendList, a rendered row updates only for new item data or
 * extraData; a new renderItem alone does not re-render it.
 */
const Row = React.memo(
  ListRowView,
  (previous, next) =>
    previous.item === next.item && previous.extraData === next.extraData,
);

/**
 * @legendapp/list/keyboard: the rows in a ScrollView, updating like
 * LegendList's. `control` is read on render.
 */
export function keyboardLegendList(control: () => LegendListControl) {
  function KeyboardAwareLegendList({
    data,
    renderItem,
    extraData,
    ListHeaderComponent,
    onViewableItemsChanged,
    ref,
    ...props
  }: MockListProps): React.JSX.Element {
    React.useEffect(() => {
      onViewableItemsChanged?.({
        viewableItems: data.map((item) => ({ item, isViewable: true })),
      });
    }, [data, onViewableItemsChanged]);
    React.useImperativeHandle(ref, () => {
      const { scrollToEnd, nearEnd, nearEndListeners, atEnd } = control();
      const listeners = {
        isNearEnd: nearEndListeners,
        isAtEnd: atEnd?.listeners,
      };
      return {
        scrollToEnd,
        getState: () => ({
          isNearEnd: nearEnd.current,
          isAtEnd: atEnd?.current,
          distanceFromEnd: atEnd?.distance,
          listen: (type: string, callback: (value: boolean) => void) => {
            const set =
              type === "isNearEnd" || type === "isAtEnd"
                ? listeners[type]
                : undefined;
            if (!set) return () => undefined;
            set.add(callback);
            return () => set.delete(callback);
          },
        }),
      };
    });
    return React.createElement(
      ScrollView,
      props,
      ListHeaderComponent,
      ...data.map((item, index) =>
        React.createElement(Row, {
          key: item.id,
          item,
          index,
          extraData,
          renderItem,
        }),
      ),
    );
  }
  return { KeyboardAwareLegendList };
}
