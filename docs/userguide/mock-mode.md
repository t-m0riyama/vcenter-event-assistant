# モックモードの使い方（デモ・開発）

vCenter・メール（SMTP）・LLM・WEB 検索 API などの **外部サービスが無い環境**でも、画面と主要操作を試せるモードである。本番運用向けではない。

---

## 1. この文書の対象と読み方

| 目的 | まず読む節 |
|-------------|-----------|
| 画面の操作を確認する | [§2](#2-起動手順) → [§3](#3-画面で確認できること) |
| 取り込みやアラートの動きも見たい | [§4](#4-スケジューラの有無) → [§5](#5-何がモックされるか) |
| 本番設定との違いを知りたい | [§6](#6-注意事項) → [§7](#7-よくある質問と切り分け) |

実装・テスト・モジュール構成の詳細は開発者向けの [development.md（モックモード節）](../development/development.md#モックモードmock_mode1) を参照する。

---

## 2. 起動手順

前提: [利用開始ガイド](../operations/getting-started.md) どおりに `uv sync` 済みであること。フロントを Vite で開く場合は通常どおり別ターミナルで `npm run dev` も起動する。

### 2.1 `.env` に書く（推奨）

```bash
cp .env.example .env   # 未作成の場合
```

`.env` に次を設定する。

```bash
MOCK_MODE=1
DATABASE_URL=sqlite+aiosqlite:///./data/vea.dev.db

# ログイン用の初期 admin（ユーザーがいない DB のときだけ作られる）
VEA_BOOTSTRAP_ADMIN_USERNAME=admin
VEA_BOOTSTRAP_ADMIN_PASSWORD=demo-admin-password

# 任意: true なら合成イベント・メトリクス・インベントリを定期収集（false なら起動時シードのみ）
# SCHEDULER_ENABLED=true
```

本番用の `./data/vea.db` は触らない。デモ・開発は `vea.dev.db` を使う（[development.md](../development/development.md) の DB 使い分け）。

### 2.2 起動

**通常利用（ビルド済み UI を同一オリジンで）**

```bash
(cd frontend && npm run build)
uv run vcenter-event-assistant
```

ブラウザで `http://localhost:8000` を開き、上で設定した初期 admin でログインする（[ログインとロール](authentication.md)）。

**開発用途（Vite）**

```bash
# ターミナル 1
uv run vcenter-event-assistant

# ターミナル 2
cd frontend && npm run dev
```

ブラウザは Vite の URL（既定 `http://localhost:5173`）を開く。

### 2.3 シェルだけで一時指定する場合

```bash
MOCK_MODE=1 DATABASE_URL=sqlite+aiosqlite:///./data/vea.dev.db \
  VEA_BOOTSTRAP_ADMIN_USERNAME=admin VEA_BOOTSTRAP_ADMIN_PASSWORD=demo-admin-password \
  uv run vcenter-event-assistant
```

---

## 3. 画面で確認できること

起動に成功すると、ヘッダ付近に次のバナーが出る。

> モックモード: 外部サービス（vCenter / SMTP / LLM / WEB 検索）には接続しない

| 画面 | 期待できること |
|------|----------------|
| **設定 → vCenter** | デモ用 `mock-demo-vc` が登録済み。**接続テスト**は成功し、製品名に `(mock)` が付く |
| **概要 / イベント / グラフ** | シードされたイベント・ホスト／Datastore メトリクスが表示される |
| **タイムライン** | 定期収集後にデモの ESXi ホストで絞ると、[負荷の高い VM](timeline.md#負荷の高い-vm) とピーク時のグラフを確認できる。 |
| **グラフ・対象の詳細**（データストアの遅延） | 定期収集後に、デモのデータストア 2 つの「読み取りの遅延」「書き込みの遅延」（`datastore.latency.read_ms`・`datastore.latency.write_ms`）が出る。対象の詳細では「主なメトリクス」に、開いたデータストアの分だけが出る。1 つは低いまま、もう 1 つは 20 分のうち 5 分だけ高くなる |
| **グラフ**（VM の指標） | [常時の取得](plugins.md#63-vm-の性能値の常時の取得) を有効にすると、デモの VM 13 台の 4 つの指標が毎回出る。上限を 13 より小さくすると、対象を絞る動きと実行の履歴の `truncated` も確かめられる |
| **設定 → アラート** | 初回シードでデモ用のイベントスコア型（イベント種別ごとと対象ごと）と障害パターン型のルールが入る。対象ごとのルールの発火は、最初の判定の後に通知履歴に出る |
| **チャット** | API キーなしで固定の「（モック応答）」が返る。WEB 検索 ON でも外部 API は呼ばない |
| **ダイジェスト** | LLM 要約は固定のモック文が付く（キー不要） |

初回起動時にデモデータが自動投入される。同じ DB で再起動しても **二重投入はしない**（冪等）。

起動時のシードと定期収集には、デモホストの切断イベントが入る。起動時のシードでは、同じクラスタのデモホスト 2 台（`esxi-mock-01`・`esxi-mock-02`）が同じ時刻に 3 回ずつ切断する（定期収集で入る切断は `esxi-mock-01` だけ）。直近 1 時間を指定したタイムライン API の `highlights.detected_patterns` で、ホストごとの `host-conn-flapping`（ホストの切断の繰り返し）を確認でき、`highlights.detected_pattern_rows` では 2 台がクラスタで 1 つのまとまりになる（Issue #573）。
切断イベント（`vim.event.HostConnectionLostEvent`）はデモ用のイベントスコアルール（しきい値 40）に当たる。ホストごとの 3 件の切断はデモ用の障害パターンルール（`mock-demo-event-pattern`）でも発火する（通知はホストごとなので 2 件）。スケジューラを有効にすると、評価・配送のあと **通知履歴** にチャネル `mock` で表示される。

---

## 4. スケジューラの有無

| `SCHEDULER_ENABLED` | 挙動 |
|---------------------|------|
| `false`（または未使用で無効にした構成） | 起動時シードのみ。データは静的 |
| `true` | 通常どおり定期ジョブが動くが、収集は **合成データ**。時間とともにイベント／メトリクスが増える |

デモで「取り込み後の一覧更新」まで見せたいときは `SCHEDULER_ENABLED=true` を推奨する。手動取り込み（取り込み API／画面操作がある場合）もモック収集経路を通る。

---

シードには、クラスタ 1 つ、ホスト 2 台、VM 3 台、データストア 2 つ、ポートグループ 2 つと、HA で VM 1 台がホストを移った履歴が入る。`SCHEDULER_ENABLED=true` かつ `INVENTORY_SYNC_ENABLED=true` のとき、インベントリの定期ジョブも同じ構成を使い、30 分ごとに VM 1 台の移動を再現する。vCenter への接続は発生せず、関係の開閉は通常と同じ方法で DB に記録される。

## 5. 何がモックされるか

| 機能 | モック時の挙動 |
|------|----------------|
| vCenter 接続・イベント／メトリクス／インベントリ収集 | pyVmomi を使わず合成データを返す |
| アラートメール | SMTP せず、サーバログに件名などを出し **成功扱い**（通知履歴のチャネルは `mock`） |
| チャット / ダイジェスト LLM | 決定論的な固定テキスト。外部 LLM・Copilot CLI は呼ばない |
| タイムラインの **LLM で要約** | LLM が設定済みの扱いになるので、キーが無くても操作が出る。返すのは「（モック）」の付いた固定の文で、外部 LLM・Copilot CLI は呼ばない |
| WEB 検索（Tavily / Firecrawl） | 固定のデモ結果。実検索 API は呼ばない |
| LangSmith | トレーシング用コールバックを付けない |

`MOCK_MODE=1` のとき、実キーが `.env` にあっても上記のモック経路が優先される（検索プロバイダのキーがあってもモック検索になる）。WEB 調査自体を止めたい場合だけ `WEB_RESEARCH_ENABLED=false` を明示する。

---

## 6. 注意事項

- **本番・実 vCenter 接続用の設定と併用しない。** デモ用 DB（`vea.dev.db`）と `MOCK_MODE=1` の組み合わせを推奨する。
- モック応答やシードデータは説明用のダミーである。運用判断の根拠にしない。
- Playwright 用の `SCREENSHOT_E2E_SEED=1` とは別機能である。スクリーンショット用の最小シードであり、本モードの代替ではない。
- 認証は既定で有効である（上の手順で初期 admin を作る）。それでもモックモードはデモ用なので、ネットワークに公開しない（[getting-started.md のセキュリティ](../operations/getting-started.md#セキュリティ)）。

---

## 7. よくある質問と切り分け

### バナーが出ない

`MOCK_MODE=1` がプロセスに渡っているか確認する。`.env` 変更後はプロセスの再起動が必要である。`GET /api/config` の `mock_mode` が `true` かも確認できる。

### イベントやグラフが空

別の `DATABASE_URL`（空の DB）を見ていないか確認する。シードは vCenter 名 `mock-demo-vc` が無いときだけ投入される。

### 実 vCenter に切り替えたい

`MOCK_MODE` を外す（または `0` / `false`）にし、実ホストの接続情報と必要なら LLM / SMTP を設定して再起動する。デモ用 DB を使い続けるとデモ行が残るため、本番相当のデータと混ぜない方が安全である。

### メールが届かない

モックモードでは意図的に SMTP しない。送信内容はアプリログに出る。実メールの確認は `MOCK_MODE` をオフにし、`SMTP_HOST` と `ALERT_EMAIL_TO` を設定する。

---

## 8. 関連ドキュメント

| 読者 | ドキュメント |
|------|-------------|
| **利用者（本書）** | 本ファイル |
| **セットアップ・起動** | [getting-started.md](../operations/getting-started.md) |
| **開発者（実装・テスト）** | [development.md（モックモード節）](../development/development.md#モックモードmock_mode1) |
| **画面操作（モックでも UI は同じ）** | [chat.md](chat.md)、[digests.md](digests.md)、[alerts.md](alerts.md) |
