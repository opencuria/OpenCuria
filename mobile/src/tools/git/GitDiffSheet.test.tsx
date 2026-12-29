import { fireEvent, render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../../ui/theme";
import type { ToolDetailSheetProps } from "../ToolDetailSheet";
import { GitDiffSheet, type GitDiffTarget } from "./GitDiffSheet";
import { actAsync } from "../../ui/testing.fixtures";

jest.mock("react-native-svg", () => {
  const { View } = require("react-native") as typeof import("react-native");
  return {
    SvgXml: ({ xml }: { xml: string }) => (
      <View testID="svg-preview" accessibilityLabel={xml} />
    ),
  };
});
jest.mock("../ToolDetailSheet", () => {
  const { View, Pressable } =
    require("react-native") as typeof import("react-native");
  return {
    ToolDetailSheet: ({
      children,
      actions,
      onAction,
      testID,
    }: ToolDetailSheetProps) => (
      <View testID={testID}>
        {actions?.map((action) => (
          <Pressable
            key={action.id}
            accessibilityRole="button"
            accessibilityLabel={action.title}
            accessibilityState={{ selected: Boolean(action.selected) }}
            onPress={() => onAction?.(action.id)}
          />
        ))}
        {children}
      </View>
    ),
  };
});

const release = jest.fn();
const cached = { uri: "file:///cache/logo.png", release };

beforeEach(() => release.mockClear());

function open(patch: Partial<GitDiffTarget>) {
  const target: GitDiffTarget = {
    path: "src/a.ts",
    label: "Working tree",
    load: jest.fn(() => Promise.resolve({ original: "a\n", modified: "b\n" })),
    loadImage: jest.fn(() => Promise.resolve(cached)),
    ...patch,
  };
  const view = render(
    <ThemeProvider>
      <GitDiffSheet target={target} onClose={() => undefined} />
    </ThemeProvider>,
  );
  return { target, ...view };
}

it("shows the cached new version of an image until the sheet closes", async () => {
  const { target, unmount } = open({ path: "assets/logo.png" });
  const image = await screen.findByLabelText("logo.png");
  expect(image).toHaveProp("source", [
    expect.objectContaining({ uri: "file:///cache/logo.png" }),
  ]);
  expect(target.load).not.toHaveBeenCalled();
  expect(screen.queryByText(/UTF-8/)).toBeNull();
  expect(screen.queryByRole("button", { name: "Word wrap" })).toBeNull();
  expect(screen.queryByRole("button", { name: "Source" })).toBeNull();
  expect(release).not.toHaveBeenCalled();
  unmount();
  expect(release).toHaveBeenCalledTimes(1);
});

it("releases an image that arrives after the sheet closed", async () => {
  let resolve!: (value: typeof cached) => void;
  const { unmount } = open({
    path: "late.webp",
    loadImage: () => new Promise((done) => (resolve = done)),
  });
  unmount();
  await actAsync(() => {
    resolve(cached);
  });
  expect(release).toHaveBeenCalledTimes(1);
});

it("reports image load failures with a retry", async () => {
  const loadImage = jest
    .fn()
    .mockRejectedValueOnce(new Error("Files up to 500 MB can be transferred."))
    .mockResolvedValueOnce(cached);
  open({ path: "big.gif", loadImage });
  expect(
    await screen.findByText("Files up to 500 MB can be transferred."),
  ).toBeTruthy();
  fireEvent.press(screen.getByText("Try again"));
  expect(await screen.findByLabelText("big.gif")).toBeTruthy();
  expect(loadImage).toHaveBeenCalledTimes(2);
});

it("shows the fallback for a diff that fails without a message", async () => {
  open({ load: jest.fn(() => Promise.reject(new Error(""))) });
  expect(await screen.findByText("Failed to load diff")).toBeTruthy();
});

it.each([
  ["an empty file", { original: "", modified: "" }, "Empty file"],
  ["the same text", { original: "a", modified: "a" }, "No textual changes"],
  [
    "too many lines",
    { original: "", modified: "x\n".repeat(200_000) },
    "This file is too large to compare on a phone.",
  ],
])("says why there is no diff of %s", async (_case, texts, shown) => {
  open({ load: jest.fn(() => Promise.resolve(texts)) });
  expect(await screen.findByText(shown)).toBeTruthy();
  expect(screen.queryByTestId("git-diff-rows")).toBeNull();
});

it.each([
  ["logo.png", { loadImage: () => Promise.resolve(null) }],
  [
    "icon.svg",
    { load: () => Promise.resolve({ original: "<svg/>", modified: "" }) },
  ],
])("says that %s was deleted", async (path, target) => {
  open({ path, ...target });
  expect(await screen.findByText("This image was deleted.")).toBeTruthy();
});

it("previews an SVG and switches to the textual diff as Source", async () => {
  open({
    path: "icon.svg",
    load: jest.fn(() =>
      Promise.resolve({
        original: '<svg><circle r="1"/></svg>\n',
        modified: '<svg><circle r="2"/></svg>\n',
      }),
    ),
  });
  expect(await screen.findByTestId("svg-preview")).toHaveProp(
    "accessibilityLabel",
    '<svg><circle r="2"/></svg>\n',
  );
  expect(screen.queryByTestId("git-diff-rows")).toBeNull();
  expect(screen.queryByRole("button", { name: "Word wrap" })).toBeNull();

  fireEvent.press(screen.getByRole("button", { name: "Source" }));
  expect(screen.getByTestId("git-diff-rows")).toBeTruthy();
  expect(screen.queryByTestId("svg-preview")).toBeNull();
  expect(screen.getByRole("button", { name: "Word wrap" })).toBeTruthy();

  fireEvent.press(screen.getByRole("button", { name: "Preview" }));
  expect(screen.getByTestId("svg-preview")).toBeTruthy();
});
