# vcenter-event-assistant

vCenter のイベント・状態・ログを集めて障害調査を助けるアプリ（FastAPI＋SQLAlchemy、React＋TypeScript）。

## どこを読むか

- バックエンドを変える・レビューする → [`docs/development/backend-internals.md`](docs/development/backend-internals.md) の「実装とレビューで確かめること」
- 画面を変える・レビューする → [`docs/development/frontend.md`](docs/development/frontend.md) の「実装とレビューで確かめること」
- 手元で CI の検査を流す、PostgreSQL のテストを足す → [`docs/development/development.md`](docs/development/development.md) の「CI のチェックを手元で実行」「PostgreSQL のテスト」（入口は `scripts/ci_local.py --list`）
- コレクタのプラグインを変える → [`docs/development/collector-plugin-authoring.md`](docs/development/collector-plugin-authoring.md)
- 進行中の作業の決定と PR の分け方 → `docs/plans/` の、着手の日付が付いた計画書
- 実装とレビューをサブエージェントに任せる → `.claude/agents/implementer.md`・`reviewer.md`（PR に固有の内容だけを依頼文に書く）

## このリポジトリの決まり

- Issue と PR は「Issue #254」「PR #256」と種類を付けて書く。
- 依存は `uv sync` と `npm ci` で入れた固定の版だけを使う。パッケージを足すのは利用者が決める（足すコマンドは `.claude/settings.json` で止めている）。
- 取り込みは `git merge origin/main`。作業を脇に置くときは一時のコミットにする。
- マージは利用者が行う。PR の作成と push の後は、CI と自動レビューの結果を読んでから「マージできる」と伝える。
