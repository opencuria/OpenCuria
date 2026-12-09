import { fileURLToPath, URL } from 'node:url'

import { defineConfig } from 'vitest/config'
import vue from '@vitejs/plugin-vue'
import { sharedTest } from '../vitest.shared'

export default defineConfig({
  // The config's directory, also when another directory runs it (Stryker).
  root: fileURLToPath(new URL('.', import.meta.url)),
  plugins: [vue()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  test: {
    ...sharedTest({ measured: ['src/**', 'build/**'], setupFiles: ['test/setup.ts'] }),
    environment: 'jsdom',
    globals: true,
    include: ['src/**/*.{test,spec}.ts', 'build/**/*.test.ts', 'test/project/**/*.test.ts'],
  },
})
