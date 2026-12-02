---
name: capture-ui-screenshots
description: >-
  UI スクリーンショット。docs/images（利用者ガイド・frontend.md）の再取得と、
  PR レビュー用（設定テーブルの編集行、横幅・折り返し・列の表示／非表示、操作ボタンの見え方）
  の分岐。前者は capture_ui_screenshots.py、後者は scripts/pr_screenshots/run.py。
---

# UI スクリーンショット取得

リポジトリルートで作業する。依頼がなければコミットしない。

## どちらを使うか

| 目的 | 道具 |
|------|------|
| `docs/images`・利用者ガイド・frontend.md の画面カタログ | 下の「ドキュメント用」手順（`capture_ui_screenshots.py`） |
| PR の説明に載せる編集 UI・レイアウト確認（リポジトリの `docs/images` は触らない） | [PR のレビュー用の画像](../../docs/development/development.md#pr-のレビュー用の画像)（`uv run python scripts/pr_screenshots/run.py`） |

設定一覧のインライン編集で幅・折り返し・列の出し分けを変えたときは、完了前に PR レビュー用を撮る。編集状態で保存／キャンセルが見える PNG を PR 説明に載せる。観点は [frontend.md の設定一覧のインライン編集](../../docs/development/frontend.md#設定一覧のインライン編集行全体の見え方) を参照する。

## ドキュメント用: いつ使うか

- `docs/images/*.png` を最新化する
- 利用者ガイド（`docs/userguide/`）や [docs/development/frontend.md](../../docs/development/frontend.md) に画面画像を載せる
- 新しいタブ・設定サブタブ・ログイン画面のキャプチャを追加する
- ログイン画面は未ログイン状態で撮る（`screenshots.spec.ts` 内の `storageState: { cookies: [], origins: [] }`）。資格情報は画像に入れない

## ドキュメント用: 手順

1. **新規画面があるとき**
   - [frontend/e2e/screenshots.spec.ts](../../frontend/e2e/screenshots.spec.ts) にステップを追加する（ビューポート **1280×720**、`fullPage: false`）。
   - メインタブ／設定サブタブの切替は `openMainTab` / `openSettingsSubTab` を使う（`.active` 確認と下線アニメ・フォーカスリングを落ち着かせてから撮る）。
   - 空画面を避けるデータが必要なら [src/vcenter_event_assistant/dev/screenshot_e2e_seed.py](../../src/vcenter_event_assistant/dev/screenshot_e2e_seed.py) を最小限拡張し、[tests/test_screenshot_e2e_seed.py](../../tests/test_screenshot_e2e_seed.py) を合わせる。
   - [docs/development/development.md](../../docs/development/development.md) の「出力ファイル」表を更新する。

2. **PNG を取得する（リポジトリへ書き込む）**
   - デモ用シード付きで取る（実環境のホスト名・アカウントを画像に残さない）:
     ```bash
     uv run scripts/capture_ui_screenshots.py --spawn-server
     ```
   - フロントを変えた直後は `--build` を付ける:
     ```bash
     uv run scripts/capture_ui_screenshots.py --spawn-server --build
     ```
   - 撮りたい画像だけを更新するときは `--only timeline-baseline,metrics-baseline` のように名前を渡す（ほかの画像は撮ったあと git で戻す）。
   - 詳細・既存サーバー向けの取得は [docs/development/development.md](../../docs/development/development.md) の「UI スクリーンショット」を参照する。

3. **ドキュメントへ埋め込む**
   - 利用者ガイドの該当見出し（多くは「画面別操作」）の直後に `![画面名](../images/....png)` を置く。
   - 開発者向けの画面カタログは [docs/development/frontend.md](../../docs/development/frontend.md)。

4. **検証**
   - 出力 PNG が **1280×720** であること。
   - Markdown の画像パスが `docs/images/` の実ファイルと一致すること。

## ドキュメント用: 注意

- `--spawn-server` のサーバはスケジューラを止めて動く（`SCHEDULER_ENABLED=false`）。ただし同じポートで動いているサーバがあれば、CI 以外ではそれをそのまま使う（シードもスケジューラの設定もそのサーバのまま）。定期ジョブが作るデータ（集計など）は、シードの中でジョブを 1 回流して作る（例: `screenshot_e2e_seed.py` の `run_rollup`）。
- `WRITE_DOC_SCREENSHOTS_TO_REPO=1` が付く経路（`capture_ui_screenshots.py` / `npm run screenshots*`）だけが `docs/images` を更新する。
- `npm run e2e` は `screenshots.spec.ts` を実行しない。
