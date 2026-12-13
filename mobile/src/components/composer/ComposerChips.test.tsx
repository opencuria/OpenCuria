import { fireEvent, render, screen } from "@testing-library/react-native";
import type { ComposerAttachment } from "../../platform/pickers";
import { ThemeProvider } from "../../ui/theme";
import { AttachmentChips, SkillChips } from "./ComposerChips";

jest.mock("lucide-react-native", () => {
  const { Text } =
    jest.requireActual<typeof import("react-native")>("react-native");
  return new Proxy(
    {},
    { get: (_, name: string) => () => <Text>{`icon:${name}`}</Text> },
  );
});

const attachment = (
  id: string,
  overrides: Partial<ComposerAttachment> = {},
): ComposerAttachment => ({
  id,
  uri: `file:///tmp/${id}`,
  name: id,
  ...overrides,
});

describe("SkillChips", () => {
  it("lists the chosen skills and removes one by its id", () => {
    const onRemove = jest.fn();
    render(
      <ThemeProvider>
        <SkillChips
          skills={[
            { id: "s1", name: "Review" },
            { id: "s2", name: "Deploy" },
          ]}
          onRemove={onRemove}
        />
      </ThemeProvider>,
    );
    expect(screen.getByText("Review")).toBeTruthy();
    const remove = screen.getByRole("button", { name: "Remove Deploy skill" });
    expect(remove).toHaveProp("hitSlop", 6);
    fireEvent.press(remove);
    expect(onRemove).toHaveBeenCalledWith("s2");
  });
});

describe("AttachmentChips", () => {
  function renderChips(attachments: ComposerAttachment[]) {
    const onRemove = jest.fn();
    render(
      <ThemeProvider>
        <AttachmentChips attachments={attachments} onRemove={onRemove} />
      </ThemeProvider>,
    );
    return onRemove;
  }

  it("shows a thumbnail for pictures by kind or by MIME type", () => {
    renderChips([
      attachment("photo.heic", { kind: "image" }),
      attachment("scan.png", { mimeType: "IMAGE/PNG" }),
    ]);
    // expo-image hands its sources over as a list.
    expect(screen.getByLabelText("photo.heic preview")).toHaveProp("source", [
      { uri: "file:///tmp/photo.heic" },
    ]);
    expect(screen.getByLabelText("scan.png preview")).toBeTruthy();
    expect(screen.queryByText("icon:FileText")).toBeNull();
  });

  it("shows a file icon for anything else", () => {
    renderChips([
      attachment("notes.pdf", { mimeType: "application/pdf" }),
      attachment("clip.mov", { kind: "video" }),
      attachment("data.bin"),
    ]);
    expect(screen.queryByLabelText(/preview$/)).toBeNull();
    expect(screen.getAllByText("icon:FileText")).toHaveLength(3);
  });

  it("removes an attachment by its id without a widened hit area", () => {
    const onRemove = renderChips([
      attachment("a.txt", { name: "first.txt" }),
      attachment("b.txt", { name: "second.txt" }),
    ]);
    const remove = screen.getByRole("button", { name: "Remove second.txt" });
    expect(remove).not.toHaveProp("hitSlop");
    fireEvent.press(remove);
    expect(onRemove).toHaveBeenCalledWith("b.txt");
  });
});
