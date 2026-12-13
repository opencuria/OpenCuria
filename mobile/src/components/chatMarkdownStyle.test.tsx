import { getTheme } from "../ui/theme";
import { chatMarkdownStyle } from "./chatMarkdownStyle";

const theme = getTheme("light");

describe("chatMarkdownStyle", () => {
  it("writes body text in the theme's ink with room below paragraphs", () => {
    const style = chatMarkdownStyle(theme, "body");
    expect(style.paragraph).toEqual({
      color: theme.text,
      fontSize: 17,
      lineHeight: 26,
      marginTop: 0,
      marginBottom: 14,
    });
    expect(style.list.itemSpacing).toBe(8);
    expect(style.link).toEqual({ color: theme.text, underline: true });
  });

  it("leaves no margin below a prompt", () => {
    const style = chatMarkdownStyle(theme, "prompt");
    expect(style.paragraph.marginBottom).toBe(0);
    expect(style.paragraph.fontSize).toBe(17);
  });

  it("writes quiet details smaller and muted, marks included", () => {
    const style = chatMarkdownStyle(theme, "quiet");
    expect(style.paragraph).toMatchObject({
      color: theme.mutedText,
      fontSize: 15,
      lineHeight: 22,
      marginBottom: 10,
    });
    expect(style.list).toMatchObject({
      color: theme.mutedText,
      bulletColor: theme.mutedText,
      itemSpacing: 4,
    });
    expect(style.strong.color).toBe(theme.mutedText);
    expect(style.code.color).toBe(theme.mutedText);
  });

  it("keeps headings, code blocks and tables in the full ink of the theme", () => {
    const dark = getTheme("dark");
    const style = chatMarkdownStyle(dark, "quiet");
    expect(style.h1).toEqual({
      color: dark.text,
      fontSize: 26,
      lineHeight: 32,
      fontWeight: "600",
      marginTop: 20,
      marginBottom: 8,
    });
    expect(style.h4).toEqual({
      color: dark.text,
      fontSize: 17,
      lineHeight: 24,
      fontWeight: "600",
    });
    expect(style.codeBlock.color).toBe(dark.text);
    expect(style.codeBlock.backgroundColor).toBe(dark.codeBackground);
    expect(style.table.borderColor).toBe(dark.border);
    expect(style.blockquote.color).toBe(dark.mutedText);
  });
});
