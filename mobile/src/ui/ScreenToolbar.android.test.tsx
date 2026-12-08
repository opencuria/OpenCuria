import { fireEvent, render } from "@testing-library/react-native";
import {
  ScreenToolbar,
  type ScreenToolbarProps,
} from "./ScreenToolbar.android";
import { first, nativeViews, prop } from "./testing.fixtures";
import { ThemeProvider, getTheme } from "./theme";

const light = getTheme("light");

function toolbar(props: Partial<ScreenToolbarProps> = {}) {
  const onClose = jest.fn();
  render(
    <ThemeProvider initialMode="light">
      <ScreenToolbar
        title="Plugins"
        subtitle="3 enabled"
        showClose
        onClose={onClose}
        {...props}
      />
    </ThemeProvider>,
  );
  return { onClose, bar: first(nativeViews({ title: "Plugins" })) };
}

describe("ScreenToolbar (Android)", () => {
  it("draws the system toolbar in hex ink colors on the screen's canvas", () => {
    const { bar, onClose } = toolbar();
    expect(bar.props).toMatchObject({
      subtitle: "3 enabled",
      showClose: true,
      titleColor: light.text,
      subtitleColor: light.mutedText,
      surfaceColor: light.background,
      tintColor: light.text,
      menuItems: [],
      style: { height: 56, width: "100%" },
    });
    expect(prop(bar, "navigationIcon")).toBeUndefined();
    fireEvent(bar, "close");
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("passes the navigation icon it is given", () => {
    const { bar } = toolbar({ navigationIcon: "back" });
    expect(bar).toHaveProp("navigationIcon", "back");
  });

  it("ignores a menu action without a handler", () => {
    const { bar } = toolbar({ actions: [{ id: "sort", title: "Sort" }] });
    expect(prop(bar, "menuItems")).toEqual([
      { id: "sort", title: "Sort", enabled: true, checked: false },
    ]);
    expect(() => {
      fireEvent(bar, "menuAction", { nativeEvent: { id: "sort" } });
    }).not.toThrow();
  });

  it("docks the search field below the bar only when the screen searches", () => {
    toolbar();
    expect(nativeViews({ singleLine: true })).toHaveLength(0);
    const onChange = jest.fn();
    toolbar({ search: { value: "", onChange, placeholder: "Search plugins" } });
    const field = first(nativeViews({ singleLine: true }));
    fireEvent(field, "valueChange", { nativeEvent: { text: "git" } });
    expect(onChange).toHaveBeenCalledWith("git");
  });
});
