import { act, fireEvent, render, screen } from "@testing-library/react-native";
import { field, first, nativeViews, prop } from "../ui/testing.fixtures";
import { FACETS, LATTICE_RINGS, stagePaths } from "./loginLattice";
import { LoginStage, STAGE_GROUND, type LoginStageProps } from "./LoginStage";

const mockMotion = { reduced: true };
jest.mock("react-native-reanimated", () => {
  const actual = jest.requireActual<typeof import("react-native-reanimated")>(
    "react-native-reanimated",
  );
  return {
    __esModule: true,
    ...actual,
    default: actual.default,
    useReducedMotion: () => mockMotion.reduced,
  };
});

// The test window is 750 × 1334 points: the stage is 750 × 1067, drawn
// 4.6 points per mark unit (the unit's cap).
const PATHS = stagePaths(750, 1067, 4.6);

function stage(props: Partial<LoginStageProps> = {}) {
  const element = (extra: Partial<LoginStageProps>) => (
    <LoginStage
      server={false}
      email={false}
      password={false}
      working={false}
      {...props}
      {...extra}
    />
  );
  const view = render(element({}));
  return {
    rerender: (extra: Partial<LoginStageProps>) => {
      view.rerender(element(extra));
    },
  };
}

/** The mark's facet paths, in FACETS order. */
function facets() {
  return PATHS.facets.map((facet) =>
    first(
      screen.UNSAFE_root.findAll(
        (node) =>
          prop(node, "d") === facet.d &&
          prop(node, "jestAnimatedProps") !== undefined,
      ),
    ),
  );
}

/** The current animated opacity of a path. */
function opacity(path: ReturnType<typeof facets>[number]): number {
  return Number(
    field(field(prop(path, "jestAnimatedProps"), "value"), "opacity"),
  );
}

/** The facets' opacities by side. */
function lit(side: (typeof FACETS)[number]["side"]) {
  return facets().filter((_, index) => FACETS[index]?.side === side);
}

beforeEach(() => {
  mockMotion.reduced = true;
  jest.useFakeTimers();
});
afterEach(() => jest.useRealTimers());

/** Lets Reanimated run its next frames (setTimeout under fake timers). */
function frame() {
  act(() => {
    jest.advanceTimersByTime(50);
  });
}

describe("LoginStage", () => {
  it("is decoration on the icon's ground, hidden from touches and assistive technology", () => {
    stage({ insetTop: 40, insetBottom: 300 });
    const root = first(
      nativeViews({ importantForAccessibility: "no-hide-descendants" }),
    );
    expect(root.props).toMatchObject({
      accessible: false,
      accessibilityElementsHidden: true,
      pointerEvents: "none",
    });
    expect(root).toHaveStyle({ backgroundColor: STAGE_GROUND });
    expect(first(nativeViews({ onLayout: expect.any(Function) }))).toHaveStyle({
      top: 40,
      bottom: 300,
    });
    expect(
      screen.UNSAFE_root.findAll(
        (node) => prop(node, "width") === 750 && prop(node, "height") === 1067,
      ),
    ).not.toHaveLength(0);
  });

  it("draws the lattice in rings around the mark's six facets", () => {
    stage();
    expect(PATHS.rings).toHaveLength(LATTICE_RINGS);
    for (const ring of PATHS.rings)
      expect(nativeViews({ d: ring.edges })).toHaveLength(1);
    expect(facets()).toHaveLength(6);
  });

  it("lights the top for the server, the left for the email and the right for the password", () => {
    const { rerender } = stage({ server: true });
    for (const facet of lit("top"))
      expect(facet).toHaveAnimatedProps({ opacity: 1 });
    for (const facet of [...lit("left"), ...lit("right")])
      expect(facet).toHaveAnimatedProps({ opacity: 0 });
    rerender({ server: false, email: true });
    frame();
    for (const facet of lit("left"))
      expect(facet).toHaveAnimatedProps({ opacity: 1 });
    for (const facet of [...lit("top"), ...lit("right")])
      expect(facet).toHaveAnimatedProps({ opacity: 0 });
    rerender({ server: true, email: true, password: true });
    frame();
    for (const facet of facets())
      expect(facet).toHaveAnimatedProps({ opacity: 1 });
    rerender({ server: false, email: true, password: true });
    frame();
    for (const facet of lit("top"))
      expect(facet).toHaveAnimatedProps({ opacity: 0 });
  });

  it("keeps the whole mark steady while working when motion is reduced", () => {
    stage({ server: true, email: true, password: true, working: true });
    act(() => {
      jest.advanceTimersByTime(700);
    });
    for (const facet of facets())
      expect(facet).toHaveAnimatedProps({ opacity: 1 });
  });

  it("waits for the entrance before lighting a prefilled field, then eases in", () => {
    mockMotion.reduced = false;
    stage({ server: true });
    const [top] = lit("top");
    expect(top).toHaveAnimatedProps({ opacity: 0 });
    act(() => {
      jest.advanceTimersByTime(500);
    });
    expect(top).toHaveAnimatedProps({ opacity: 0 });
    act(() => {
      jest.advanceTimersByTime(1000);
    });
    expect(top).toHaveAnimatedProps({ opacity: 1 });
  });

  it("chases light around the facets while signing in, and settles after", () => {
    mockMotion.reduced = false;
    const { rerender } = stage({
      server: true,
      email: true,
      password: true,
      working: true,
    });
    act(() => {
      jest.advanceTimersByTime(2000);
    });
    const chasing = facets().map(opacity);
    // Each facet dims to between 28 % and full in turn.
    for (const value of chasing) {
      expect(value).toBeGreaterThanOrEqual(0.28);
      expect(value).toBeLessThanOrEqual(1);
    }
    expect(Math.min(...chasing)).toBeLessThan(0.9);
    expect(
      new Set(chasing.map((value) => value.toFixed(3))).size,
    ).toBeGreaterThan(1);
    rerender({ server: true, email: true, password: true, working: false });
    act(() => {
      jest.advanceTimersByTime(1000);
    });
    expect(facets().map(opacity)).toEqual([1, 1, 1, 1, 1, 1]);
  });

  it("shrinks the mark into the room the form leaves, never below 30 %", () => {
    stage();
    const room = first(nativeViews({ onLayout: expect.any(Function) }));
    const art = first(
      nativeViews({
        style: expect.arrayContaining([{ width: 750, height: 1067 }]),
      }),
    );
    expect(art).toHaveAnimatedStyle({ transform: [{ scale: 1 }] });
    // The mark is 34 units of 4.6 points; it wants 1.7 times that.
    fireEvent(room, "layout", {
      nativeEvent: { layout: { height: 34 * 4.6 * 1.7 * 0.5 } },
    });
    frame();
    expect(art).toHaveAnimatedStyle({ transform: [{ scale: 0.5 }] });
    fireEvent(room, "layout", { nativeEvent: { layout: { height: 10 } } });
    frame();
    expect(art).toHaveAnimatedStyle({ transform: [{ scale: 0.3 }] });
    fireEvent(room, "layout", { nativeEvent: { layout: { height: 2000 } } });
    frame();
    expect(art).toHaveAnimatedStyle({ transform: [{ scale: 1 }] });
  });
});
