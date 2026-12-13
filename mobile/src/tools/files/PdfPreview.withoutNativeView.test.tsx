import { render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../../ui/theme";
import { hasNativePdfView, PdfPreview } from "./PdfPreview";

// A module instance of its own: PdfPreview caches the native view once it
// resolved it (PdfPreview.test.tsx), and these builds never may.
const originalExpo: unknown = Reflect.get(globalThis, "expo");

afterEach(() => {
  Object.assign(globalThis, { expo: originalExpo });
});

it.each([
  ["without Expo's view registry", undefined],
  ["whose registry lacks the view", { getViewConfig: () => null }],
])("renders nothing in app builds %s", (_build, expo) => {
  Object.assign(globalThis, { expo });
  expect(hasNativePdfView()).toBe(false);
  render(
    <ThemeProvider>
      <PdfPreview
        uri="file:///report.pdf"
        name="report.pdf"
        bottomInset={0}
        onError={jest.fn()}
      />
    </ThemeProvider>,
  );
  expect(screen.queryByTestId("file-pdf")).toBeNull();
});
