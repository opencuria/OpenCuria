import { fireEvent, render, screen } from "@testing-library/react-native";
import type { Workspace } from "@opencuria/client/types/workspaces";
import {
  buildCapturedImage,
  buildImageInstance,
} from "@opencuria/client/types/images.fixtures";
import { showToast } from "../ui/toast";
import { ThemeProvider } from "../ui/theme";
import { actAsync } from "../ui/testing.fixtures";
import { CaptureImageSheet } from "./CaptureImageSheet";
import {
  api,
  asClient,
  baseImage,
  mockClient,
  runner,
  workspace,
  workspaceCatalog,
} from "./workspaces.fixtures";

jest.mock("lucide-react-native", () =>
  jest
    .requireActual<
      typeof import("../ui/testing.fixtures")
    >("../ui/testing.fixtures")
    .lucideIconsHidden(),
);
jest.mock("react-native-safe-area-context", () =>
  jest
    .requireActual<
      typeof import("../ui/testing.fixtures")
    >("../ui/testing.fixtures")
    .noSafeAreaInsets(),
);
jest.mock("../ui/toast", () => ({
  ...jest.requireActual<typeof import("../ui/toast")>("../ui/toast"),
  showToast: jest.fn(),
}));

const toast = jest.mocked(showToast);

const nodeDev = buildCapturedImage({
  id: "image-1",
  name: "node-dev",
  runner_id: runner.id,
  versions: [buildImageInstance({ id: "version-3", version: 3 })],
});
const elsewhere = buildCapturedImage({
  id: "image-2",
  name: "far",
  runner_id: "runner-2",
});

function renderCapture(target: Workspace | null, client = mockClient()) {
  const onClose = jest.fn();
  const onCaptured = jest.fn(() => Promise.resolve());
  const tree = render(
    <ThemeProvider>
      <CaptureImageSheet
        workspace={target}
        client={asClient(client)}
        catalog={workspaceCatalog({ capturedImages: [nodeDev, elsewhere] })}
        onClose={onClose}
        onCaptured={onCaptured}
      />
    </ThemeProvider>,
  );
  return { client, tree, onClose, onCaptured };
}

const submit = () => screen.getByTestId("capture-submit");

beforeEach(() => {
  toast.mockClear();
});

describe("CaptureImageSheet", () => {
  it("renders nothing without a workspace", () => {
    expect(renderCapture(null).tree.toJSON()).toBeNull();
  });

  it("adds the next version to the workspace's own image by default", async () => {
    const { client, onClose, onCaptured } = renderCapture(api);
    expect(screen.queryByLabelText("Image name")).toBeNull();
    expect(screen.getByRole("button", { name: "node-dev · v4" })).toBeTruthy();
    expect(screen.queryByRole("button", { name: /^far/ })).toBeNull();
    fireEvent.changeText(screen.getByLabelText("What changed?"), "  Node 24 ");
    await actAsync(() => {
      fireEvent.press(submit());
    });
    expect(client.workspaces.captureImage).toHaveBeenCalledWith(api.id, {
      captured_image_id: "image-1",
      message: "Node 24",
    });
    expect(onClose).toHaveBeenCalledTimes(1);
    expect(onCaptured).toHaveBeenCalledTimes(1);
    expect(toast).toHaveBeenCalledWith({
      title: "Capturing image",
      message: "api briefly stops and continues on the new version.",
    });
  });

  it("captures a new image once it has a name", async () => {
    const plain = workspace({ id: "ws-plain", name: "plain" });
    const { client } = renderCapture(plain);
    expect(submit()).toBeDisabled();
    fireEvent.changeText(screen.getByLabelText("Image name"), "   ");
    expect(submit()).toBeDisabled();
    fireEvent.changeText(screen.getByLabelText("Image name"), " python ");
    fireEvent.changeText(
      screen.getByLabelText("What changed?"),
      "x".repeat(600),
    );
    await actAsync(() => {
      fireEvent.press(submit());
    });
    expect(client.workspaces.captureImage).toHaveBeenCalledWith(plain.id, {
      name: "python",
      message: "x".repeat(500),
    });
  });

  it("switches between a new image and a new version", () => {
    renderCapture(api);
    fireEvent.press(screen.getByRole("button", { name: "New image" }));
    expect(screen.getByLabelText("Image name")).toBeTruthy();
    expect(submit()).toBeDisabled();
    fireEvent.press(screen.getByRole("button", { name: "node-dev · v4" }));
    expect(screen.queryByLabelText("Image name")).toBeNull();
    expect(submit()).toBeEnabled();
  });

  it("reports a refused capture and keeps the sheet open", async () => {
    const client = mockClient();
    client.workspaces.captureImage.mockRejectedValueOnce(new Error(""));
    const { onClose, onCaptured } = renderCapture(api, client);
    await actAsync(() => {
      fireEvent.press(submit());
    });
    expect(onClose).not.toHaveBeenCalled();
    expect(onCaptured).not.toHaveBeenCalled();
    expect(toast).toHaveBeenCalledWith({
      title: "Capture refused",
      message: "Check the runner's operations for the exact diagnostic.",
      tone: "error",
    });
    expect(submit()).toBeEnabled();
  });

  it("blocks a stopped workspace whose credentials are still on disk", () => {
    renderCapture(
      workspace({
        status: "stopped",
        credentials_present: true,
        base_image: baseImage,
      }),
    );
    expect(
      screen.getByText(
        "Credentials are still on disk. Start and stop the workspace to remove them before capturing.",
      ),
    ).toBeTruthy();
    expect(submit()).toBeDisabled();
  });
});
