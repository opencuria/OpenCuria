import {
  fieldSelectionColors,
  outlinedFieldColors,
  outlinedFieldShape,
} from "./outlinedField.android";
import { getTheme } from "./theme";

describe("outlinedField (Android)", () => {
  it.each(["light", "dark"] as const)(
    "inks a focused %s field and keeps an idle one neutral",
    (scheme) => {
      const theme = getTheme(scheme);
      const colors = outlinedFieldColors(theme);
      expect(colors).toMatchObject({
        focusedIndicatorColor: theme.text,
        focusedLabelColor: theme.text,
        cursorColor: theme.text,
        unfocusedIndicatorColor: theme.separator,
        unfocusedLabelColor: theme.mutedText,
        focusedPlaceholderColor: theme.subtleText,
        focusedTrailingIconColor: theme.mutedText,
      });
    },
  );

  it("shows errors in the danger color and dims a disabled field", () => {
    const theme = getTheme("light");
    expect(outlinedFieldColors(theme)).toMatchObject({
      errorIndicatorColor: theme.danger,
      errorLabelColor: theme.danger,
      errorCursorColor: theme.danger,
      disabledTextColor: theme.subtleText,
      disabledLabelColor: theme.subtleText,
      disabledIndicatorColor: theme.separator,
      disabledTrailingIconColor: theme.subtleText,
    });
  });

  it("draws no container behind the outline in any state", () => {
    const colors = outlinedFieldColors(getTheme("dark"));
    expect([
      colors.focusedContainerColor,
      colors.unfocusedContainerColor,
      colors.disabledContainerColor,
    ]).toEqual(["#00000000", "#00000000", "#00000000"]);
  });

  it("rounds every corner of the outline by 12 dp", () => {
    expect(outlinedFieldShape().props).toMatchObject({
      cornerRadii: { topStart: 12, topEnd: 12, bottomStart: 12, bottomEnd: 12 },
    });
  });

  it("selects text with ink handles over a neutral highlight", () => {
    const theme = getTheme("dark");
    expect(fieldSelectionColors(theme)).toEqual({
      handleColor: theme.text,
      backgroundColor: theme.separator,
    });
  });
});
