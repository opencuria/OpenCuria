import { act, render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../../ui/theme";
import { hasNativePdfView, PdfPreview } from "./PdfPreview";

interface NativeProps {
  testID?: string;
  source?: string;
  onLoad?: (event: { nativeEvent: { pageCount: number } }) => void;
  onError?: (event: { nativeEvent: { message: string } }) => void;
  onPageChange?: (event: {
    nativeEvent: { page: number; pageCount: number };
  }) => void;
}

let nativeProps: NativeProps = {};

jest.mock("expo", () => ({
  requireNativeView: () =>
    function MockPdfView(props: NativeProps) {
      const { View } =
        jest.requireActual<typeof import("react-native")>("react-native");
      nativeProps = props;
      return <View testID={props.testID} />;
    },
}));

const originalExpo: unknown = Reflect.get(globalThis, "expo");

/** Expo's runtime global, which the native view lookup reads. */
function setExpoGlobal(expo: unknown): void {
  Object.assign(globalThis, { expo });
}

function preview(name = "report.pdf", onError = jest.fn()) {
  render(
    <ThemeProvider>
      <PdfPreview
        uri={`file:///${name}`}
        name={name}
        bottomInset={0}
        onError={onError}
      />
    </ThemeProvider>,
  );
}

afterAll(() => {
  setExpoGlobal(originalExpo);
});

// PdfPreview caches the native view once resolved, so the builds without it
// have their own module instance: PdfPreview.withoutNativeView.test.tsx.
describe("with the native view", () => {
  beforeAll(() => {
    setExpoGlobal({ getViewConfig: () => ({}) });
  });

  it("shows the document, counts pages and reports errors", () => {
    const onError = jest.fn();
    expect(hasNativePdfView()).toBe(true);
    preview("report.pdf", onError);
    expect(screen.getByTestId("file-pdf")).toBeTruthy();
    expect(nativeProps.source).toBe("file:///report.pdf");
    act(() => nativeProps.onLoad?.({ nativeEvent: { pageCount: 3 } }));
    act(() =>
      nativeProps.onPageChange?.({ nativeEvent: { page: 2, pageCount: 3 } }),
    );
    expect(screen.getByText("2 of 3")).toBeTruthy();
    act(() =>
      nativeProps.onError?.({ nativeEvent: { message: "Can't open" } }),
    );
    expect(onError).toHaveBeenCalledWith("Can't open");
  });
});
