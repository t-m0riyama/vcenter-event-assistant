import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from 'typescript-eslint'
import { defineConfig, globalIgnores } from 'eslint/config'

const browserDialogs = ['confirm', 'alert', 'prompt']
const BROWSER_DIALOG_MESSAGE =
  'ブラウザ標準のダイアログは使わない。確認は hooks/useConfirmDialog.tsx の useConfirmDialog で出す（docs/design/design-ui-ux.md 1.5）。'

export default defineConfig([
  globalIgnores(['dist', 'e2e', 'playwright.config.ts']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      js.configs.recommended,
      tseslint.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
  },
  {
    // ブラウザ標準のダイアログは使わない（Issue #528）。確認は hooks/useConfirmDialog.tsx で出す。
    // テストは、標準のダイアログに戻っていないことを確かめるために confirm を差し替えるので対象外。
    files: ['src/**/*.{ts,tsx}'],
    ignores: ['src/**/*.test.{ts,tsx}', 'src/test/**'],
    rules: {
      'no-restricted-globals': ['error', ...browserDialogs.map((name) => ({ name, message: BROWSER_DIALOG_MESSAGE }))],
      'no-restricted-properties': [
        'error',
        ...['window', 'globalThis', 'self'].flatMap((object) =>
          browserDialogs.map((property) => ({ object, property, message: BROWSER_DIALOG_MESSAGE })),
        ),
      ],
    },
  },
])
