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
import { actAsync, field, prop } from "../ui/testing.fixtures";

type Fixtures = typeof import("../ui/testing.fixtures");

jest.mock("lucide-react-native", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").lucideIconViews(),
);
jest.mock(
  "remend",
  () =>
    jest.requireActual<Fixtures>("../ui/testing.fixtures").remendUnchanged(),
  { virtual: true },
);
jest.mock("marked", () => {
  const actual = jest.requireActual<typeof import("marked")>("marked");
  return {
    ...actual,
    marked: {
      ...actual.marked,
      lexer: jest.fn((markdown: string) => actual.marked.lexer(markdown)),
    },
  };
});
jest.mock("react-native-enriched-markdown", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").enrichedMarkdownText(),
);
jest.mock("expo-image", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").expoImage(),
);
jest.mock("expo-video", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").expoVideoViews(),
);
jest.mock("react-native-safe-area-context", () =>
  jest.requireActual<Fixtures>("../ui/testing.fixtures").noSafeAreaInsets(),
);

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
    // The stream text is throttled by a 50 ms timer: fake timers draw the
    // streamed tokens inside act, before the image arrives, instead of
    // whenever the timer fires (after the test on a slow machine).
    jest.useFakeTimers();
    try {
      render(
        <ThemeProvider>
          <StreamingFixture resolver={resolver} />
        </ThemeProvider>,
      );
      const update = screen.getByTestId("append-stream-token");

      for (let index = 0; index < 20; index += 1) fireEvent.press(update);
      await act(async () => {
        await jest.advanceTimersByTimeAsync(50);
      });
      expect(screen.getByText(/ token token$/)).toBeTruthy();
      await waitFor(() => {
        expect(resolver).toHaveBeenCalledTimes(1);
      });

      await actAsync(() => {
        resolveImage("file:///private/image.png");
      });
      expect(
        await screen.findByRole("button", {
          name: "Open image preview preview",
        }),
      ).toBeTruthy();
      expect(resolver).toHaveBeenCalledTimes(1);
      expect(consoleError).not.toHaveBeenCalled();
    } finally {
      jest.useRealTimers();
      consoleError.mockRestore();
    }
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
    const thumbnail = screen
      .UNSAFE_getAllByType(Image)
      .find(
        (image) =>
          field(prop(image, "source"), "uri") ===
          "https://curia.test/thumbnail/big.png",
      );
    expect(thumbnail && prop(thumbnail, "cachePolicy")).toBe("memory");
    expect(typeof (thumbnail && prop(thumbnail, "blurRadius"))).toBe("number");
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
      jest.fn((path: string) =>
        Promise.resolve(`https://curia.test/content${path}`),
      ),
      {
        describe: jest.fn((path: string) =>
          Promise.resolve({
            size: path.includes("long") ? 80 * 1024 * 1024 : 1024,
            thumbnailUrl: "",
          }),
        ),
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
    expect(field(prop(short, "player"), "source")).toBe(
      "https://curia.test/content/workspace/short.mp4",
    );
    fireEvent.press(
      screen.getByRole("button", { name: "Play video long, 80.0 MB" }),
    );
    const long = await screen.findByLabelText("long");
    expect(field(prop(long, "player"), "source")).toBe(
      "https://curia.test/content/workspace/long.mp4",
    );
  });
});
