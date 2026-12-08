# LLM による調査の要約と、確かめる順の提案

最終更新: 2026-12-08 改訂 5（計画のみ。コードは変更していない。Opus 5.5 の 2 回のレビューと、PR #585 の Codex の 3 回のレビューの指摘を反映）

## 進捗

| PR | 内容 | 状態 |
|---|---|---|
| A | 本書 | レビュー中 |
| B | 匿名化の拡張: 送る欄の許可リスト、欄の分類表、既存のチャットのゴールデン | 未着手 |
| C | 表とマイグレーション（生成した文と、プレビューの一時保存）、保存・一覧・削除の API、権限、上限、インシデントの削除との連動、チャットのタブ用の一覧 API | 未着手 |
| D | 生成: プレビューの一時保存と消費、LLM の呼び出し（トランザクションの外）、検証、監査、設定（既定は偽） | 未着手 |
| E | 画面（タイムライン）: インシデントの選択、生成の操作、プレビューの部品の汎用化、結果と根拠のリンク | 未着手 |
| G | 画面（チャットのタブ）: 保存した文の一覧 | 未着手 |
| F | 画面（インシデント）: 保存した文の表示、写す操作、既定を有効にする、利用者ガイド、変更履歴 | 未着手 |

対象は Issue #555（UXP-04）。障害調査の UX 改善レポート（[report.md](../reports/ux-troubleshooting/report.md) の UXP-04）の提案を、実装の前に計画にする。追跡は Issue #558、関連は Issue #557（UXP-06）と Issue #579（機能追加の提案の追跡）。Issue #579 は「登録しなかったもの」で、機能追加で増える情報を Issue #555 と Issue #557 の材料にすると定めている。

本書では、インシデントの写しと、タイムラインの手掛かりを合わせて **材料** と呼ぶ。LLM が書く 3 つの区画（期間内に起きたこと、疑う順と根拠、次に確かめること）を **生成した文** と呼ぶ。コードの場所は `src/vcenter_event_assistant/`（バックエンド）と `frontend/src/`（画面）から書く。行番号は、本書を書いた時点の main（ac3aac3c）のものである。

## Context

現在のタイムラインは、障害パターン、最初の兆候、構成変更、平常との差を自動で抽出し、「原因は判定していません」と示している。LLM を使うには、「この範囲をチャットで分析」でチャットへ移り、質問を入力する必要がある（レポートの UXP-04）。

インシデントの内容は、現在 LLM に一切渡していない。メモや写しに利用者名が入るためである（[利用者ガイド](../userguide/incidents.md) の 40 行目）。

Issue #555 の最新の決定（コメント、2026-12-08）は次のとおりである。本書はこの決定を変えない。

- 使えるのは operator 以上。viewer には操作を出さない。
- 既定で有効にする。
- 送る内容は、送信の前にプレビューで確認できる。
- 生成した文は、インシデントと一緒にサーバーに保存する（sessionStorage の案は取り消し）。
- 過去に生成した文は、チャットのタブから参照できる。
- 匿名化の仕組みを広げて対応できる項目は LLM に渡す。匿名化で対応できない情報は、原則として渡さない。

決定と両立しない点（件名と要約を送らないと報告書の下書きが作れない、など）は、選択肢と推す案を付けて 13 章に出す。

## 1. 前提（コードで確かめたこと）

### 1.1 チャットの経路と、そのプレビュー

- `POST /chat` は operator 以上（`api/routes/chat.py:110`）。LLM が未設定なら 503（`chat.py:117-124`）。
- `POST /chat/preview` は `settings.effective_chat_preview_enabled` が偽なら 404（`chat.py:173-181`）。この設定の既定は None で、本番では無効（`settings.py:220-225`、`:472-476`）。
- 本番のプレビューは匿名化を強制するが（`chat.py:189-191`）、実際の送信は設定のとおりに動く（`services/chat/chat_llm_payload.py:395`）。つまり、チャットでは見た内容と送る内容がずれうる。
- 画面のプレビューは任意の操作で、押さなくても送れる（`frontend/src/hooks/useChatPanelController.ts:443`）。

本書の生成のプレビューは、この設定から切り離す（4 章）。

### 1.2 匿名化の仕組み（`services/llm/llm_anonymization.py`）

- 識別子として扱うキーは 5 つだけ（`_COLLECT_KEYS`、17〜23 行）。`entity_name`（entity）、`entity_moid`（moid）、`user_name` と `username`（user）、`vcenter_label`（vcenter）。値が文字列のときだけ集められ（`_collect_pairs`、156〜165 行。リストの中の文字列は集めない）、同じ値は同じトークンになる（`token_for`、57〜73 行）。
- 本文の置換（`anonymize_plain_text`、181〜236 行）は、キーが `message` の文字列にだけ働く（`_anonymize_node`、239〜252 行）。置換するのは、IPv4（25〜31 行）、登録済みの原文（2 文字以上、206 行）、既知の形式の moid（38〜44 行）。
- それ以外の文字列は、識別子キーでなければ **変換されずにコピーされる**（252 行）。
- vCenter 名は、キーとは別に登録する。`load_all_vcenter_anonymization_strings` は `vcenters` の今の名前と接続先だけを集める（`services/vcenter_labels.py:66-75`）。
- 逆変換は `deanonymize_text`（112〜120 行）。

チャットの `anonymize_chat_for_llm`（289〜333 行）は、JSON 全体を通すが、タイムラインは別に扱う。メトリクスの表題のホスト名だけをトークン化し（313〜329 行）、タイムラインの残りは変換せずに載せる（325〜329 行）。

### 1.3 今回送る材料は、チャットの材料とは別物である

チャットのタイムラインは、ダイジェストから作る別のモデルである（`services/chat/chat_incident_timeline.py:33-71`、`services/chat/chat_context_timeline_entries.py:105-173`）。中身は種別名、件数、メトリクスの表題であり、本書の材料の根拠にはしない。

本書の材料は、次の 2 つから作る。

- タイムラインの応答 `IncidentTimelineViewResponse`（`api/schemas/incident_timeline_view.py:374-394`）と、その内部の型（132〜372 行）。組み立ては `services/incident_timeline_view.py`（2219 行）。
- インシデントの写しと状態（`db/models.py` の `Incident`、`IncidentEvent`、`IncidentAlert`、`IncidentEntry`、`IncidentDiagnosticRun`、`IncidentSnapshot`）。

タイムラインの要求（`IncidentTimelineViewRequest`、`incident_timeline_view.py:49-`）には、インシデントの ID がない。期間（`from`、`to`）、vCenter、対象の絞り込みだけである。

### 1.4 インシデントの権限と書き込み

- 一覧と詳細は viewer（`api/routes/incidents.py:145`、`:184`）。作成、編集、紐付け、メモは operator（`:190`、`:223`、`:239`、`:282-329`）。インシデントの削除と経過の削除は admin（`:234`、`:259`）。
- 書き込みは `LockedIncident`（`routes/incidents.py:117-135`）を使う。`lock_incident` は `UPDATE ... RETURNING` で行をロックし、確定まで持ち続ける（`services/incidents.py:205-215`）。この関数は revision を変えず、値を据え置く。
- 書き込みの依存関係 `_incident_write_session`（`routes/incidents.py:78-80`）は、リクエストの間ずっと 1 つのセッションを開く。LLM の呼び出しをこの形で行うと、トランザクションとロックを呼び出しの間ずっと持つ（4 章で避ける）。
- 認証の依存関係も、リクエストの間セッションを開いたままにする。`RequireOperator` が使う `get_current_principal` は `Depends(get_session)` でセッションを受け取り（`api/auth_deps.py:89-95`）、`get_session` はリクエストの終わりに確定する（`api/deps.py:20-37`）。何もしなければ、LLM の呼び出しの間もこのセッションは開いたままで、PostgreSQL ではトランザクションの途中のまま接続を持ち続ける。診断のプレビューは、処理の前に `await session.commit()` で確定させている（`api/routes/diagnostics.py:371`）。明示的にセッションを開くには `session_scope`（`db/session.py:130-150`）を使う。
- SQLite のエンジンは WAL を設定していない（`db/session.py:29-37`。`PRAGMA foreign_keys=ON` と `timeout` 30 秒だけ）。
- 経過には自動の記録がある。`kind="change"` は件名、重大度、担当、要約などの変更の前後の値をそのまま書く（`services/incidents.py:240-249`）。`kind="link"` は紐付けの説明を書く（`:422-442`。行の追加は 440〜442 行）。
- 監査: `auth/audit.py:22` の `audit(event, *, level, **fields)`。診断の `commit_audit`（`api/diagnostics_audit.py:10-19`）は、イベント名の前に `diagnostics.` を固定で付けるため、そのまま使わない。

### 1.5 保持期間

- インシデント: `incident_retention_days` の既定は 90（`settings.py:121-125`）。解決から経った分を `purge_old_incidents` が削除する（`services/ingestion.py:353-360`、0 は無効）。ガイドの「既定 90 日」と一致する（`docs/userguide/incidents.md:38`）。
- イベントと通知の行: `event_retention_days` の既定は 7（`settings.py:91-93`）。写しは行の保持と独立に残る（`incidents.md:28`）。
- 写しを外すと（紐付けを外す）、その写しは削除される（`docs/userguide/incidents.md:28`）。
- 取り込みの間隔: イベントは既定 120 秒ごと、メトリクスは既定 300 秒ごと（`settings.py:54-55`）。取り込まれる行の `occurred_at` は取り込みの時刻より前であり、コレクタが止まっていた後は、さらに古い時刻の行がまとめて入る。

#### 1.5.1 タイムラインの API の制約

- 要求の `vcenter_id` は 1 つか、指定なし（全 vCenter）だけ（`api/schemas/incident_timeline_view.py:56`）。
- 期間は 90 日まで。超えると検証で弾かれる（`normalize_time_span`、`:31-46`。`:100-105` で呼ぶ）。
- 組み立ての関数は `build_incident_timeline_view(session, body, owner_key=...)`（`services/incident_timeline_view.py:831`）。集計の枠（全体と利用者ごとの同時実行数）を取り、空きが無ければ 503 を返す（`:815-828`）。
- 警報の手掛かり（`IncidentTimelineAlarmClues`）は、要求に `alarm_interval_id` が要る（`api/schemas/incident_timeline_view.py:397-406`）。

### 1.6 フロントの現状

- `GET /config` は、LLM の設定の有無も機能の有効・無効も返さない（`api/routes/config.py:25-39`）。フロントは、機能の有無を知る手段を持たない。
- チャットのタブの表示は `hasRole('operator')` で出し分けている（`frontend/src/App.tsx:111`）。
- 送信前のプレビューの部品 `ChatPromptPreviewModal` は、引数が `ChatPreviewResponse` で、チャット専用である（`frontend/src/panels/chat/ChatPromptPreviewModal.tsx:30-35`）。
- 画面の書き込みの規則（`docs/development/frontend.md:182-199`）: 一度送ると取り消せない要求には、二重送信の防止と、応答が不確かなときの扱いを決める。何も変えない POST は `apiQuery`、変更の要求は `apiPost`。一覧は `useListLoad` と `ListState`（`frontend.md:172`）。

### 1.7 LLM の呼び出し

- LLM の種類は `openai_compatible`、`gemini`、`copilot_cli`（`settings.py:11`）。
- 用途の種類は `digest` と `chat`。定義は `services/llm/llm_profile.py:10` と `services/llm/llm_factory.py:13` の 2 か所にある。実行の種類は `period_chat` と `digest`（`services/llm/llm_tracing.py:14`）。
- 時間切れ: `llm_chat_timeout_seconds` の既定は None で（`settings.py:838`）、未設定ならダイジェストの `llm_digest_timeout_seconds`（既定 60 秒、`settings.py:832`）に落ちる（`services/llm/llm_profile.py:103-107`）。実際の値は `resolve_llm_profile(settings, purpose="chat").timeout_seconds` で得る。
- `with_structured_output` を使う箇所はない。`bind_tools` は WEB 検索だけ（`services/chat/chat_web_search.py:165`）。
- copilot_cli は LangChain の ChatModel を使わず、1 本の文字列のプロンプトで呼ぶ（`services/llm/llm_factory.py:40-44`、`services/llm/copilot_cli_llm.py`）。
- モック（`mocks/mock_llm.py:75-77`）は固定の文を返す。モックのモードと E2E では、JSON を期待する検証で必ず捨てられる。

## 2. 匿名化の調査（送る欄の許可リスト）

### 2.1 方式

JSON 全体に匿名化をかけて送る方式は採らない。1.2 のとおり、変換されるのは `message` と 5 つの識別子キーだけで、それ以外の文字列は素通りするためである。

代わりに、材料を組み立てる関数が、送る欄を **許可リスト** で選んで送信用の構造を作る。許可していない欄は、構造に入れない。欄ごとの区分は次の 4 つ。

| 区分 | 扱い | 例 |
|---|---|---|
| 識別子（I） | 完全一致でトークン化する。その値は置換の辞書に登録する | 対象名、moid、vCenter 名、ホスト名 |
| 本文（B） | IPv4 と、登録済みの名前と、既知の形式の moid だけを置換する。登録していない固有名は残る | イベントの本文（送るかどうかは 13 章） |
| そのまま（P） | 列挙、数値、時刻、組み込みの定数だけ | 種別、重大度、件数、時刻 |
| 送らない（N） | 欄ごと入れない。ただし送らない欄の識別子も置換の辞書には登録する | 件名、要約、経過のメモ、人名、診断の結果 |

置換の辞書の登録は、送る欄と送らない欄の両方から集める。送らない欄の名前が本文に現れたとき、置換されないまま送られるのを防ぐためである（レビューの指摘 4）。

### 2.2 インシデントの写しの欄ごと

| モデルと欄 | 区分 | 理由 |
|---|---|---|
| `Incident.status`、`level`、`started_at`、`resolved_at` | P | 要約の骨組み |
| `Incident.title`（件名） | N | 利用者が書いた自由記述。登録した名前だけの置換では固有名を消せない（13 章） |
| `Incident.summary`（原因や対応の要約） | N | 同上 |
| `Incident.assignee`、`created_by`、`updated_by`、`revision`、`updated_at`、`created_at`、`id` | N | 人名と内部の値。`id` は送らず、材料の中では短い ID を使う |
| `IncidentEvent.event_type`、`severity`、`notable_score`、`occurred_at`、`entity_type` | P | 列挙と時刻 |
| `IncidentEvent.entity_name`、`entity_moid`、`vcenter_name` | I | 登録して置換。`vcenter_name` は写しの値そのものを登録する（2.4） |
| `IncidentEvent.message`（vCenter の本文） | 13 章の判断 | 既定は N（13 章の 13.5） |
| `IncidentEvent.user_name`、`user_comment`、`added_by`、`added_at`、`id`、`event_id`、`vcenter_id`、`collector_id`、`vmware_key` | N | 人名と内部の ID。`id` は根拠の参照（5.3）に使うが送らない |
| `IncidentAlert.alert_level`、`state`、`rule_type`、`occurred_at` | P | 列挙と時刻 |
| `IncidentAlert.rule_name`（利用者が付けた名前） | N | 任意の名前 |
| `IncidentAlert.entity_name`、`entity_moid`、`vcenter_name` | I | 同上 |
| `IncidentAlert.context_key`（内部のキー。`services/alerting/alert_eval_event_pattern.py:101` で作る） | N | 内部の値 |
| `IncidentAlert.added_by`、`added_at`、`id`、`alert_history_id`、`rule_id`、`vcenter_id` | N | 人名と内部の ID。`id` は根拠の参照（5.3）に使うが送らない |
| `IncidentEntry.body`、`author`、`deleted_by`、`kind="change"` と `"link"` の本文 | N | 自由記述と人名。`change` の本文には件名と担当の前後の値が入る。状態の変化は、構造の欄（`status` など）から作る |
| `IncidentDiagnosticRun`（全欄） | N | `command_line`、`params`、`stdout`、`stderr` は機器の出力と任意のテキスト。`host_name`、`ssh_host` は識別子に当たるが、本書の v1 では送らない。`run_by`、`ssh_username` は人名 |
| `IncidentSnapshot`（紐付けたスナップショットの結果） | N | v1 では送らない。結果の中身は未確認（14 章） |

### 2.3 タイムラインの手掛かり（`IncidentTimelineViewResponse`）の欄ごと

`api/schemas/incident_timeline_view.py` の型による。欄は一つずつ分類し、分類表はテストで全欄を確かめる（9 章）。

| 型と欄 | 区分 | 理由 |
|---|---|---|
| 応答の `from_utc`、`to_utc`、`anchor_utc`、`bucket_seconds`、`total_items`、`truncated`、`omitted_sources` | P | 期間と件数 |
| `overview[]`（`IncidentTimelineOverviewBucket`）の全欄 | P | 件数と時刻 |
| `items[]`（`IncidentTimelineViewItem`）の `id` | N（送るときは材料の ID に置き換える） | 内部の値。`ref.event_id`、`ref.log_id` も N |
| `items[].title` | N（送るときは種別と件数から作る） | 通知の表題は `alert_title(row.rule_name, ...)`（`services/incident_timeline_view.py:1728`）、ログの表題は `f"{row.host} {row.log_kind}"`（`:2143`）で、ルール名とホスト名が入る |
| `items[].detail` | 13 章の判断 | イベントとログの本文（`:1550`、`:2178`）。本文と同じ扱い |
| `items[].kind`、`timestamp_utc`、`end_utc`、`level`、`entity_type`、`score`、`count`、`config_change_kind` | P | 列挙、時刻、数値 |
| `items[].entity_name`、`vcenter_name` | I | 登録して置換 |
| `items[].vcenter_id` | N | 内部の ID |
| `items[].ref.event_type`、`alert_rule_type`、`alert_state`、閾値と峰の値（`threshold_pct`、`peak_value`、`peak_at_utc`、`sample_count`、`continues_*`） | P | 種別、数値、時刻 |
| `items[].ref.metric_key` | 組み込みのキーは P、それ以外は N | 組み込みのキーは `host.cpu.usage_pct` などの定数。コレクタのプラグインが足すキーは任意の文字列になりうるため、組み込みのキーの一覧に無いものは送らない |
| `items[].ref.entity_moid` | I | 登録して置換 |
| `items[].ref.alert_rule_name` | N | 利用者が付けた名前 |
| `items[].ref.alert_history_id`、`alert_rule_id` | N | 内部の ID |
| `highlights.first_signal` | `items[]` と同じ | 型が `IncidentTimelineViewItem` |
| `highlights.top_entities[]`（`IncidentTimelineTopEntity`） | `entity_name`、`entity_moid`、`vcenter_name` は I。`entity_type`、`item_count`、`first_seen_utc` は P | 出来事の多い対象 |
| `highlights.new_event_types[]`、`unusual_event_types[]` | `event_type`、`count`、`max_score`、`band`、時刻は P。`vcenter_name` は I | 種別名と数値 |
| `highlights.new_log_patterns[]`（`IncidentTimelineNewLogPattern`） | `vcenter_name`、`hosts` は I（`hosts` は文字列の配列で、要素ごとに登録する）。`template` は N（ログの本文から作られる）。`pattern_key` は N。`log_kind`、件数、時刻は P | ログの型 |
| `highlights.log_patterns_warming_up[]` | `vcenter_name`、`host` は I。`source_id` は N | ログの型の準備中の一覧 |
| `highlights.detected_patterns[]`（`IncidentTimelineDetectedPattern`） | `pattern_id`、`level`、`first_utc`、`last_utc`、`event_count`、`subject`、`entity_type` は P。`title` と `description` は P（組み込みの 8 件すべてが文字列の定数。`services/event_patterns/definitions.py:46-` の `BUILTIN_PATTERNS`）。`vcenter_name`、`entity_name`、`entity_moid` は I。`event_ids` は N。`device_id` は N（`services/event_patterns/detection.py:44-47` で本文から取り出した装置 ID） | 組み込みの定数は送ってよい |
| `highlights.config_changes[]`（`IncidentTimelineConfigChange`） | `kind`、時刻、`event_types`、`event_count`、`diffs_total`、`diffs_first_success_at`、`diffs_multiple_targets` は P。`label` は P（`CONFIG_CHANGE_LABELS[self.kind]` の定数、`services/incident_timeline_view.py:1199`）。`vcenter_name`、`entity_name`、`entity_moid` は I。`user_names` は N（人名の配列）。`event_ids` は N。`diffs` は N（`IncidentTimelineConfigDiff` の `old_value`、`new_value` は任意の値。`element`、`attribute` も v1 では N） | 変更の値は固有名を含みうる |
| `highlights.unusual_metrics[]`（`IncidentTimelineUnusualMetric`） | `entity_name`、`entity_moid`、`vcenter_name` は I。`value`、`direction`、`band`、時刻は P。`metric_key` は `items[].ref.metric_key` と同じ扱い。`vcenter_id` は N | 平常との差。チャットの仕組み（313〜329 行）は使わない |
| `highlights.unusual_log_hosts[]`（`IncidentTimelineUnusualLogHost`） | `host`、`vcenter_name` は I。`error_count`、`band`、時刻は P | 平常より多いホスト |
| `highlights.baseline_status`、`baseline_weeks`、`unusual_metrics_omitted`、`detected_patterns_total`、`config_changes_total`、`config_change_counts`、`config_changes_truncated`、`new_log_patterns_total`、`new_log_patterns_out_of_retention`、`log_patterns_backfill_pending`、`log_patterns_warming_up_total`、`unusual_*_total` | P | 状態、件数、真偽 |
| `highlights.omitted_patterns` | P | 省いた障害パターンの ID（組み込みの定数）。実装の最初に値を確かめ、定数でなければ N にする |
| 各型の `vcenter_id` | N | 内部の ID |
| 警報の手掛かり（`IncidentTimelineAlarmClues`） | v1 の材料に含めない（3.2）。含めるときの区分: `alarm_name` は N（vCenter の利用者が付けた名前）。`entity_moid`、`entity_name` は I。`from_utc`、`to_utc`、`anchor_utc`、`entity_type`、`config_changes_total` は P。`alarm_interval_id`、`vcenter_id` は N。内側の `first_signal`、`new_event_types`、`config_changes` は上の区分に従う | 要求に `alarm_interval_id` が要り（1.5.1）、どの区間を選ぶかの規則が無いため |

原因 VM（案 4）と影響範囲は、`GET /inventory/top-vms`（`api/routes/inventory.py:71`）と `GET /inventory/impact`（`inventory.py:36-40`）の応答を材料にするかどうかを、まだ読んでいない（14 章）。材料にする前に、同じ形の欄の表を作る。

### 2.4 登録の範囲と、vCenter 名の変更

- 置換の辞書には、送る欄と送らない欄の識別子を両方登録する（2.1）。
- 写しの `vcenter_name` は、紐付けた時点の名前のまま残る。`load_all_vcenter_anonymization_strings` は今の名前だけを集める（`services/vcenter_labels.py:66-75`）。このため、名前を変えた vCenter の古い名前は登録されない。対策として、写しの `vcenter_name` の値を必ず登録する。テストで、名前を変えた後の写しが置換されることを確かめる（9 章）。
- 登録する対象は、材料に入る識別子と、紐付けた行の識別子、vCenter の今の名前と古い名前に限る。DB にあるすべての対象名の登録は、この計画では扱わない（13 章の 13.5）。
- 2 文字未満の名前は置換しない（206 行）。短い名前が本文の別の語に当たるのを避けるための既存の仕様で、そのまま引き継ぐ。このため、短い対象名は置換されずに残りうる。

### 2.5 チャットの経路から分かること（判断材料）

- チャットは、ダイジェストの `message` を送っている（`services/digest/digest_context.py:54-63`）。本文の固有名は、登録されている範囲で置換される。つまり、本文を送ること自体は、既存のチャットで既に行っている。
- 本書のインシデントの材料で本文を送るかどうかは、既存の方針と揃えるか、より厳しくするかを利用者が決める（13 章の 13.5）。

## 3. 生成とインシデントの結び付き

### 3.1 生成はインシデントに紐付けて行う

- 生成の API は `/incidents/{id}/llm-texts` の下に置く。保存先がインシデントであるため。
- タイムラインの画面から生成する場合、画面は先にインシデントを選ぶ（一覧から選ぶ）。インシデントを選ばないと、生成の操作は無効になり、「インシデントを選ぶと生成できます」と出す。
- 紐付かない生成は、v1 では作らない（13 章の 13.7 で、保存しない形の API を足すかを決める）。

### 3.2 期間と対象の規則

- 期間の始まり: `started_at`。無ければ、紐付けたイベントと通知の最も早い `occurred_at`。どちらも無ければ、生成を拒否する（409、「期間を決められません」）。
- 期間の終わり: `resolved_at`。解決していなければ、プレビューの時刻（`now`）。期間はプレビューの時点で決まり、プレビューの一時保存（4.1）に入る。生成の要求は期間を送らない。
- 期間の幅: タイムラインの API は 90 日までしか受け付けない（1.5.1）。幅が 90 日を超えるときは、終わりから 90 日に切る。切ったことと、切った後の期間をプレビューに出す（13 章の 13.8）。
- vCenter: 紐付けた行（写し）の vCenter ごとに、`vcenter_id` を指定してタイムラインを組み立てる（1 回の要求では複数の vCenter を指定できないため。1.5.1）。結果はまとめずに、vCenter ごとの区画として送る構造に入れる。vCenter の数は 3 までとし、超えたら写しの件数の多い順に 3 つを選び、選ばなかった vCenter をプレビューに出す（13 章の 13.8）。紐付けた行が無ければ、vCenter を指定せずに組み立てる。
- 対象（entity）の絞り込み: 既定では掛けない（全対象）。材料の件数の上限（13 章の 13.9）で切る。対象を紐付いたものに限るかは 13 章の 13.8 で決める。
- 古いインシデント: イベントの行の保持は既定 7 日である（1.5）。それより古い期間では、タイムラインの手掛かりはほぼ空になり、材料はインシデントの写し（2.2）が中心になる。この場合も生成はするが、プレビューに「イベントの行が保持期間を過ぎているため、写しだけで作ります」と出す。
- 警報の手掛かり（`IncidentTimelineAlarmClues`）は、v1 の材料に含めない。要求に `alarm_interval_id` が要り（1.5.1）、インシデントからどの区間を選ぶかの規則が無いため。
- 手掛かりの窓は、上の期間と同じ。タイムラインの画面の現在の絞り込みは、生成には使わない。画面は、期間と vCenter を表示して、利用者が確かめられるようにする。

## 4. 生成の流れ（プレビューの一時保存、トランザクションとロック）

### 4.0 プレビューと送信を一致させる方法（推す案と、検討した案）

決定の「送る前にプレビューで確認できる」を満たすには、プレビューで見た内容と、実際に送る内容が一致しなければならない。

- **推す案: プレビューで組んだ送信用の構造を、サーバーに一時保存し、生成ではそれをそのまま送る。** 生成の要求は、一時保存の ID とハッシュだけを送る。サーバーは材料を組み直さない。
  - 一致が構造で保証される。組み直さないので、取り込みの遅れ、保持期間の削除、インシデントの編集の影響を受けない。
  - 生成のときにタイムラインを組み立て直さないため、集計の枠（`services/incident_timeline_view.py:815-828`）を二度取らず、混雑の 503 を生成の段階で起こさない。
  - 一時保存は 1 回だけ使える（消費する）。同じプレビューでの二重送信を、サーバーの側でも止められる（`docs/development/frontend.md:187`）。
  - 複数のワーカーで動かすため、一時保存はプロセスのメモリではなく DB の行にする（5.1.1）。
- **検討した案: 期間の終わりを「プレビューの時刻 − 取り込みの遅れの余裕」に丸め、生成のときに材料を組み直してハッシュを照合する。** 採らない。
  - 取り込みの遅れには上限が無い。間隔の既定はイベント 120 秒、メトリクス 300 秒だが（`settings.py:54-55`）、コレクタが止まっていた後は、さらに古い時刻の行がまとめて入る（1.5）。余裕をどう取っても一致は保証されず、未解決のインシデント（主な使い方）でハッシュの食い違いの 409 が繰り返されうる。
  - 生成のたびにタイムラインを組み直すため、集計の枠を二度取る。
  - 期間の終わりが「今」より前にずれ、障害の最中の直近の出来事が材料から落ちる。

### 4.1 プレビュー

`POST /incidents/{id}/llm-texts/preview`（operator）。本文は `kind`。

1. 確かめる順: 機能が無効なら 404。LLM が未設定なら 503（`chat.py:117-124` と同じ形）。匿名化が無効なら 409（強制して送ることはしない）。
2. 認証の依存関係のセッションを、処理の前に確定させる（1.4。`api/routes/diagnostics.py:371` と同じ）。
3. 読み取りの短いセッション（`session_scope`）で、インシデントの写しを読む。期間と vCenter を決め（3.2）、vCenter ごとに `build_incident_timeline_view`（`services/incident_timeline_view.py:831`）を呼ぶ。ルートの処理は使わない。
4. 2 章の許可リストで送る構造を組み、匿名化し、件数の上限で切り、トークン数を見積もる。切り詰めはプレビューの中で行う。
5. 送信用の構造を正規化した JSON（キーを並べ、行の並びは時刻と ID で決める）の SHA-256 を `input_sha256` とする。
6. 書き込みの短いセッションで、一時保存の行（5.1.1）を作る。送信用の構造、対応表（トークン → 原文）、`kind`、期間、`input_sha256`、作った利用者、有効期限を入れる。同じ利用者・同じインシデントの古い一時保存は、一意の制約での `ON CONFLICT DO UPDATE` で置き換える（新しい `preview_id` になる）。あわせて、全利用者の期限切れの一時保存を消す（5.1.1）。
7. 応答: `preview_id`、送る構造（匿名化後）、送らなかった欄の一覧（区分 N、欄の名前だけ）、`input_sha256`、期間（90 日で切ったかどうかを含む）、選ばなかった vCenter、写しだけで作るかどうか（3.2）、見積もりトークン数、有効期限。元の名前との対応を応答に含めるかは 13 章の 13.12 で決める。

プレビューは `chat_preview_enabled` から切り離す。本書の機能の有効（7 章）だけで決まる。本番で匿名化を強制する（`chat.py:189-191`）ことは真似しない。

プレビューは外部へ送らない。一時保存の行を作るが、利用者には見えず、送り直しても同じ利用者・同じインシデントの古い行を置き換えるだけで、二重の登録にならない。このため、フロントは問い合わせとして `apiQuery` で呼ぶ（`frontend.md:197`）。

### 4.2 生成

`POST /incidents/{id}/llm-texts`（operator）。本文は `preview_id` と `input_sha256`。

1. **確かめる**: 4.1 の 1 と同じ順で、404、503、409 を返す。認証の依存関係のセッションを確定させる（4.1 の 2）。
2. **消費（書き込みの短いセッション）**: 一時保存の行を、`id`、インシデント、作った利用者、有効期限内であること、`input_sha256` の一致を条件に、`DELETE ... RETURNING` で取り出す。取り出せなければ 409（`preview_expired`。「プレビューをやり直してください」）。同じセッションで、全利用者の期限切れの一時保存を消す（5.1.1。409 のときも消す）。件数の上限（5.2）を確かめる。このセッションはここで閉じる。
3. **LLM の呼び出し（トランザクションもロックも持たない）**: 取り出した送信用の構造をそのまま送る。タイムアウトは 8 章。応答は 6 章の検証を通し、取り出した対応表で戻す。戻した後の文は、この段階では保存しない。
4. **書き込み（短いセッション）**: `lock_incident` で存在の確認とロックを取る（`services/incidents.py:205-215`）。revision は変えない。行が無ければ（生成の間に削除された）404 を返し、何も保存しない。件数の上限を再度確かめる。`incident_llm_texts` の行を 1 つ追加し、コミットする。
5. **監査**: コミットの後に `audit()` で記録する（8 章）。

注意点:

- 生成の route には、書き込みの依存関係（`WriteSession`、`routes/incidents.py:78-84`）を付けない。付けると、LLM の呼び出しの間ずっとトランザクションとロックを持つ。読み取りと書き込みは `session_scope`（`db/session.py:130-150`）で明示的に開き、すぐ閉じる。
- 一時保存は 2 で消費するため、LLM の呼び出しや検証が失敗したら、プレビューからやり直す。これは、送った後の失敗ではプレビューを消して取り直させる規則（`frontend.md:188`）と一致する。
- 3 の間にインシデントが編集されても、生成は失敗しない。送るのはプレビューで確かめた構造である。
- 生成は `updated_at` と `revision` を更新しない。更新すると、編集中の利用者が 409 になり（`routes/incidents.py:117-135`）、一覧の並び（最終更新の新しい順）も変わるため。生成は内容を変えない操作として扱う。
- 生成の要求は外部へ送るため、フロントは `apiPost` で送る（`frontend.md:182-199`）。送信中は二重送信を止める。応答が不確かなとき（通信の切断、時間切れ）は、同じ画面から再送させず、一覧を読み直して、送った時刻より後の同じ種類の行を探す（時計のずれを見込む。`frontend.md:189`）。
- 画面の時間切れは、LLM の実際の時間切れ（`resolve_llm_profile(...).timeout_seconds`。1.7）に 60 秒を足した値にする。値は `GET /config` で受け取る（7.1）。リバースプロキシの時間切れは確かめていない（14 章）。

## 5. 表・API・マイグレーション

### 5.1 表 `incident_llm_texts`

1 回の生成につき 1 行。上書きしない。

| 列 | 型と制約 | 内容 |
|---|---|---|
| `id` | 整数、自動採番（`sqlite_autoincrement`） | 主キー |
| `incident_id` | UUID、外部キー、`ON DELETE CASCADE`、索引 | 元のインシデント |
| `kind` | 文字列、検査制約（`investigation_summary`、`incident_summary_draft`、`report_draft`） | 種類 |
| `body` | JSON（区画ごとに分けて保持する） | 戻した後の本文 |
| `period_from`、`period_to` | 日時（タイムゾーン付き） | 固定した期間 |
| `evidence` | JSON | 根拠の一覧（5.3） |
| `provider`、`model` | 文字列 | 使った呼び出し方と、モデル |
| `input_sha256` | 文字列（64 字） | 送った構造のハッシュ |
| `input_summary` | JSON | 欄の区分ごとの件数（本文は残さない） |
| `estimated_input_tokens`、`output_chars` | 整数 | 費用の目安（8 章） |
| `generated_by` | 文字列（256） | `incident_actor_name` の形式（`routes/incidents.py:98-106`） |
| `generated_at` | 日時（タイムゾーン付き） | 生成日時 |

- 索引: `(incident_id, generated_at)`、`generated_at`（チャットのタブの一覧）。
- 「インシデントに紐付かない調査の要約」は保存しない。`investigation_summary` は、インシデントの期間で生成したものに限る。

### 5.1.1 表 `incident_llm_previews`（プレビューの一時保存）

4.0 の推す案のための表。利用者とインシデントの組ごとに最大 1 行（最新のプレビュー）。生成で消費し（4.2 の 2）、残った行は有効期限で消す。

| 列 | 型と制約 | 内容 |
|---|---|---|
| `id` | UUID、主キー | `preview_id` |
| `incident_id` | UUID、外部キー、`ON DELETE CASCADE`、索引 | 元のインシデント |
| `owner_key` | 文字列。`(owner_key, incident_id)` で一意の制約 | 作った利用者。`principal_owner_key`（`api/auth_deps.py:57-63`）の値。認証が無効のときは `user_id` が None なので（`:68`）、ユーザー ID ではなくこの値を使う。消費できるのは同じ値の利用者だけ |
| `kind` | 文字列（5.1 と同じ検査制約） | 種類 |
| `period_from`、`period_to` | 日時（タイムゾーン付き） | 決めた期間 |
| `payload` | JSON | 送信用の構造（匿名化後） |
| `reverse_map` | JSON | 対応表（トークン → 原文）。生成で戻すために使う |
| `refs` | JSON | 材料の短い ID と、根拠の参照・`label`（5.3）の対応 |
| `input_sha256` | 文字列（64 字） | `payload` のハッシュ |
| `created_at`、`expires_at` | 日時（タイムゾーン付き） | 有効期限は作ってから 15 分 |

- 同じ利用者・同じインシデントの行は 1 つだけにする。`(owner_key, incident_id)` に一意の制約を付け、作るときは `INSERT ... ON CONFLICT (owner_key, incident_id) DO UPDATE` で置き換える（推す案）。
  - 置き換えでは、`id` を新しい UUID にし、`kind`、期間、`payload`、`reverse_map`、`refs`、`input_sha256`、`created_at`、`expires_at` をすべて新しい値にする。`id` が変わるため、置き換えた古い `preview_id` は、生成の消費の条件（4.2 の 2）に当たらず、409 になる。この表の `id` を参照する外部キーは無いので、主キーを書き換えてよい。
  - 書き方は、既存の upsert と同じく、方言で `sqlalchemy.dialects.postgresql.insert` と `sqlalchemy.dialects.sqlite.insert` を切り替える（`api/routes/alerts.py:182-195`、`services/ingestion.py:50-64`）。SQLite と PostgreSQL のどちらも、一意の制約での `ON CONFLICT DO UPDATE` を 1 文で原子的に行う。並行の 2 つの要求は、PostgreSQL では一意の索引で、SQLite ではデータベースの書き込みのロックで直列になり、後の要求が前の行を置き換える。
  - 並行に、古い `preview_id` の消費（4.2 の 2）と置き換えが走った場合: 消費が先なら、行は消えてから新しい行が入る。置き換えが先なら、消費は 409 になる。どちらでも 1 つのプレビューが 2 回使われることは無い。
  - 検討した案（採らない）: 削除と挿入の前に `lock_incident`（`services/incidents.py:205-215`）でインシデントの行をロックする。直列にはなるが、プレビューのたびにインシデントの行のロックを取り、編集（`LockedIncident`）と待ち合う。また、「古い行を消して入れる」手順をロックの中で正しく書く前提に頼り、制約で保証されない。
- 「有効期限」と「物理的な削除」は分けて扱う。
  - 有効期限（使えなくなる時刻）: `expires_at`（作ってから 15 分）。期限を過ぎた行は、生成で消費できない（4.2 の 2）。
  - 物理的な削除（行が DB から消える時刻）: 次の 2 つを併用し、上限を「有効期限から 1 分、ただしアプリが動いている間」とする。
- 削除の仕組み（推す案）:
  1. 専用のジョブ `purge_llm_previews` を、60 秒ごとに回す（`expires_at <= now` の行を消す）。既存の保持期間の削除のジョブ（`purge_retention`）は、`purge_interval_hours`（既定 6 時間、`settings.py:86-90`）ごとにしか回らないため（`jobs/scheduler.py:471-478`）、そこには入れない。登録は `setup_scheduler`（`jobs/scheduler.py:395-`）で、既存の間隔のジョブと同じく `_job_options_for_interval`（`:95-99`）を使う。起動直後に 1 回回す（`next_run_time` を起動時にする）。
  2. プレビューを作るとき（4.1 の 6）と、生成で消費するとき（4.2 の 2）に、同じ短いセッションで、全利用者の期限切れの行を消す。`scheduler_enabled` が偽のときは `setup_scheduler` 自体が呼ばれず（`main.py:197`）、ジョブが動かないため、その構成でも次の要求で消えるようにする。
- 検討した案（採らない）:
  - 既存の `purge_retention` に入れるだけ: 期限切れの後も最長 6 時間（設定によってはさらに長く）原文が残る。
  - 期限切れの行の `reverse_map` だけを先に空にする: 結局は短い間隔で回す仕組みが要り、行ごと消すのと手間が変わらない。行を残す理由も無い。
- 残る限界: アプリが止まっている間は、どの仕組みも動かないため、期限切れの行が残る。次に起動したときのジョブの最初の実行で消える。`scheduler_enabled` が偽の構成では、次のプレビューか生成の要求まで残る。
- `reverse_map` には原文が入る。原文はインシデントとタイムラインの内容と同じで、行は上の上限で消える。対応表を残さない方針（12 章）の例外は、この一時保存の間だけである。生成した文の表（5.1）には対応表を入れない。

### 5.2 API

| メソッド | パス | 権限 | 内容 |
|---|---|---|---|
| POST | `/incidents/{id}/llm-texts/preview` | operator | プレビュー（4.1）。一時保存の行を作る。生成した文は保存しない。画面は `apiQuery` で呼ぶ（4.1） |
| POST | `/incidents/{id}/llm-texts` | operator | 一時保存を消費して生成し、保存する（4.2）。`apiPost` で呼ぶ |
| GET | `/incidents/{id}/llm-texts` | viewer | 一覧（新しい順、上限つき） |
| GET | `/incidents/{id}/llm-texts/{text_id}` | viewer | 1 件 |
| DELETE | `/incidents/{id}/llm-texts/{text_id}` | admin | 1 件の削除。作るかどうかは 13 章の 13.13 で決める（推す案は作る）。作る場合は監査に記録する |
| GET | `/incident-llm-texts` | operator | チャットのタブの一覧。インシデントをまたぐ。ページ送り（カーソル）、新しい順、インシデントの件名と状態を含む |

- 1 インシデントあたりの上限は 200 件（13 章の 13.9 で値を決める）。超えると 409 を返す。
- 個別の一覧は viewer が見られる（13.2）。チャットのタブの一覧は operator 以上（タブの権限）。
- 「写す」操作は API を増やさない。画面で、インシデントの要約か経過の入力欄へ文を入れ、利用者が既存の保存 API で保存する。

### 5.3 根拠の参照と紐付けの解除

LLM の出力の根拠は、材料の短い ID（`E1`、`A2` など、リクエストごとに振る）で指す。保存するときに、次の形に変換する。

```json
{"ref": {"kind": "incident_event", "id": 123}, "label": "2026-12-08 10:12 通知の発火（ホスト名は登録済みのもの）", "occurred_at_utc": "..."}
```

- 参照は、写しの ID（`IncidentEvent.id`、`IncidentAlert.id`）と、タイムラインの項目の ID（`event:123`、`alert:45` の形）を持つ。
- `label` は、保存時点の表示用の要点（時刻、種別、短い題。80 字まで）。紐付けを外した後も、根拠の見せ方を保つために残す。
- 紐付けを外すと、写しは削除される（1.5）。その場合、保存した文の根拠は、`label` だけで示す。画面は「紐付けを外した行」と表示する。
- インシデントを削除すると、文は外部キーの連鎖で消える。

### 5.4 マイグレーション

- Alembic（`alembic/versions`）に、2 つの表（5.1 と 5.1.1）を作るリビジョンを 1 つ追加する。5.1.1 の表には、`(owner_key, incident_id)` の一意の制約（名前を付ける）と、`expires_at` の索引（期限切れの削除のため）を作る。既存の表は変えない。
- 既存のインシデントには行が無いことが正常。
- 戻す（downgrade）は 2 つの表を削除する。
- PostgreSQL でも、マイグレーション、外部キーの連鎖の削除、ロックを流す（`docs/development/backend-internals.md:107`）。

## 6. 生成する文の形と検証

### 6.1 形式

- LLM には JSON を文字列で返させる（`with_structured_output` は使わない。1.7 のとおり既存の仕組みに無いため）。
- コードの囲み（三連バッククォート）を外してから読む。読めなければ生成は失敗する。
- 形は次のとおり。

```json
{
  "period_summary": [{"text": "...", "refs": ["E1", "A2"]}],
  "suspects": [{"rank": 1, "text": "...", "refs": ["P1"]}],
  "next_checks": [{"text": "...", "refs": ["C1"]}]
}
```

- 各文は 300 字まで。超えた文は、その文だけ切り、`truncated` を付ける（JSON 全体は切らない）。
- 文は全体で 12 個まで。

### 6.2 検証（サーバー側。LLM の出力は信用しない）

1. JSON として読め、形（pydantic）に合うこと。読めなければ失敗。
2. 各文の `refs` が 1 つ以上あること。空の文は捨てる。
3. 各 `refs` が、送った材料の ID（一時保存の `refs`、5.1.1）に存在すること。存在しない ID を含む文は捨てる。
4. 捨てた後に文が残らなければ、「根拠になる出来事が足りないため、生成しませんでした」と返し、保存しない。
5. 戻した後の本文に `__LM_` が残っていれば、その文を捨てる。
6. 保存するときに、5.3 の形に変換する。

「根拠の行へのリンクがない文は出さない」は、検証 2〜4 で守る。

### 6.3 出力の描画

- 応答の文は、プレーンテキストとして描画する。Markdown のリンクや HTML は解釈しない。LLM への指示の注入によって、外部へのリンクや画像が出るのを防ぐため（テストで確かめる。9 章）。
- 生成した文であることを、区画の見出しの近くに表示する。「LLM が生成した文です。根拠の行を確かめてから使ってください」。
- 「写す」は入力欄へ入れるだけで、自動では保存しない。

### 6.4 呼び出しの種類と、モック

- 用途は既存の `chat` をそのまま使う（`resolve_llm_profile(settings, purpose="chat")`）。`LlmPurpose` は 2 か所に定義があるため（1.7）、新しい値は足さない。設定も増やさない。
- 実行の種類 `RunKind`（`services/llm/llm_tracing.py:14`）にだけ `incident_summary` を足し、トレースで区別する。
- copilot_cli には、チャットの整形（`format_copilot_chat_prompt`）を流用せず、専用の整形を作る。copilot_cli のセッションが、ツールの許可をどう扱うかは確かめていない（14 章）。
- WEB 検索は使わない（`bind_tools` を使わない）。
- モックは、材料の ID を読んで、検証を通る JSON を返す仕組みにする（固定の文のままだと、モックのモードと E2E は必ず失敗する）。

## 7. 有効化、表示、設定、文書

### 7.1 設定

- `incident_llm_summary_enabled`（真偽）。PR D では既定を偽にする。PR F で既定を真にする。
- 偽のとき、プレビューと生成は 404、一覧は読める（既存の保存済みの文を見られる）。
- `GET /config`（`api/routes/config.py:25-39`）に次の 3 つを足す。
  - `incident_llm_summary_enabled`（機能の有効）
  - `incident_llm_summary_available`（機能が有効で、LLM が設定済みで、匿名化が有効）
  - `incident_llm_summary_timeout_seconds`（LLM の実際の時間切れ。`resolve_llm_profile(settings, purpose="chat").timeout_seconds`。画面の時間切れに使う。4.2）
- フロントは、キーが無い応答を「無効」として扱う（テストで確かめる）。

### 7.2 表示の条件

- viewer には生成の操作を出さない（operator 以上）。
- 機能が無効、LLM が未設定、または匿名化が無効のときは、生成の操作を出さない（`available` が偽）。
- 保存した文の一覧（インシデントの詳細とチャットのタブ）は、`enabled` と `available` に関係なく出す。保存済みの行が 0 件のときは、区画ごと出さない。
- プレビューと生成の API の応答の順は 4.1 の 1 のとおり（無効は 404、LLM 未設定は 503、匿名化が無効は 409）。

### 7.3 既定を有効にする時点

- PR D までは、既定は偽。PR E の生成の操作は、`available` が偽のときに出さない。PR G の一覧は 7.2 のとおり、保存済みの行があれば出す（既定が偽の間は、行は作られないので出ない）。
- PR F で既定を真にする。そのときに、利用者ガイドと変更履歴を書く（7.4）。
- 決定の「チャットのタブから参照」を、有効にした時点で満たすため、PR G は PR F より前に入れる（10 章）。

### 7.4 利用者ガイドと変更履歴（PR F で書く）

- 更新した時点から、外部の LLM に、インシデントの一部（2 章で送ると決めた欄）を送れるようになると書く。
- 既定で有効なため、外部の LLM を使う環境では、無効にする方法（設定の名前）を書く。
- 送らない項目（件名、要約、経過のメモ、人名、診断の結果）を明記する。
- 生成した文は保存され、インシデントの保持期間と同じに削除されることを書く。
- 根拠の行は、紐付けを外すと「紐付けを外した行」になることを書く。
- プレビューは 15 分で期限が切れ、生成に使うと消えること（失敗したらプレビューからやり直す）を書く。
- プレビューのために、元の名前との対応表がサーバーに一時的に保存されることを書く。使われなかったプレビューも、期限が切れてからおおむね 1 分以内に削除される。ただし、アプリが止まっている間は削除されず、次に起動したときに削除される。

## 8. 失敗、時間切れ、上限、費用、記録

### 8.1 失敗と時間切れ

- LLM が未設定: 503（7.2）。
- 時間切れ、接続の失敗、応答の誤り: `services/llm/llm_user_errors.py` の判定（`_is_timeout_like`、10 行）を使い、利用者に分かる文で返す。文は保存しない。
- 検証で全部の文を捨てた場合: 「生成しませんでした」と返し、保存しない。
- 再試行は、サーバーでは行わない。画面では 4.2 の規則に従う。
- 時間切れの値は、チャットの LLM の実際の値を使う。`llm_chat_timeout_seconds`（既定は None、5〜7200 秒、`settings.py:838`）が未設定なら、`llm_digest_timeout_seconds`（既定 60 秒、`settings.py:832`）になる（1.7）。
- 混雑: プレビューは集計の枠を取るため、空きが無ければ 503 を返す（1.5.1）。生成はタイムラインを組み立て直さないので、集計の枠を取らない（4.0）。

### 8.2 長さの上限

- 入力は `llm_chat_max_input_tokens`（既定 32,000、`settings.py:839`）を上限にする。見積もりは、チャットの切り詰めと同じく tiktoken で行う（`services/chat/chat_llm_payload.py`）。
- 材料の件数の上限は 13 章の 13.9 で決める。推す案は、イベント 50 件、通知 20 件、手掛かりは種類ごとに 20 件。
- 出力は 6.1 のとおり、文ごと 300 字、12 文まで。

### 8.3 費用

- 課金の仕組みは確かめていない（14 章）。プロバイダの課金の上限は、この機能では作らない。
- 費用の目安として、見積もりのトークン数と、出力の字数を行に残す（5.1）。
- 画面に費用の目安を出すかは 13 章の 13.10 で決める。

### 8.4 記録（監査）

- `commit_audit`（`api/diagnostics_audit.py`）は使わない（`diagnostics.` が付くため）。`auth/audit.py` の `audit()` を直接呼ぶ。
- イベント名: `incident.llm_text.generate`（成功。コミットの後）、`incident.llm_text.generate_failed`（失敗。一時保存の消費の後に失敗した場合も含む。生成した文の書き込みは無いので、そのまま記録）、`incident.llm_text.delete`（削除。13 章の 13.13 で作ると決めた場合）。
- 項目: 利用者名、ユーザー ID、IP、インシデント ID、種類、プロバイダ、モデル、`input_sha256`、欄の区分ごとの件数、出力の文の数、失敗の種類。
- 送った本文と、生成した本文は記録しない。

## 9. テスト

### 9.1 送らない欄が出力に出ないこと（許可リストの網羅）

- 材料の型（2.2、2.3 の型）の全欄を、型から機械的に列挙する。文字列、文字列の配列、任意の値（`JsonValue`）の欄すべてを対象にする。
- 欄の区分の表（2 章）に、列挙したすべての欄があることを確かめる。表に無い欄があればテストが落ちる。新しい欄の追加を見逃さないための仕組み。
- 送らない欄（区分 N）の全欄に、目印（例: `CANARY-NOTE-7f3a`）を入れた材料を作り、組み立てた送信用の構造と、その JSON に目印が無いことを確かめる。
- 登録済みの名前が本文に現れたときに置換されること（区分 B と I）も確かめる。
- 目印を、送らない欄の識別子（例: 送らない欄の対象名）と同じ文字列にした場合も、本文の中で置換されることを確かめる。

### 9.2 既存のチャットの結果が変わらないこと

- `tests/services/llm/test_llm_anonymization.py`（22 件）と `tests/test_chat_preview_api.py` に加えて、固定の入力のゴールデンを作る。入力は、ホスト名、FQDN、IPv4、moid、vCenter 名、タイムラインのメトリクスの表題を含める。
- 変更の前に、既存のチャットの出力を記録する（PR B の最初のコミット）。PR B 以降も、同じ出力になることを確かめる。
- 許可リストの関数は、チャットの関数（`anonymize_chat_for_llm`、`_COLLECT_KEYS`）に手を入れない。

### 9.3 生成の検証

- 根拠の検証の 4 つの経路（存在しない ID、空の `refs`、JSON の誤り、全文を捨てた場合）。
- 文の上限（300 字で切れて `truncated` が付くこと、12 文で止まること）。
- `__LM_` が残った文が捨てられること。
- 保存される本文に `__LM_` が含まれないこと。
- 対応表が、生成の関数の戻り値と、生成した文の表（5.1）に含まれないこと。

### 9.4 プレビューの一時保存、トランザクションとロック

- プレビューの後に、期間の中の時刻を持つイベントを足しても（取り込みの遅れを模す）、生成で送る構造がプレビューの `payload` と同じであること。送った構造のハッシュが、プレビューの `input_sha256` と一致すること。
- 生成のときに、タイムラインの組み立て（`build_incident_timeline_view`）を呼ばないこと。
- 一時保存の消費: 同じ `preview_id` で 2 回生成すると、2 回目は 409（`preview_expired`）になり、LLM は 1 回しか呼ばれないこと。並行に 2 つ送っても同じであること。
- 期限切れ、ほかの利用者の `preview_id`、ほかのインシデントの `preview_id`、ハッシュの不一致は、どれも 409 になり、LLM を呼ばないこと。
- LLM の呼び出しや検証が失敗した後、同じ `preview_id` は使えないこと（プレビューからやり直す）。
- 同じ利用者・同じインシデントでプレビューを 2 回すると、一時保存の行が 1 つだけ残り、`preview_id` が新しいものになること。古い `preview_id` での生成は 409（`preview_expired`）になり、LLM を呼ばないこと。インシデントを削除すると、一時保存の行も消えること。
- 同じ利用者・同じインシデントのプレビューを並行に 2 つ送っても、一時保存の行が 1 つだけ残ること（SQLite と PostgreSQL の両方。PostgreSQL では、2 つのセッションを開き、先のセッションの upsert が終わってから後のセッションの upsert を始める。後の文は一意の索引で先のセッションの確定を待つので、待っている間に先のセッションをコミットし、そのあと後のセッションの完了とコミットを待つ。両方の挿入の完了をコミットの前に待つ形にすると、テストが止まる）。残った行の `preview_id` は、どちらかの応答の値と一致し、もう一方の値での生成は 409 になること。
- 違う利用者、または違うインシデントのプレビューは、互いに置き換えないこと。
- 期限切れの行の物理的な削除（5.1.1）:
  - `purge_llm_previews` のジョブが、期限切れの行を消し、期限内の行を残すこと。
  - `setup_scheduler` が、このジョブを 60 秒の間隔で、`purge_retention` とは別に登録すること（ジョブの一覧で確かめる）。
  - スケジューラを動かさない状態（`scheduler_enabled` が偽）で、ほかの利用者の期限切れの行が、プレビューの作成で消えること。生成（成功と 409 の両方）でも消えること。
  - 上のどれかの後に、期限切れの行の `reverse_map` の原文が DB に残っていないこと。
- LLM の呼び出しの間、データベースの書き込みを止めないこと。テストの LLM の代わりに、呼び出しの間に別の書き込み（インシデントの編集）を走らせ、成功することを確かめる。
- LLM の呼び出しの間、認証の依存関係のセッションを含め、トランザクションの途中の接続を持たないこと（PostgreSQL で、呼び出しの間に `pg_stat_activity` に `idle in transaction` の接続が無いことを確かめる）。
- 呼び出しの間にインシデントを削除すると、404 を返し、何も保存されないこと（SQLite と PostgreSQL の両方）。
- 生成は `updated_at` と `revision` を変えないこと。

### 9.4.1 期間と vCenter

- 期間が 90 日を超えるインシデントで、プレビューが終わりから 90 日に切り、そのことを応答に含めること。
- 2 つの vCenter にまたがる写しで、vCenter ごとに組み立て、区画が分かれること。4 つ以上なら、写しの多い 3 つを選び、残りを応答に含めること。
- イベントの行が保持期間を過ぎた期間で、写しだけで作ることを応答に含めること。

### 9.5 権限と設定

- viewer が生成とプレビューを呼ぶと 403、一覧は読めること。
- 機能が偽のとき、プレビューと生成が 404、`GET /config` の `available` が偽、画面に生成の操作が出ないこと。保存済みの行があれば、インシデントの詳細とチャットのタブに一覧が出ること（7.2）。
- LLM が未設定のとき、プレビューと生成が 503 になること。
- 匿名化が偽のとき、プレビューと生成が 409 になること。

### 9.6 画面

- 生成は `apiPost`、プレビューは `apiQuery` で呼ぶこと。
- 送信中の二重送信が止まること。
- 画面の時間切れが、`GET /config` の `incident_llm_summary_timeout_seconds` に 60 秒を足した値であること。
- プレビューで、期間を 90 日で切ったこと、選ばなかった vCenter、写しだけで作ることが表示されること（3.2）。
- 13.12 で b に決めた場合、送る内容と、元の名前との対応表が分けて表示され、対応表が送信の要求に含まれないこと。
- 生成が `preview_expired` の 409 になったとき、プレビューを捨て、やり直しの案内を出すこと。
- 通信が切れたとき、同じ画面から再送させないこと。一覧を読み直す案内が出ること。
- 応答が Markdown のリンクや HTML を含んでも、そのまま描画されないこと。
- `GET /config` のキーが無いとき、操作が出ないこと。
- 「写す」は入力欄に入るだけで、保存の API を呼ばないこと。

### 9.7 PostgreSQL

- 新しい表、外部キーの連鎖の削除、ロックのテストは、PostgreSQL でも流す。CI で流れることを確かめる（`docs/development/backend-internals.md:107`）。

## 10. PR の分け方

| PR | 内容 | 目安の行数 | 主なテスト |
|---|---|---|---|
| B | 許可リストの材料、欄の分類表、登録の規則、既存のチャットのゴールデン | 450〜550 | 9.1、9.2 |
| C | 2 つの表（5.1、5.1.1。5.1.1 は `(owner_key, incident_id)` の一意の制約付き）とマイグレーション、保存・一覧・削除の API（削除は 13.13 で作ると決めた場合）、権限、上限、インシデントの削除との連動、期限切れの一時保存の削除（専用の 60 秒ごとのジョブ `purge_llm_previews`）、チャットのタブ用の一覧 API | 450〜600 | 9.5 の権限、連鎖の削除、9.4 の期限切れの物理的な削除、PostgreSQL |
| D | 生成（4 章の流れ）、プレビューの一時保存と消費、期間と vCenter の規則（3.2）、LLM の呼び出し、検証、モック、監査、`/config`（既定は偽） | 550〜650。超えるなら D1（プレビューと一時保存）と D2（消費、LLM、検証）に分ける | 9.3、9.4、9.4.1、8 章の失敗 |
| E | 画面（タイムライン）: インシデントの選択、生成の操作、プレビューの部品の汎用化、結果と根拠のリンク | 450〜550 | 9.6 |
| G | 画面（チャットのタブ）: 保存した文の一覧（`useListLoad` と `ListState`）。7.2 のとおり、機能の有効に関係なく、保存済みの行があれば出す | 300〜400 | 一覧の読み込み、機能が無効・LLM 未設定のときも一覧が出ること |
| F | 画面（インシデント）: 保存した文の表示、写す操作、既定を真にする、利用者ガイド、変更履歴 | 400〜500 | 9.6 の写す、既定の切り替え |

- 順序は B → C → D → E → G → F。G を F より前に入れる。F で既定を有効にした時点で、チャットのタブからの参照が使えるようにするため。
- 各 PR は単独でマージでき、テストが通る状態にする。
- PR D までは、機能は画面に出ない（API のみ、既定は偽）。

## 11. 範囲外

- LLM がデータベースを検索する機能（Issue #557 と Issue #579 の「登録しなかったもの」。匿名化の方針が決まった後に検討する）。
- 原因の自動の推定の断定。生成した文は、順位と根拠を示すだけ。
- DB にある全対象名の登録（13 章の 13.5 の選択肢 c として残す）。
- 画像の匿名化（チャットと同じく対象外）。
- 報告書の書き出し（Markdown 以外の形式）。
- 生成の回数の上限、費用の上限を課金として管理する仕組み。
- プロバイダの規約と保存期間の確認（14 章）。

## 12. 推す案の要約

- 保存する文は、匿名化を戻した後の文を保存する。対応表は生成した文の表に保存しない。対応表を DB に置くのは、プレビューの一時保存（5.1.1）の間だけ。有効期限は 15 分で、消費すると消える。使われなかった行も、専用のジョブと要求のたびの削除で、期限から 1 分以内に物理的に消す。保存のたびに変わらないため、表示のたびに結果が変わらない。
- 送る欄は、許可リストで決める（2 章）。JSON 全体には匿名化をかけない。
- プレビューで組んだ送信用の構造を一時保存し、生成ではそれをそのまま送る（4.0）。材料は組み直さない。
- LLM の呼び出しは、短いセッションでの一時保存の消費と、書き込みの短いセッションの間で行う。認証の依存関係のセッションも先に確定させ、トランザクションとロックを持たない（4.2）。
- 生成は `updated_at` と `revision` を変えない（4.2）。

## 13. 利用者に決めてもらうこと

各項目は、選択肢と推す案を書く。推す案が無い項目は、本書の設計がどちらにも依らないことを示す。

### 13.1 保持期間

- 選択肢 a: インシデントの保持期間に合わせる。インシデントを削除したら、生成した文も削除する（外部キーの連鎖）。
- 選択肢 b: 生成した文だけ別の期間を持つ。
- **推す案: a**。インシデントの写しやメモと同じ扱いになり、`purge_old_incidents`（`services/ingestion.py:353-360`）が一緒に消す。解決後に生成しても、インシデントの期間は延びない。

### 13.2 保存した文を見られるロール

- 選択肢 a: viewer 以上（インシデントの閲覧と同じ）。
- 選択肢 b: operator 以上。
- **推す案: a**。インシデントの詳細は viewer 以上が見られ、利用者ガイドは「メモや写しに含まれる利用者名などの情報は、viewer 以上が閲覧できます」と書いている（`docs/userguide/incidents.md:40`）。生成と写す操作は operator 以上。

### 13.3 チャットのタブでの見せ方

- 前提: チャットのタブは operator 以上にしか出ない（Issue #555 の決定の前提。表示の判定は `App.tsx:111` で確かめた）。viewer と、LLM を設定していない環境では、保存済みの文をどこで見せるかが問題になる。
- 選択肢 a: インシデントの詳細だけに出す。
- 選択肢 b: チャットのタブに、会話とは別の区画として出す。
- **推す案: a と b の両方**。
  - インシデントの詳細（viewer 以上）が、保存済みの文の正本。viewer と LLM 未設定の環境では、ここで見る。
  - チャットのタブ（operator 以上）には、会話とは別の区画として「保存した要約」の一覧を出す。一覧は、機能が無効でも LLM が未設定でも、保存済みの行があれば出す（生成の操作だけを隠す。7.2）。
  - 一覧の行から元のインシデントへ移れるようにする。
  - 会話とは別の区画にするのは、会話はブラウザにしか保存されず、保存した文はサーバーに保存されるため。性質の違うものを同じ一覧に混ぜない。

### 13.4 「原則として渡さない」の例外

- 選択肢 a: 例外は設けない。匿名化で対応できない欄は、常に送らない。
- 選択肢 b: 利用者が欄ごとに選んで、プレビューで確かめたうえで送る例外を設ける。
- **推す案: a**。決定の「原則として渡さない」に沿う。件名と要約は、仕組みで固有名を消せない（2.2）。例外は、必要になったときに改めて決める。

### 13.5 イベントの本文（`message`）を送るか、置換の辞書をどこまで広げるか

本書の推す案には混ぜない。利用者が次から選ぶ。

- 背景: 本文には、移行先のホスト、データストア、ポートグループ、ドメイン付きの利用者名、IPv6、ファイルのパスなどが入りうる。登録していない名前は残る。
- 選択肢 a: 本文は送らない（区分 N）。手掛かりの本文（`detail`）も送らない。
- 選択肢 b: 本文を送る。置換するのは、登録済みの名前、IPv4、既知の moid だけ。登録していない固有名が残ることを、プレビューと利用者ガイドに書く。
- 選択肢 c: 置換の辞書の登録をインベントリ全体に広げ、本文を送る。対象の名前を DB から全部登録する。負荷と効果は測っていない。
- 参考: 既存のチャットは、ダイジェストの本文を送っている（`services/digest/digest_context.py:54-63`）。
- 本書の設計は、この項目が決まるまで、本文を送らない前提で書いている（2 章の区分 N）。

### 13.6 件名と要約を送るか（報告書の下書きと要約の下書きに影響する）

- 背景: Issue #555 は、報告書の下書きと要約の下書きに、要約が要るとしている。件名と要約には、利用者が書いた任意の固有名が入りうる（2.2）。
- 選択肢 a: 2 種類の下書きを範囲から外す。
- 選択肢 b: 件名と要約を送る。登録済みの名前だけを置換し、登録していない固有名は残ることを、プレビューと利用者ガイドに書く。
- 選択肢 c: 例外（13.4 の b）を設けて、欄ごとに利用者が選ぶ。
- 本書の設計は、件名と要約を送らない（2 章の区分 N）前提で書いている。この場合、報告書の下書きは構造の欄（期間、種別と件数、手掛かり）から作り、自由記述は利用者が後で補う。

### 13.7 紐付かない生成を作るか

- 選択肢 a: 作らない（3.1）。
- 選択肢 b: 保存しない形の API を足す（プレビューと生成の組）。画面に一度だけ出して、保存は利用者が写す。
- **推す案: a**。保存先がないと、根拠の参照と保持期間の決まりが作れない。

### 13.8 期間と対象の絞り方

- 選択肢 a: 期間はインシデントの範囲。vCenter は紐付いた行の vCenter。対象は全部（件数の上限で切る）。
- 選択肢 b: 対象も、紐付いた行の対象に限る。
- **推す案: a**。影響の把握には、紐付いていない対象も要る。ただし件数の上限で切る。
- あわせて決める値（3.2）:
  - 期間が 90 日を超えるとき。推す案は、終わりから 90 日に切り、プレビューに出す。代わりの案は、409 にして生成しない。
  - vCenter の数の上限。推す案は 3（写しの多い順。選ばなかった vCenter をプレビューに出す）。vCenter ごとにタイムラインを組み立てるため、数だけ集計の枠を使う。

### 13.9 件数の上限と応答の上限

- 材料の件数: 推す案は、イベント 50 件、通知 20 件、手掛かりは種類ごとに 20 件。
- 1 インシデントあたりの保存の上限: 推す案は 200 件（超えると 409）。
- 応答の上限: 推す案は、文ごと 300 字、全体 12 文。

### 13.10 費用の目安を画面に出すか

- 選択肢 a: 見積もりのトークン数と、プロバイダの料金の表（設定に書く）を出す。
- 選択肢 b: 出さない。
- 本書の設計は、どちらでも動く。料金の仕組みは確かめていない（14 章）。

### 13.11 写す操作の対象

- 選択肢 a: 要約（インシデントの要約欄）だけ。
- 選択肢 b: 経過（メモ）にも写せる。
- 本書の設計は、どちらでも動く。経過に写すと、経過の自動の記録（`kind="change"`、`services/incidents.py:240-249`）とは別の行になる。

### 13.12 プレビューに、元の名前との対応を出すか

- 背景: 送るのは匿名化後の構造で、トークン（`__LM_ENTITY_001__` など）が並ぶ。決定の「送る内容を確認できる」を満たすには、トークンが何を指すかが分からないと、送ってよいかを判断しにくい。
- 選択肢 a: 匿名化後の構造だけを出す（実際に送るもの）。
- 選択肢 b: 匿名化後の構造に加えて、トークンと元の名前の対応表を出す。対応表は画面にだけ出し、LLM には送らない。
- **推す案: b**。原文は、プレビューを開ける operator が、インシデントとタイムラインで既に見られるものである。画面では「LLM に送るのは左の内容で、右の対応は送りません」と分けて示す。
- b の場合も、応答の対応表は一時保存の `reverse_map`（5.1.1）から作る。画面はそれを保存しない。

### 13.13 保存した文の個別の削除を作るか

- 背景: 本書の改訂 1 で、admin による 1 件の削除を足した。決定は「過去の文を残す（上書きしない）」であり、削除については決めていない。
- 選択肢 a: 作らない。生成した文は、インシデントの削除と保持期間でだけ消える。
- 選択肢 b: admin だけが 1 件ずつ削除できる。監査に記録する（8.4）。
- **推す案: b**。生成した文は、匿名化を戻した名前や、誤った推定を含みうる。経過の削除も admin だけに許しており（`api/routes/incidents.py:259`）、権限をそろえる。ただし経過の削除は削除の印（`deleted_at`）を付ける形で本文が残るのに対し、生成した文は行ごと消す（消したい理由が本文そのものにあるため）。上書きは引き続きしない。

## 14. 確かめたこと、確かめられなかったこと

### 確かめたこと（コードを読んだ範囲）

- 匿名化の仕組み（`llm_anonymization.py` の 17〜23、156〜165、181〜252、289〜333 行）。
- 送る材料の型（`incident_timeline_view.py` の 132〜431 行）と、`IncidentTimelineConfigDiff`（`api/schemas/inventory.py:88-104`）。
- 手掛かりの表題と本文の出どころ（`incident_timeline_view.py:1550`、`:1728`、`:2143`、`:2178`）。
- インシデントの写しの型（`db/models.py:906-1034`）と、書き込みのロック（`services/incidents.py:205-215`、`routes/incidents.py:117-135`）。
- 経過の自動の記録（`services/incidents.py:240-249`、`:422-442`）。
- 監査の関数（`auth/audit.py:22`、`api/diagnostics_audit.py:10-19`）。
- 設定（`settings.py:54-55`、`:91-93`、`:121-125`、`:220-225`、`:832`、`:838-839`、`:862`）と、`GET /config`（`api/routes/config.py:25-39`）。
- 認証の依存関係のセッション（`api/auth_deps.py:89-95`、`api/deps.py:20-37`）、`session_scope`（`db/session.py:130-150`）、SQLite のエンジンの設定（`db/session.py:29-37`）。
- タイムラインの要求の制約（`api/schemas/incident_timeline_view.py:31-46`、`:56`、`:100-105`、`:397-406`）と、組み立ての関数と集計の枠（`services/incident_timeline_view.py:815-831`）。
- 時間切れの解決（`services/llm/llm_profile.py:103-107`）。
- 定期のジョブの登録（`jobs/scheduler.py:95-99`、`:395-`、保持期間の削除は `:471-478`、間隔は `settings.py:86-90`）と、`scheduler_enabled` が偽ならスケジューラを起動しないこと（`main.py:197`）。
- 構成変更の `label` が定数であること（`services/incident_timeline_view.py:1199`）。障害パターンの `title` と `description` が、組み込みの 8 件すべてで文字列の定数であること（`services/event_patterns/definitions.py:46-`）。
- フロントの規則（`docs/development/frontend.md:172`、`:182-199`）と、チャットのタブの表示（`App.tsx:111`）。
- 既存の匿名化のテスト（`tests/services/llm/test_llm_anonymization.py`、22 件）と、チャットのプレビューのテスト（`tests/test_chat_preview_api.py`）が存在すること。
- 保持期間の既定（`incident_retention_days` は 90、ガイドと一致）。
- 検証の 4 つの経路、ロックの形、生成の流れは、コードの形から導いた設計であり、実装はしていない。

### 確かめられなかったこと

- 手掛かりの `title` と `detail` の実際の値。組み立ての関数の出力を、モックのデータで書き出して確かめる必要がある。PR B の前に行う。
- `highlights.omitted_patterns` の値が定数かどうか（2.3）。
- 影響範囲（`GET /inventory/impact`）と原因 VM（`GET /inventory/top-vms`）の応答の形。欄の表を作っていない。
- 構成変更の `old_value`、`new_value` の実際の値の例。
- SQLite の既定のジャーナルモードで、開いたままの認証のセッションが書き込みを止めるかの実測（4.2 では、先に確定させるので影響しない設計にしている）。
- 構造化出力（JSON モードなど）を、`openai_compatible` の各つなぐ先と Gemini が使えるかどうか。
- copilot_cli のセッションが、ツールの許可をどう扱うか。
- 画面の手掛かりの各行に、リンク先の位置（アンカー）があるか。
- リバースプロキシの時間切れの値。
- 外部の LLM の規約（送った内容の保存、学習への利用）と、課金の仕組み。
- 画面の確認（ブラウザでの表示）は行っていない。
