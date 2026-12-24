type LinkListener = (event: { url: string }) => void;

/** expo-linking keeps the latest link of the process until it is cleared. */
export const mockLinking: {
  url: string | null;
  /** Opens a link while the app runs. */
  send: (url: string) => void;
} = { url: null, send: () => undefined };

/** The stand-in for `jest.mock("expo-linking")`. */
export const linkingModule = () => ({
  getLinkingURL: () => mockLinking.url,
  clearInitialURL: () => {
    mockLinking.url = null;
  },
  addEventListener: (_type: string, listener: LinkListener) => {
    mockLinking.send = (url) => {
      mockLinking.url = url;
      listener({ url });
    };
    return { remove: jest.fn() };
  },
});
