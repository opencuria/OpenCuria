import { fileURLToPath } from "node:url";

export default {
  resolve: {
    alias: {
      "react-native": fileURLToPath(
        new URL("./test-mocks/react-native.ts", import.meta.url),
      ),
      "@opencuria/chat-core": fileURLToPath(
        new URL("../../../packages/chat-core/src", import.meta.url),
      ),
      "@opencuria/client": fileURLToPath(
        new URL("../../../packages/client/src", import.meta.url),
      ),
      "expo-constants": fileURLToPath(
        new URL("./test-mocks/expo-constants.ts", import.meta.url),
      ),
      "expo-file-system": fileURLToPath(
        new URL("./test-mocks/expo-file-system.ts", import.meta.url),
      ),
      "expo-sharing": fileURLToPath(
        new URL("./test-mocks/expo-sharing.ts", import.meta.url),
      ),
      "expo-secure-store": fileURLToPath(
        new URL("./test-mocks/expo-secure-store.ts", import.meta.url),
      ),
      "expo-crypto": fileURLToPath(
        new URL("./test-mocks/expo-crypto.ts", import.meta.url),
      ),
      "expo-document-picker": fileURLToPath(
        new URL("./test-mocks/expo-document-picker.ts", import.meta.url),
      ),
      "expo-image-picker": fileURLToPath(
        new URL("./test-mocks/expo-image-picker.ts", import.meta.url),
      ),
      "expo-image-manipulator": fileURLToPath(
        new URL("./test-mocks/expo-image-manipulator.ts", import.meta.url),
      ),
    },
  },
  test: { environment: "node", include: ["**/*.test.ts"] },
};
