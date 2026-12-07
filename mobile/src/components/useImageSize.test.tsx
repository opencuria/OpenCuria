import { act, renderHook, waitFor } from "@testing-library/react-native";
import { Image } from "react-native";
import { useImageSize } from "./useImageSize";

type SizeCallback = (width: number, height: number) => void;

describe("useImageSize", () => {
  const sizes = new Map<string, [number, number]>();
  let getSize: jest.SpyInstance;

  beforeEach(() => {
    sizes.clear();
    getSize = jest
      .spyOn(Image, "getSize")
      .mockImplementation(
        (
          uri: string,
          success: SizeCallback,
          failure?: (e: unknown) => void,
        ) => {
          const size = sizes.get(uri);
          if (size) success(...size);
          else failure?.(new Error("unreadable"));
        },
      );
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  it("reads the pixel size of the file and follows a new file", async () => {
    sizes.set("file:///a.png", [1920, 1080]);
    sizes.set("file:///b.png", [640, 480]);
    const hook = renderHook(({ uri }: { uri: string }) => useImageSize(uri), {
      initialProps: { uri: "file:///a.png" },
    });
    await waitFor(() => {
      expect(hook.result.current).toEqual({ width: 1920, height: 1080 });
    });
    hook.rerender({ uri: "file:///b.png" });
    await waitFor(() => {
      expect(hook.result.current).toEqual({ width: 640, height: 480 });
    });
  });

  it("knows no size without a file, for an unreadable or an empty picture", async () => {
    sizes.set("file:///empty.png", [0, 0]);
    expect(renderHook(() => useImageSize(null)).result.current).toBeNull();
    const unreadable = renderHook(() => useImageSize("file:///gone.png"));
    const empty = renderHook(() => useImageSize("file:///empty.png"));
    await waitFor(() => {
      expect(getSize).toHaveBeenCalledTimes(2);
    });
    expect(unreadable.result.current).toBeNull();
    expect(empty.result.current).toBeNull();
  });

  it("drops the size of the previous file at once and ignores its late answers", () => {
    const answers: (() => void)[] = [];
    const answerLater = (uri: string, success: SizeCallback) => {
      answers.push(success.bind(null, uri.length, 10));
    };
    getSize.mockImplementation(answerLater);
    const hook = renderHook(({ uri }: { uri: string }) => useImageSize(uri), {
      initialProps: { uri: "file:///first.png" },
    });
    const answer = (index: number) => {
      act(() => {
        answers[index]?.();
      });
    };
    answer(0);
    expect(hook.result.current).toEqual({ width: 17, height: 10 });
    hook.rerender({ uri: "file:///second.png" });
    expect(hook.result.current).toBeNull();
    answer(1);
    expect(hook.result.current).toEqual({ width: 18, height: 10 });
    answer(0);
    expect(hook.result.current).toEqual({ width: 18, height: 10 });
  });
});
