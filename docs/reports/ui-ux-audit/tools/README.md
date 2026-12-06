# 監査用スクリプト

製品のソースは import せず、`frontend/e2e/helpers.ts` のタブ操作だけを写して使っている。
Playwright と axe-core は製品の package.json に足さず、別の場所に入れて実行した。

```sh
# 1) 依存（任意の空ディレクトリで）
npm i playwright@1.65.1 @axe-core/playwright && npx playwright install chromium
# 2) フロントをビルドし、監査用サーバーを 2 台起動（メモリ DB。本番・実データには接続しない）
cd frontend && npm ci && npm run build && cd ..
VEA_DIAGNOSTICS_ENABLED=true VEA_SECRET_KEY=<使い捨ての鍵> DATABASE_URL=sqlite+aiosqlite:///:memory: SCHEDULER_ENABLED=false \
  MOCK_MODE=1 SCREENSHOT_E2E_SEED=1 VEA_BOOTSTRAP_ADMIN_USERNAME=audit-admin VEA_BOOTSTRAP_ADMIN_PASSWORD=audit-admin-password \
  uv run uvicorn vcenter_event_assistant.main:create_app --factory --host 127.0.0.1 --port 9411
DATABASE_URL=sqlite+aiosqlite:///:memory: SCHEDULER_ENABLED=false \
  VEA_BOOTSTRAP_ADMIN_USERNAME=audit-admin VEA_BOOTSTRAP_ADMIN_PASSWORD=audit-admin-password \
  uv run uvicorn vcenter_event_assistant.main:create_app --factory --host 127.0.0.1 --port 9412
# 3) 実行（スクリプトを依存のあるディレクトリに写し、出力先を AUDIT_OUT で指す）
export AUDIT_OUT=<リポジトリ>/docs/reports/ui-ux-audit
node sweep.mjs seed && node sweep.mjs empty && node states.mjs && node scenarios.mjs && node probe-test.mjs && node verify.mjs
python3 make_text_proposals.py && node proposals.mjs
# 4) レポートの生成（リポジトリのルートで）
python3 docs/reports/ui-ux-audit/tools/build_report.py
```

シードの時刻は「今」が基準なので、巡回は続けて実行する。
