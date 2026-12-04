import React from "react";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react-native";
import { Image, Pressable, Text } from "react-native";
import { ChatMarkdown } from "./ChatMarkdown";
import { ThemeProvider } from "../ui/theme";

jest.mock("lucide-react-native", () => {
  const React = require("react");
  const ReactNative = require("react-native");
  const icon = (props: Record<string, unknown>) =>
    React.createElement(ReactNative.View, props);
  return new Proxy({}, { get: () => icon });
});
jest.mock(
  "remend",
  () => ({ __esModule: true, default: (markdown: string) => markdown }),
  { virtual: true },
);
jest.mock("marked", () => {
  const actual = jest.requireActual("marked");
  return {
    ...actual,
    marked: {
      ...actual.marked,
      lexer: jest.fn((markdown: string) => actual.marked.lexer(markdown)),
    },
  };
});
jest.mock("react-native-enriched-markdown", () => ({
  EnrichedMarkdownText: ({ markdown }: { markdown: string }) => {
    const React = require("react");
    const ReactNative = require("react-native");
    return React.createElement(ReactNative.Text, null, markdown);
  },
}));
jest.mock("expo-image", () => {
  const React = require("react");
  const ReactNative = require("react-native");
  return {
    Image: (props: Record<string, unknown>) =>
      React.createElement(ReactNative.Image, props),
  };
});
jest.mock("expo-video", () => ({
  useVideoPlayer: (source: string) => ({ source }),
  VideoView: ({ accessibilityLabel, ...props }: Record<string, unknown>) => {
    const React = require("react");
    const ReactNative = require("react-native");
    return React.createElement(ReactNative.View, {
      ...props,
      accessibilityLabel,
    });
  },
}));
jest.mock("react-native-safe-area-context", () => ({
  useSafeAreaInsets: () => ({ top: 0, right: 0, bottom: 0, left: 0 }),
}));

function StreamingFixture({
  resolver,
}: {
  resolver: (path: string) => Promise<string>;
}) {
  const [markdown, setMarkdown] = React.useState(
    "![preview](/workspace/picture.png)",
  );
  return (
    <>
      <ChatMarkdown markdown={markdown} streaming resolveMedia={resolver} />
      <Pressable
        testID="append-stream-token"
        onPress={() => {
          setMarkdown((current) => `${current} token`);
        }}
      >
        <Text>Append token</Text>
      </Pressable>
    </>
  );
}

describe("ChatMarkdown media handling", () => {
  it("deduplicates a pending media read across streaming updates and emits no React warnings", async () => {
    let resolveImage!: (uri: string) => void;
    const resolver = jest.fn(
      () =>
        new Promise<string>((resolve) => {
          resolveImage = resolve;
        }),
    );
    const consoleError = jest
      .spyOn(console, "error")
      .mockImplementation(() => undefined);
    render(
      <ThemeProvider>
        <StreamingFixture resolver={resolver} />
      </ThemeProvider>,
    );
    const update = screen.getByTestId("append-stream-token");

    for (let index = 0; index < 20; index += 1) fireEvent.press(update);
    await waitFor(() => {
      expect(resolver).toHaveBeenCalledTimes(1);
    });

    await act(async () => {
      resolveImage("file:///private/image.png");
    });
    expect(
      await screen.findByRole("button", { name: "Open image preview preview" }),
    ).toBeTruthy();
    expect(resolver).toHaveBeenCalledTimes(1);
    expect(consoleError).not.toHaveBeenCalled();
    consoleError.mockRestore();
  });

  it("retries a failed read in the background until the image arrives", async () => {
    jest.useFakeTimers();
    try {
      const resolver = jest
        .fn()
        .mockRejectedValueOnce(new Error("Socket is not connected"))
        .mockRejectedValueOnce(new Error("File transfer timed out"))
        .mockResolvedValue("file:///private/shot.png");
      render(
        <ThemeProvider>
          <ChatMarkdown
            markdown={"![shot](/workspace/shot.png)"}
            resolveMedia={resolver}
          />
        </ThemeProvider>,
      );
      expect(screen.getByLabelText("Loading shot")).toBeTruthy();
      await act(async () => {
        await jest.advanceTimersByTimeAsync(1_000);
      });
      await act(async () => {
        await jest.advanceTimersByTimeAsync(2_000);
      });
      expect(
        await screen.findByRole("button", { name: "Open image preview shot" }),
      ).toBeTruthy();
      expect(resolver).toHaveBeenCalledTimes(3);
    } finally {
      jest.useRealTimers();
    }
  });

  it("offers a manual retry after a permanent failure", async () => {
    const permanent = Object.assign(new Error("Too large"), {
      retryable: false,
    });
    const resolver = jest
      .fn()
      .mockRejectedValueOnce(permanent)
      .mockResolvedValue("file:///private/shot.png");
    render(
      <ThemeProvider>
        <ChatMarkdown
          markdown={"![shot](/workspace/shot.png)"}
          resolveMedia={resolver}
        />
      </ThemeProvider>,
    );
    fireEvent.press(
      await screen.findByRole("button", { name: "Retry loading shot" }),
    );
    expect(
      await screen.findByRole("button", { name: "Open image preview shot" }),
    ).toBeTruthy();
    expect(resolver).toHaveBeenCalledTimes(2);
  });

  it("shows large media as a blurred preview that loads on tap and stays loaded", async () => {
    const resolver = Object.assign(
      jest.fn().mockResolvedValue("file:///private/big.png"),
      {
        describe: jest.fn().mockResolvedValue({
          size: 12 * 1024 * 1024,
          thumbnailUrl: "https://curia.test/thumbnail/big.png",
        }),
      },
    );
    const markdown = "![big](/workspace/big.png)";
    const tree = render(
      <ThemeProvider>
        <ChatMarkdown markdown={markdown} resolveMedia={resolver} />
      </ThemeProvider>,
    );
    const placeholder = await screen.findByRole("button", {
      name: "Load image big, 12.0 MB",
    });
    expect(screen.getByText("12.0 MB")).toBeTruthy();
    expect(
      screen
        .UNSAFE_getAllByType(Image)
        .map(({ props }) => props)
        .find(({ source }) => source.uri.includes("/thumbnail/")),
    ).toMatchObject({
      source: { uri: "https://curia.test/thumbnail/big.png" },
      blurRadius: expect.any(Number),
      cachePolicy: "memory",
    });
    expect(resolver).not.toHaveBeenCalled();
    fireEvent.press(placeholder);
    expect(
      await screen.findByRole("button", { name: "Open image preview big" }),
    ).toBeTruthy();
    expect(resolver).toHaveBeenCalledTimes(1);

    // Scrolled away and back, the requested picture loads without asking.
    tree.rerender(
      <ThemeProvider>
        <ChatMarkdown
          markdown={markdown}
          resolveMedia={resolver}
          mediaVisible={false}
        />
      </ThemeProvider>,
    );
    tree.rerender(
      <ThemeProvider>
        <ChatMarkdown markdown={markdown} resolveMedia={resolver} />
      </ThemeProvider>,
    );
    expect(
      await screen.findByRole("button", { name: "Open image preview big" }),
    ).toBeTruthy();
    expect(resolver).toHaveBeenCalledTimes(2);
  });

  it("streams small videos from their link and offers to play large ones", async () => {
    const resolver = Object.assign(
      jest.fn(async (path: string) => `https://curia.test/content${path}`),
      {
        describe: jest.fn(async (path: string) => ({
          size: path.includes("long") ? 80 * 1024 * 1024 : 1024,
          thumbnailUrl: "",
        })),
      },
    );
    render(
      <ThemeProvider>
        <ChatMarkdown
          markdown={
            "![short](/workspace/short.mp4)\n\n![long](/workspace/long.mp4)"
          }
          resolveMedia={resolver}
        />
      </ThemeProvider>,
    );
    const short = await screen.findByLabelText("short");
    expect(short.props.player.source).toBe(
      "https://curia.test/content/workspace/short.mp4",
    );
    fireEvent.press(
      screen.getByRole("button", { name: "Play video long, 80.0 MB" }),
    );
    expect((await screen.findByLabelText("long")).props.player.source).toBe(
      "https://curia.test/content/workspace/long.mp4",
    );
  });
});
