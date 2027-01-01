import { defineConfig, devices } from '@playwright/test'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { AUTH_STATE_FILE, E2E_PASSWORD, E2E_USERNAME } from './e2e/credentials'

/**
 * Playwright 設定（`frontend/e2e` 全テスト共通）。
 *
 * **既定の E2E:** `PLAYWRIGHT_USE_EXISTING_SERVER` が未設定のとき、`webServer` で
 * テスト専用の uvicorn を新規起動する（`E2E_PORT`、既定は 9323）。開発用の
 * `localhost:8000` とは別ポートで衝突しない。
 *
 * **ドキュメント用スクリーンショット**（`docs/images`）は、リポジトリルートの
 * `uv run scripts/capture_ui_screenshots.py` が既定で既起動の `http://127.0.0.1:8000`
 * に接続する想定（Playwright は API を起動しない）。
 *
 * 手元の既起動 API だけに E2E を向けたいときは `PLAYWRIGHT_USE_EXISTING_SERVER=1` と
 * `E2E_PORT` または `E2E_BASE_URL` を設定する。
 *
 * **ドキュメント用 PNG を Playwright が起動して取得するとき**（`capture_ui_screenshots.py --spawn-server` /
 * `npm run screenshots:spawn`）だけ、環境変数 `SCREENSHOT_E2E_SEED=1` を付与する。通常の `npm run e2e` では
 * 付けず空 DB で検証する。
 *
 * **ログイン:** `setup` プロジェクト（`e2e/auth.setup.ts`）が画面から admin でログインし、Cookie を
 * `e2e/.auth/admin.json` に保存する。各 spec はそれを `storageState` として使う。起動するサーバーには
 * 同じ資格情報を `VEA_BOOTSTRAP_ADMIN_*` で渡す（`e2e/credentials.ts`）。
 *
 * @see リポジトリルートの `docs/development/development.md`（ドキュメント用キャプチャと E2E の前提）
 */
const __dirname = path.dirname(fileURLToPath(import.meta.url))
const repoRoot = path.join(__dirname, '..')
const port = process.env.E2E_PORT ?? '9323'
/** 既に起動済みのサーバーに向ける場合は `E2E_BASE_URL` または `E2E_PORT` で上書き */
const baseURL =
  process.env.E2E_BASE_URL?.replace(/\/$/, '') ?? `http://127.0.0.1:${port}`

/**
 * 手元で API が動いているだけに E2E を向けたいときは、サーバー起動を省略する。
 * 例: `PLAYWRIGHT_USE_EXISTING_SERVER=1 E2E_PORT=8000 npx playwright test`
 */
const useExistingServerOnly = process.env.PLAYWRIGHT_USE_EXISTING_SERVER === '1'

/**
 * インシデントの LLM の要約（Issue #555）の E2E だけは、別のサーバーで流す。機能は既定で有効だが、LLM が未設定では
 * 使えないので、モックのモード（外部の LLM を呼ばない）にする。認証は無効にする（ログインの状態を分けずに済み、認証が
 * 無効のときの注記も確かめられる）。
 * ほかの spec のサーバーの設定は変えない。
 */
const llmPort = process.env.E2E_LLM_PORT ?? String(Number(port) + 1)
const llmBaseURL = process.env.E2E_LLM_BASE_URL?.replace(/\/$/, '') ?? `http://127.0.0.1:${llmPort}`
const LLM_SPEC = /incident-llm-summary\.spec\.ts/
/**
 * 既に起動済みのサーバーに向けるとき（`PLAYWRIGHT_USE_EXISTING_SERVER=1`）は、LLM の要約のサーバーを起動しない。
 * `E2E_LLM_BASE_URL` か `E2E_LLM_PORT` で向け先を渡したときだけ、この spec を流す（無いと空のポートへ向かって落ちる）。
 */
const runLlmSummary =
  !useExistingServerOnly || !!process.env.E2E_LLM_BASE_URL || !!process.env.E2E_LLM_PORT

/**
 * ログのホストの対応（Issue #569）の E2E は、IP で集めたログとインベントリのホストが要るので、シードを入れた専用のサーバーで流す
 * （ログを作る HTTP の経路は無い）。対応を変えるので、既に起動済みのサーバーには向けない。
 */
const logHostsPort = process.env.E2E_LOG_HOSTS_PORT ?? String(Number(port) + 2)
const logHostsBaseURL = `http://127.0.0.1:${logHostsPort}`
const LOG_HOSTS_SPEC = /log-host-links\.spec\.ts/
const screenshotsIgnore = process.env.E2E_RUN_SCREENSHOTS_SPEC === '1' ? [] : ['**/screenshots.spec.ts']

/**
 * E2E は `frontend/dist` を uvicorn が同一オリジンで配信する前提。
 * `npm run e2e` が先に `npm run build` を実行する。
 */
export default defineConfig({
  testDir: './e2e',
  /** `screenshots.spec.ts` はドキュメント用でシード DB を前提とする。`npm run e2e` では除外し、`capture_ui_screenshots.py` / `npm run screenshots*` が `E2E_RUN_SCREENSHOTS_SPEC=1` を付けて実行する。 */
  testIgnore: screenshotsIgnore,
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  workers: process.env.CI ? 1 : undefined,
  reporter: process.env.CI ? 'github' : 'list',
  use: {
    baseURL,
    trace: 'on-first-retry',
  },
  projects: [
    { name: 'setup', testMatch: /auth\.setup\.ts/ },
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'], storageState: AUTH_STATE_FILE },
      dependencies: ['setup'],
      // プロジェクトの testIgnore は全体の指定を上書きするので、スクリーンショットの除外も並べる。
      testIgnore: [...screenshotsIgnore, LLM_SPEC, LOG_HOSTS_SPEC],
    },
    ...(runLlmSummary
      ? [{
          name: 'llm-summary',
          testMatch: LLM_SPEC,
          use: { ...devices['Desktop Chrome'], baseURL: llmBaseURL },
        }]
      : []),
    ...(useExistingServerOnly
      ? []
      : [{
          name: 'log-host-links',
          testMatch: LOG_HOSTS_SPEC,
          use: { ...devices['Desktop Chrome'], baseURL: logHostsBaseURL },
        }]),
  ],
  webServer: useExistingServerOnly
    ? undefined
    : [{
        command: `DATABASE_URL=sqlite+aiosqlite:///:memory: SCHEDULER_ENABLED=false uv run uvicorn vcenter_event_assistant.main:create_app --factory --host 127.0.0.1 --port ${port}`,
        cwd: repoRoot,
        url: `${baseURL}/health`,
        reuseExistingServer: !process.env.CI,
        timeout: 120 * 1000,
        env: {
          SCREENSHOT_E2E_SEED: process.env.SCREENSHOT_E2E_SEED ?? '',
          VEA_BOOTSTRAP_ADMIN_USERNAME: E2E_USERNAME,
          VEA_BOOTSTRAP_ADMIN_PASSWORD: E2E_PASSWORD,
        },
      }, {
        command: `DATABASE_URL=sqlite+aiosqlite:///:memory: SCHEDULER_ENABLED=false MOCK_MODE=true VEA_AUTH_ENABLED=false uv run uvicorn vcenter_event_assistant.main:create_app --factory --host 127.0.0.1 --port ${llmPort}`,
        cwd: repoRoot,
        url: `${llmBaseURL}/health`,
        // 隣の番号のポートで別の作業ツリーのサーバーが動いていても、黙ってつながらない（起動できずに落ちる）。
        reuseExistingServer: false,
        timeout: 120 * 1000,
      }, {
        command: `DATABASE_URL=sqlite+aiosqlite:///:memory: SCHEDULER_ENABLED=false VEA_AUTH_ENABLED=false SCREENSHOT_E2E_SEED=1 uv run uvicorn vcenter_event_assistant.main:create_app --factory --host 127.0.0.1 --port ${logHostsPort}`,
        cwd: repoRoot,
        url: `${logHostsBaseURL}/health`,
        reuseExistingServer: false,
        timeout: 120 * 1000,
      }],
})
