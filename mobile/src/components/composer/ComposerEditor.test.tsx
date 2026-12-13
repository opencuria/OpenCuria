import { createRef } from "react";
import { TextInput } from "react-native";
import { render, screen } from "@testing-library/react-native";
import { ComposerEditor } from "./ComposerEditor";

describe("ComposerEditor", () => {
  it("is a multiline native editor where Return adds a line", () => {
    render(<ComposerEditor testID="editor" value="Hi" />);
    const editor = screen.getByTestId("editor");
    expect(editor).toHaveProp("multiline", true);
    expect(editor).toHaveProp("submitBehavior", "newline");
    expect(editor).toHaveProp("autoCorrect", true);
    expect(editor).toHaveProp("spellCheck", true);
    expect(editor).toHaveProp("textAlignVertical", "top");
  });

  it("lets the composer override its defaults and reach the native view", () => {
    const ref = createRef<TextInput>();
    render(
      <ComposerEditor
        ref={ref}
        testID="editor"
        autoCorrect={false}
        selectionColor="#0a84ff"
      />,
    );
    const editor = screen.getByTestId("editor");
    expect(editor).toHaveProp("autoCorrect", false);
    expect(editor).toHaveProp("selectionColor", "#0a84ff");
    expect(ref.current).toBeInstanceOf(TextInput);
  });
});
