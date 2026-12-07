import {
  fireEvent,
  getDefaultNormalizer,
  render,
  screen,
} from "@testing-library/react-native";
import * as Clipboard from "expo-clipboard";
import type {
  GitCommit,
  GitCommitDetails,
  GitCommitFile,
} from "@opencuria/chat-core/gitTypes";
import { ThemeProvider } from "../../ui/theme";
import type { GitDiffTarget } from "./GitDiffSheet";
import { GitCommitSheet } from "./GitCommitSheet";
import { gitCommit } from "./gitRepo.fixtures";

jest.mock(
  "lucide-react-native",
  () => new Proxy({}, { get: () => () => null }),
);
jest.mock("expo-clipboard", () => ({
  setStringAsync: jest.fn(() => Promise.resolve(true)),
}));
jest.mock("../../components/WorkspaceFileIcon", () => ({
  WorkspaceFileIcon: () => null,
}));

const commit: GitCommit = {
  ...gitCommit("c0ffee1234567890", ["aaaaaaaa1111", "bbbbbbbb2222"], "Merge"),
  authorEmail: "ada@example.com",
};

function file(newPath: string, patch: Partial<GitCommitFile> = {}) {
  return {
    oldPath: newPath,
    newPath,
    status: "M" as const,
    additions: 2,
    deletions: 1,
    ...patch,
  };
}

function details(patch: Partial<GitCommitDetails> = {}): GitCommitDetails {
  return {
    hash: commit.hash,
    message: "Merge branch 'feature'",
    parents: commit.parents,
    author: "Ada",
    authorEmail: "ada@example.com",
    authorDate: "2026-11-03T10:00:00Z",
    committer: "Ada",
    committerEmail: "ada@example.com",
    committerDate: "2026-11-03T10:00:00Z",
    body: "  Brings the feature in.  ",
    fileChanges: [file("src/a.ts"), file("README.md", { additions: 5 })],
    ...patch,
  };
}

interface SheetProps {
  commit: GitCommit | null;
  details: GitCommitDetails | null;
  loading: boolean;
  error: string | null;
}

function diffTarget(path: string): GitDiffTarget {
  return {
    path,
    label: commit.hash.slice(0, 8),
    load: () => new Promise(() => undefined),
    loadImage: () => Promise.resolve(null),
  };
}

function renderSheet(patch: Partial<SheetProps> = {}) {
  const onRetry = jest.fn();
  const fileDiff = jest.fn((_commit: GitCommit, changed: GitCommitFile) =>
    diffTarget(changed.newPath),
  );
  const sheet = (props: Partial<SheetProps>) => (
    <ThemeProvider>
      <GitCommitSheet
        commit={commit}
        details={details()}
        loading={false}
        error={null}
        actions={[]}
        onAction={jest.fn()}
        onRetry={onRetry}
        fileDiff={fileDiff}
        onClose={jest.fn()}
        {...props}
      />
    </ThemeProvider>
  );
  const view = render(sheet(patch));
  return {
    onRetry,
    fileDiff,
    rerender: (next: Partial<SheetProps>) => {
      view.rerender(sheet(next));
    },
  };
}

describe("GitCommitSheet: summary", () => {
  it("renders nothing without a commit", () => {
    renderSheet({ commit: null });
    expect(screen.queryByTestId("git-commit-sheet")).toBeNull();
  });

  it("shows the loaded subject and trimmed body, author, parents and copies the hash", () => {
    renderSheet();
    expect(screen.getByText("Merge branch 'feature'")).toBeTruthy();
    const untrimmed = getDefaultNormalizer({ trim: false });
    expect(
      screen.getByText("Brings the feature in.", { normalizer: untrimmed }),
    ).toBeTruthy();
    expect(screen.getByText("Ada <ada@example.com>")).toBeTruthy();
    expect(screen.getByText("Parents")).toBeTruthy();
    expect(screen.getByText("aaaaaaaa, bbbbbbbb")).toBeTruthy();
    expect(screen.queryByText("Committer")).toBeNull();
    fireEvent.press(screen.getByLabelText("Copy commit hash"));
    expect(Clipboard.setStringAsync).toHaveBeenCalledWith(commit.hash);
  });

  it("falls back to the commit's own text until details have one", () => {
    renderSheet({
      commit: { ...commit, parents: ["aaaaaaaa1111"], body: "Row body" },
      details: details({ message: "", body: "" }),
    });
    expect(screen.getByText("Merge")).toBeTruthy();
    expect(screen.queryByText("Row body")).toBeNull();
    expect(screen.getByText("Parent")).toBeTruthy();

    screen.unmount();
    renderSheet({
      commit: { ...commit, parents: [], body: "Row body" },
      details: null,
    });
    expect(screen.getByText("Row body")).toBeTruthy();
    expect(screen.queryByText("Parent")).toBeNull();
    expect(screen.queryByText("Parents")).toBeNull();
  });

  it("names a different committer and formats the author date", () => {
    renderSheet({ details: details({ committer: "Grace" }) });
    expect(screen.getByText("Committer")).toBeTruthy();
    expect(screen.getByText("Grace")).toBeTruthy();
    expect(screen.queryByText("2026-11-03T10:00:00Z")).toBeNull();
  });

  it("shows an unparsable date as it came", () => {
    renderSheet({ details: details({ authorDate: "yesterday" }) });
    expect(screen.getByText("yesterday")).toBeTruthy();
  });

  it("titles a stash by its selector", () => {
    renderSheet({
      commit: {
        ...commit,
        stash: {
          selector: "stash@{0}",
          hash: commit.hash,
          baseHash: null,
          message: "WIP on main",
          author: "Ada",
          authorEmail: "",
          timestamp: commit.timestamp,
        },
      },
    });
    expect(screen.getByText("stash@{0}")).toBeTruthy();
    expect(screen.queryByText("c0ffee12")).toBeNull();
  });
});

describe("GitCommitSheet: changed files", () => {
  it("counts the files and their changes and shows renames", () => {
    renderSheet({
      details: details({
        fileChanges: [
          file("src/a.ts"),
          file("src/new.ts", { oldPath: "src/old.ts", status: "R" }),
        ],
      }),
    });
    expect(screen.getByText("2 FILES CHANGED")).toBeTruthy();
    expect(screen.getAllByText("+4").length).toBe(1);
    expect(screen.getByText("src/old.ts → src/new.ts")).toBeTruthy();
    expect(screen.getByText("src")).toBeTruthy();
  });

  it("says one file in the singular", () => {
    renderSheet({ details: details({ fileChanges: [file("a.ts")] }) });
    expect(screen.getByText("1 FILE CHANGED")).toBeTruthy();
  });

  it("shows a spinner while the first details load", () => {
    renderSheet({ details: null, loading: true });
    expect(screen.getByText("FILES CHANGED")).toBeTruthy();
    expect(screen.queryByTestId("git-commit-file")).toBeNull();
    expect(screen.queryByText("Try again")).toBeNull();
  });

  it("shows the error with a retry until details arrive", () => {
    const { onRetry } = renderSheet({ details: null, error: "No such commit" });
    expect(screen.getByText("No such commit")).toBeTruthy();
    fireEvent.press(screen.getByText("Try again"));
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("keeps the last files while the same commit reloads, not for another commit", () => {
    const { rerender } = renderSheet();
    rerender({ details: null, loading: true });
    expect(screen.getAllByTestId("git-commit-file")).toHaveLength(2);
    rerender({ details: null, error: "Offline" });
    expect(screen.queryByText("Offline")).toBeNull();

    rerender({
      commit: { ...commit, hash: "fedcba9876543210" },
      details: null,
      loading: true,
    });
    expect(screen.queryByTestId("git-commit-file")).toBeNull();
  });

  it("opens a file's diff above the sheet and closes it for another commit", () => {
    const { fileDiff, rerender } = renderSheet();
    fireEvent.press(screen.getByLabelText("Show changes in README.md"));
    expect(fileDiff).toHaveBeenCalledWith(
      commit,
      file("README.md", { additions: 5 }),
    );
    expect(screen.getByTestId("git-diff-sheet")).toBeTruthy();

    const other = { ...commit, hash: "fedcba9876543210" };
    rerender({ commit: other, details: details({ hash: other.hash }) });
    expect(screen.queryByTestId("git-diff-sheet")).toBeNull();
  });
});
