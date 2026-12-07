# LLM による調査の要約と、確かめる順の提案

最終更新: 2026-12-08（計画のみ。コードは変更していない。Opus 5.5 のレビューの指摘を反映）

## 進捗

| PR | 内容 | 状態 |
|---|---|---|
| A | 本書 | 計画（本 PR） |
| B | 匿名化の拡張: 送る欄の許可リスト、欄の分類表、既存のチャットのゴールデン | 未着手 |
| C | 表とマイグレーション、保存・一覧・削除の API、権限、上限、インシデントの削除との連動、チャットのタブ用の一覧 API | 未着手 |
| D | 生成: プレビュー、ハッシュの照合、LLM の呼び出し（トランザクションの外）、検証、監査、設定（既定は偽） | 未着手 |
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
- 経過には自動の記録がある。`kind="change"` は件名、重大度、担当、要約などの変更の前後の値をそのまま書く（`services/incidents.py:240-249`）。`kind="link"` は紐付けの説明を書く（`:436-441`）。
- 監査: `auth/audit.py:22` の `audit(event, *, level, **fields)`。診断の `commit_audit`（`api/diagnostics_audit.py:10-19`）は、イベント名の前に `diagnostics.` を固定で付けるため、そのまま使わない。

### 1.5 保持期間

- インシデント: `incident_retention_days` の既定は 90（`settings.py:121-125`）。解決から経った分を `purge_old_incidents` が削除する（`services/ingestion.py:353-360`、0 は無効）。ガイドの「既定 90 日」と一致する（`docs/userguide/incidents.md:38`）。
- イベントと通知の行: `event_retention_days` の既定は 7（`settings.py:91-93`）。写しは行の保持と独立に残る（`incidents.md:28`）。
- 写しを外すと（紐付けを外す）、その写しは削除される（`docs/userguide/incidents.md:28`）。

### 1.6 フロントの現状

- `GET /config` は、LLM の設定の有無も機能の有効・無効も返さない（`api/routes/config.py:25-39`）。フロントは、機能の有無を知る手段を持たない。
- チャットのタブの表示は `hasRole('operator')` で出し分けている（`frontend/src/App.tsx:111`）。
- 送信前のプレビューの部品 `ChatPromptPreviewModal` は、引数が `ChatPreviewResponse` で、チャット専用である（`frontend/src/panels/chat/ChatPromptPreviewModal.tsx:30-35`）。
- 画面の書き込みの規則（`docs/development/frontend.md:182-199`）: 一度送ると取り消せない要求には、二重送信の防止と、応答が不確かなときの扱いを決める。何も変えない POST は `apiQuery`、変更の要求は `apiPost`。一覧は `useListLoad` と `ListState`（`frontend.md:172`）。

### 1.7 LLM の呼び出し

- LLM の種類は `openai_compatible`、`gemini`、`copilot_cli`（`settings.py:11`）。
- 用途の種類は `digest` と `chat`（`services/llm/llm_profile.py:10`）。実行の種類は `period_chat` と `digest`（`services/llm/llm_tracing.py:14`）。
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
| `Incident.assignee`、`created_by`、`updated_by`、`revision`、`updated_at` | N | 人名と内部の値 |
| `IncidentEvent.event_type`、`severity`、`notable_score`、`occurred_at`、`entity_type` | P | 列挙と時刻 |
| `IncidentEvent.entity_name`、`entity_moid`、`vcenter_name` | I | 登録して置換。`vcenter_name` は写しの値そのものを登録する（2.4） |
| `IncidentEvent.message`（vCenter の本文） | 13 章の判断 | 既定は N（13 章の 13.5） |
| `IncidentEvent.user_name`、`user_comment`、`added_by`、`event_id`、`collector_id`、`vmware_key` | N | 人名と内部の ID |
| `IncidentAlert.alert_level`、`state`、`rule_type`、`occurred_at` | P | 列挙と時刻 |
| `IncidentAlert.rule_name`（利用者が付けた名前） | N | 任意の名前 |
| `IncidentAlert.entity_name`、`entity_moid`、`vcenter_name` | I | 同上 |
| `IncidentAlert.context_key`（内部のキー。`services/alerting/alert_eval_event_pattern.py:101` で作る） | N | 内部の値 |
| `IncidentAlert.added_by` | N | 人名 |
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
| `items[].ref.event_type`、`alert_rule_type`、`alert_state`、`metric_key`、閾値と峰の値（`threshold_pct`、`peak_value`、`peak_at_utc`、`sample_count`、`continues_*`） | P | 種別、数値、時刻 |
| `items[].ref.entity_moid` | I | 登録して置換 |
| `items[].ref.alert_rule_name` | N | 利用者が付けた名前 |
| `highlights.first_signal` | `items[]` と同じ | 型が `IncidentTimelineViewItem` |
| `highlights.top_entities[]`（`IncidentTimelineTopEntity`） | `entity_name`、`entity_moid`、`vcenter_name` は I。`entity_type`、`item_count`、`first_seen_utc` は P | 出来事の多い対象 |
| `highlights.new_event_types[]`、`unusual_event_types[]` | `event_type`、`count`、`max_score`、`band`、時刻は P。`vcenter_name` は I | 種別名と数値 |
| `highlights.new_log_patterns[]`（`IncidentTimelineNewLogPattern`） | `vcenter_name`、`hosts` は I（`hosts` は文字列の配列で、要素ごとに登録する）。`template` は N（ログの本文から作られる）。`pattern_key` は N。`log_kind`、件数、時刻は P | ログの型 |
| `highlights.log_patterns_warming_up[]` | `vcenter_name`、`host` は I。`source_id` は N | ログの型の準備中の一覧 |
| `highlights.detected_patterns[]`（`IncidentTimelineDetectedPattern`） | `pattern_id`、`level`、`first_utc`、`last_utc`、`event_count`、`subject`、`entity_type` は P。`title` と `description` は組み込みの定数で送ってよいとレビューが確かめた（全件は本書では読んでいない）。`vcenter_name`、`entity_name`、`entity_moid` は I。`event_ids` は N。`device_id` は N（`services/event_patterns/detection.py:44-47` で本文から取り出した装置 ID） | 組み込みの定数は送ってよい |
| `highlights.config_changes[]`（`IncidentTimelineConfigChange`） | `kind`、時刻、`event_types`、`event_count`、`diffs_total`、`diffs_first_success_at`、`diffs_multiple_targets` は P。`label` は P と想定するが未確認（14 章）。`vcenter_name`、`entity_name`、`entity_moid` は I。`user_names` は N（人名の配列）。`event_ids` は N。`diffs` は N（`IncidentTimelineConfigDiff` の `old_value`、`new_value` は任意の値。`element`、`attribute` も v1 では N） | 変更の値は固有名を含みうる |
| `highlights.unusual_metrics[]`（`IncidentTimelineUnusualMetric`） | `entity_name`、`entity_moid`、`vcenter_name` は I。`metric_key`、`value`、`direction`、`band`、時刻は P | 平常との差。チャットの仕組み（313〜329 行）は使わない |
| `highlights.unusual_log_hosts[]`（`IncidentTimelineUnusualLogHost`） | `host`、`vcenter_name` は I。`error_count`、`band`、時刻は P | 平常より多いホスト |
| `highlights.baseline_status`、`baseline_weeks`、`unusual_metrics_total` など件数の欄 | P | 状態と件数 |
| 警報の手掛かり（`IncidentTimelineAlarmClues`） | `alarm_name` は N（vCenter の利用者が付けた名前）。`entity_moid`、`entity_name` は I。`from_utc`、`to_utc`、`anchor_utc` は P。内側の `first_signal`、`new_event_types`、`config_changes` は上の区分に従う | 警報の名前 |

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
- 期間の終わり: `resolved_at`。解決していなければ、プレビューの時刻（`now`）を固定して返し、生成の要求にその値を戻させる（4 章）。
- 対象の絞り込み: vCenter は、紐付けた行の vCenter に限る。対象（entity）の絞り込みは、既定では掛けない（全対象）。ただし、材料の件数の上限（13 章の 13.9）で切る。対象を紐付いたものに限るかは 13 章の 13.8 で決める。
- 手掛かりの窓は、上の期間と同じ。タイムラインの画面の現在の絞り込みは、生成には使わない。画面は、期間と vCenter を表示して、利用者が確かめられるようにする。

## 4. 生成の流れ（プレビュー、ハッシュの照合、トランザクションとロック）

### 4.1 プレビュー

`POST /incidents/{id}/llm-texts/preview`（operator）

1. 読み取り専用のセッションで、インシデントの写しを読む。タイムラインの材料は、`services/incident_timeline_view.py` の組み立てを、サービスの関数として呼ぶ（ルートの処理は使わない）。
2. 期間を決め（3.2）、その値を応答に含める（`from_utc`、`to_utc`）。
3. 2 章の許可リストで送る構造を組み、匿名化し、件数の上限で切り、トークン数を見積もる。切り詰めは、プレビューの中で行う。プレビューに出した内容が、そのまま送る内容になるようにする。
4. 送信用の構造を正規化した JSON の SHA-256 を `input_sha256` として返す。
5. 応答: 送る構造（匿名化後）、送らなかった欄の一覧（区分 N、欄の名前だけ）、`input_sha256`、`from_utc`、`to_utc`、見積もりトークン数。

プレビューは `chat_preview_enabled` から切り離す。本書の機能の有効（7 章）だけで決まる。本番で匿名化を強制する（`chat.py:189-191`）ことは真似しない。匿名化が無効なら、プレビューも生成も 409 を返す（強制して送ることはしない）。

プレビューは外部へ送らないため、フロントは `apiQuery` で呼ぶ（`frontend.md:197`）。

### 4.2 生成

`POST /incidents/{id}/llm-texts`（operator）。本文は `kind`、`from_utc`、`to_utc`、`input_sha256`。

1. **読み取り（短いセッション）**: 機能と設定を確かめ（LLM が設定済み、機能が有効、匿名化が有効。未設定なら 503）、件数の上限を確かめる。`from_utc`、`to_utc` を固定したまま、材料を組み直し、ハッシュを計算する。ハッシュが違えば 409（`material_changed`）。読み取りのセッションは、ここで閉じる。
2. **LLM の呼び出し（トランザクションもロックも持たない）**: 組み直した材料で LLM を呼ぶ。タイムアウトは 8 章。応答は 6 章の検証を通す。戻した後の文は、この段階では保存しない。
3. **書き込み（短いセッション）**: `lock_incident` で存在の確認とロックを取る（`services/incidents.py:205-215`）。revision は変えない。行が無ければ（生成の間に削除された）404 を返し、何も保存しない。件数の上限を再度確かめる。`incident_llm_texts` の行を 1 つ追加し、コミットする。
4. **監査**: コミットの後に `audit()` で記録する（8 章）。

注意点:

- 生成の route には、書き込みの依存関係（`WriteSession`、`routes/incidents.py:78-84`）を付けない。付けると、LLM の呼び出しの間ずっとトランザクションとロックを持つ。
- 2 の間に、インシデントが編集されても、生成は失敗しない。材料は 1 の時点のもので、ハッシュで確かめている。
- 生成は `updated_at` と `revision` を更新しない。更新すると、編集中の利用者が 409 になり（`routes/incidents.py:117-135`）、一覧の並び（最終更新の新しい順）も変わるため。生成は内容を変えない操作として扱う。
- 生成の要求は外部へ送るため、フロントは `apiPost` で送る（`frontend.md:182-199`）。送信中は二重送信を止める。応答が不確かなとき（通信の切断、時間切れ）は、同じ画面から再送させず、一覧を読み直して、同じ種類の直近の行を探す。
- 時間切れの上限は、LLM のタイムアウト（`settings.py:838`）より長くする。リバースプロキシの時間切れは確かめていない（14 章）。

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

### 5.2 API

| メソッド | パス | 権限 | 内容 |
|---|---|---|---|
| POST | `/incidents/{id}/llm-texts/preview` | operator | プレビュー（4.1）。保存しない。画面は `apiQuery` で呼ぶ |
| POST | `/incidents/{id}/llm-texts` | operator | 生成と保存（4.2）。`apiPost` で呼ぶ |
| GET | `/incidents/{id}/llm-texts` | viewer | 一覧（新しい順、上限つき） |
| GET | `/incidents/{id}/llm-texts/{text_id}` | viewer | 1 件 |
| DELETE | `/incidents/{id}/llm-texts/{text_id}` | admin | 1 件の削除（経過の削除と同じ権限）。監査に記録する |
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

- Alembic（`alembic/versions`）に、表を作るリビジョンを 1 つ追加する。既存の表は変えない。
- 既存のインシデントには行が無いことが正常。
- 戻す（downgrade）は表を削除する。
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
3. 各 `refs` が、このリクエストで渡した材料の ID に存在すること。存在しない ID を含む文は捨てる。
4. 捨てた後に文が残らなければ、「根拠になる出来事が足りないため、生成しませんでした」と返し、保存しない。
5. 戻した後の本文に `__LM_` が残っていれば、その文を捨てる。
6. 保存するときに、5.3 の形に変換する。

「根拠の行へのリンクがない文は出さない」は、検証 2〜4 で守る。

### 6.3 出力の描画

- 応答の文は、プレーンテキストとして描画する。Markdown のリンクや HTML は解釈しない。LLM への指示の注入によって、外部へのリンクや画像が出るのを防ぐため（テストで確かめる。9 章）。
- 生成した文であることを、区画の見出しの近くに表示する。「LLM が生成した文です。根拠の行を確かめてから使ってください」。
- 「写す」は入力欄へ入れるだけで、自動では保存しない。

### 6.4 呼び出しの種類と、モック

- 用途は既存のチャットの LLM の設定を使う（`LlmPurpose` に `incident_summary` を足し、解決先は `chat` と同じ設定にする）。設定を増やさない。
- 実行の種類 `RunKind`（`services/llm/llm_tracing.py:14`）に `incident_summary` を足す。
- copilot_cli には、チャットの整形（`format_copilot_chat_prompt`）を流用せず、専用の整形を作る。copilot_cli のセッションが、ツールの許可をどう扱うかは確かめていない（14 章）。
- WEB 検索は使わない（`bind_tools` を使わない）。
- モックは、材料の ID を読んで、検証を通る JSON を返す仕組みにする（固定の文のままだと、モックのモードと E2E は必ず失敗する）。

## 7. 有効化、表示、設定、文書

### 7.1 設定

- `incident_llm_summary_enabled`（真偽）。PR D では既定を偽にする。PR F で既定を真にする。
- 偽のとき、プレビューと生成は 404、一覧は読める（既存の保存済みの文を見られる）。
- `GET /config`（`api/routes/config.py:25-39`）に次の 2 つを足す。
  - `incident_llm_summary_enabled`（機能の有効）
  - `incident_llm_summary_available`（機能が有効で、LLM が設定済みで、匿名化が有効）
- フロントは、キーが無い応答を「無効」として扱う（テストで確かめる）。

### 7.2 表示の条件

- viewer には生成の操作を出さない（operator 以上）。
- LLM が未設定、または匿名化が無効のときは、生成の操作を出さない（`available` が偽）。保存した文の一覧は出す。
- 生成の API が LLM 未設定で呼ばれたら 503 を返す（`chat.py:117-124` と同じ形）。

### 7.3 既定を有効にする時点

- PR D までは、既定は偽。PR E と G は、`enabled` が偽のときに画面を出さない。
- PR F で既定を真にする。そのときに、利用者ガイドと変更履歴を書く（7.4）。
- 決定の「チャットのタブから参照」を、有効にした時点で満たすため、PR G は PR F より前に入れる（10 章）。

### 7.4 利用者ガイドと変更履歴（PR F で書く）

- 更新した時点から、外部の LLM に、インシデントの一部（2 章で送ると決めた欄）を送れるようになると書く。
- 既定で有効なため、外部の LLM を使う環境では、無効にする方法（設定の名前）を書く。
- 送らない項目（件名、要約、経過のメモ、人名、診断の結果）を明記する。
- 生成した文は保存され、インシデントの保持期間と同じに削除されることを書く。
- 根拠の行は、紐付けを外すと「紐付けを外した行」になることを書く。

## 8. 失敗、時間切れ、上限、費用、記録

### 8.1 失敗と時間切れ

- LLM が未設定: 503（7.2）。
- 時間切れ、接続の失敗、応答の誤り: `services/llm/llm_user_errors.py` の判定（`_is_timeout_like`、10 行）を使い、利用者に分かる文で返す。文は保存しない。
- 検証で全部の文を捨てた場合: 「生成しませんでした」と返し、保存しない。
- 再試行は、サーバーでは行わない。画面では 4.2 の規則に従う。
- 時間切れの値は、既存のチャットの設定（`llm_chat_timeout_seconds`、既定値は `settings.py:838`、5〜7200 秒）を使う。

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
- イベント名: `incident.llm_text.generate`（成功。コミットの後）、`incident.llm_text.generate_failed`（失敗。DB への書き込みは無いので、そのまま記録）、`incident.llm_text.delete`（削除）。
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
- 対応表が、生成の関数の戻り値に含まれないこと。

### 9.4 トランザクションとロック

- LLM の呼び出しの間、データベースの書き込みを止めないこと。テストの LLM の代わりに、呼び出しの間に別の書き込み（インシデントの編集）を走らせ、成功することを確かめる。
- 呼び出しの間にインシデントを削除すると、404 を返し、何も保存されないこと（SQLite と PostgreSQL の両方）。
- 生成は `updated_at` と `revision` を変えないこと。
- ハッシュが違うと 409（`material_changed`）になること。

### 9.5 権限と設定

- viewer が生成とプレビューを呼ぶと 403、一覧は読めること。
- 機能が偽のとき、プレビューと生成が 404、`GET /config` の `available` が偽、画面に操作が出ないこと。
- 匿名化が偽のとき、プレビューと生成が 409 になること。

### 9.6 画面

- 生成は `apiPost`、プレビューは `apiQuery` で呼ぶこと。
- 送信中の二重送信が止まること。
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
| C | 表、マイグレーション、保存・一覧・削除の API、権限、上限、インシデントの削除との連動、チャットのタブ用の一覧 API | 450〜600 | 9.5 の権限、連鎖の削除、PostgreSQL |
| D | 生成（4 章の流れ）、プレビュー、ハッシュ、LLM の呼び出し、検証、モック、監査、`/config`（既定は偽） | 550〜650。超えるなら D1（プレビューと保存の流れ）と D2（LLM と検証）に分ける | 9.3、9.4、8 章の失敗 |
| E | 画面（タイムライン）: インシデントの選択、生成の操作、プレビューの部品の汎用化、結果と根拠のリンク | 450〜550 | 9.6 |
| G | 画面（チャットのタブ）: 保存した文の一覧（`useListLoad` と `ListState`） | 300〜400 | 一覧の読み込み、LLM 未設定時の表示 |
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

- 保存する文は、匿名化を戻した後の文を保存する。対応表は保存しない（リクエストの中だけで使う）。保存のたびに変わらないため、表示のたびに結果が変わらない。
- 送る欄は、許可リストで決める（2 章）。JSON 全体には匿名化をかけない。
- LLM の呼び出しは、読み取りの短いセッションと、書き込みの短いセッションの間で行う。トランザクションとロックを持たない（4.2）。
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
  - チャットのタブ（operator 以上）には、会話とは別の区画として「保存した要約」の一覧を出す。一覧は LLM が未設定でも出す（生成の操作だけを隠す）。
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

## 14. 確かめたこと、確かめられなかったこと

### 確かめたこと（コードを読んだ範囲）

- 匿名化の仕組み（`llm_anonymization.py` の 17〜23、156〜165、181〜252、289〜333 行）。
- 送る材料の型（`incident_timeline_view.py` の 132〜431 行）と、`IncidentTimelineConfigDiff`（`api/schemas/inventory.py:88-104`）。
- 手掛かりの表題と本文の出どころ（`incident_timeline_view.py:1550`、`:1728`、`:2143`、`:2178`）。
- インシデントの写しの型（`db/models.py:906-1034`）と、書き込みのロック（`services/incidents.py:205-215`、`routes/incidents.py:117-135`）。
- 経過の自動の記録（`services/incidents.py:240-249`、`:436-441`）。
- 監査の関数（`auth/audit.py:22`、`api/diagnostics_audit.py:10-19`）。
- 設定（`settings.py:91-93`、`:121-125`、`:220-225`、`:838-839`、`:862`）と、`GET /config`（`api/routes/config.py:25-39`）。
- フロントの規則（`docs/development/frontend.md:172`、`:182-199`）と、チャットのタブの表示（`App.tsx:111`）。
- 既存の匿名化のテスト（`tests/services/llm/test_llm_anonymization.py`、22 件）と、チャットのプレビューのテスト（`tests/test_chat_preview_api.py`）が存在すること。
- 保持期間の既定（`incident_retention_days` は 90、ガイドと一致）。
- 検証の 4 つの経路、ロックの形、生成の流れは、コードの形から導いた設計であり、実装はしていない。

### 確かめられなかったこと

- 手掛かりの `title` と `detail`、`label` の実際の値。組み立ての関数の出力を、モックのデータで書き出して確かめる必要がある。PR B の前に行う。
- 影響範囲（`GET /inventory/impact`）と原因 VM（`GET /inventory/top-vms`）の応答の形。欄の表を作っていない。
- 構成変更の `old_value`、`new_value` の実際の値の例。
- 障害パターンの `title` と `description` が、すべて組み込みの定数かどうか（レビューが確かめたと書いているが、本書では全件を読んでいない）。
- 構造化出力（JSON モードなど）を、`openai_compatible` の各つなぐ先と Gemini が使えるかどうか。
- copilot_cli のセッションが、ツールの許可をどう扱うか。
- 画面の手掛かりの各行に、リンク先の位置（アンカー）があるか。
- リバースプロキシの時間切れの値。
- 外部の LLM の規約（送った内容の保存、学習への利用）と、課金の仕組み。
- 画面の確認（ブラウザでの表示）は行っていない。
