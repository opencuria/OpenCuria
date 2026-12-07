import { fireEvent, render, screen } from "@testing-library/react-native";
import { ThemeProvider } from "../../ui/theme";
import { actAsync } from "../../ui/testing.fixtures";
import { GitBranchSheet, type GitBranchForm } from "./GitBranchSheet";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);

const create: GitBranchForm = {
  mode: "create",
  fromHash: "c2",
  baseLabel: "c2 Fix tests",
};

function renderSheet(
  form: GitBranchForm | null,
  { busy = false, done = true } = {},
) {
  const onClose = jest.fn();
  const onSubmit = jest.fn(() => Promise.resolve(done));
  const element = (current: GitBranchForm | null) => (
    <ThemeProvider>
      <GitBranchSheet
        form={current}
        busy={busy}
        onClose={onClose}
        onSubmit={onSubmit}
      />
    </ThemeProvider>
  );
  const tree = render(element(form));
  return {
    onClose,
    onSubmit,
    reopen: (next: GitBranchForm | null) => {
      tree.rerender(element(next));
    },
    tree,
  };
}

const field = () => screen.getByTestId("git-branch-name");
const submit = () => screen.getByTestId("git-branch-submit");

describe("GitBranchSheet", () => {
  it("renders nothing without a form", () => {
    expect(renderSheet(null).tree.toJSON()).toBeNull();
  });

  it("creates a branch at a commit, checked out unless unticked", async () => {
    const { onSubmit, onClose } = renderSheet(create);
    expect(screen.getByText("New branch at c2 Fix tests.")).toBeTruthy();
    expect(submit()).toBeDisabled();
    fireEvent.changeText(field(), "  feature/x ");
    fireEvent.press(
      screen.getByRole("checkbox", { name: "Check out new branch" }),
    );
    await actAsync(() => {
      fireEvent.press(submit());
    });
    expect(onSubmit).toHaveBeenCalledWith("feature/x", false);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("creates from a stash without the checkout choice", async () => {
    const { onSubmit } = renderSheet({ ...create, stash: "stash@{0}" });
    expect(
      screen.getByText(
        "New branch at c2 Fix tests (the stash is applied onto the new branch).",
      ),
    ).toBeTruthy();
    expect(screen.queryByRole("checkbox")).toBeNull();
    fireEvent.changeText(field(), "from-stash");
    await actAsync(() => {
      fireEvent(field(), "submitEditing");
    });
    expect(onSubmit).toHaveBeenCalledWith("from-stash", true);
  });

  it("renames only to a different name", () => {
    const { onSubmit } = renderSheet({ mode: "rename", branch: "main" });
    expect(screen.getByText("Rename main.")).toBeTruthy();
    expect(field().props).toMatchObject({ value: "main" });
    expect(submit()).toBeDisabled();
    fireEvent.changeText(field(), " main ");
    expect(submit()).toBeDisabled();
    fireEvent.changeText(field(), "trunk");
    expect(submit()).toBeEnabled();
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it("stays open when the action fails and waits while busy", async () => {
    const failed = renderSheet(create, { done: false });
    fireEvent.changeText(field(), "x");
    await actAsync(() => {
      fireEvent.press(submit());
    });
    expect(failed.onSubmit).toHaveBeenCalledTimes(1);
    expect(failed.onClose).not.toHaveBeenCalled();
    expect(submit()).toBeEnabled();
    screen.unmount();
    renderSheet(create, { busy: true });
    fireEvent.changeText(field(), "x");
    expect(submit()).toBeDisabled();
  });

  it("starts each opened form afresh", () => {
    const { reopen } = renderSheet(create);
    fireEvent.changeText(field(), "draft");
    fireEvent.press(
      screen.getByRole("checkbox", { name: "Check out new branch" }),
    );
    reopen({ ...create, fromHash: "c1" });
    expect(field().props).toMatchObject({ value: "" });
    expect(
      screen.getByRole("checkbox", { name: "Check out new branch" }),
    ).toBeChecked();
  });
});
