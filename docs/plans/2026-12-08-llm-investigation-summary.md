# LLM による調査の要約と、確かめる順の提案

最終更新: 2026-12-10 改訂 6（計画のみ。コードは変更していない。13.14 の決定を本文に反映し、欄の分類表と行番号を、第 3〜5 波の後の main（5106c544）のコードで作り直した。同じ日の追補で、レビューの指摘と、利用者の 2 つの決定（13.16。イベントの種別はそのまま送る、他の計画書で「LLM に渡さない」とした情報も匿名化して送る）を反映した）

## 進捗

| PR | 内容 | 状態 |
|---|---|---|
| A | 本書 | マージ済み（PR #585、決定は PR #597） |
| B-a | 匿名化の拡張（タイムラインの応答）: 送る欄の許可リストと分類表、識別子の区分の追加、組み込みの値の一覧、既存のチャットのゴールデン | PR #661 |
| B-b | 匿名化の拡張（インシデントの写し）: 写しの表の分類表、`link`・`change` の本文と共通の対象の鍵の読み取り、診断の引数、保存した結果。経過の `change` の文の順を変える | PR #666 |
| C1 | 表とマイグレーション（生成した文と、プレビューの一時保存）、期限切れの一時保存の削除のジョブ | PR #662（移行 `a555c1b2c3d4`） |
| C2 | 保存・一覧・削除の API、権限、上限、チャットのタブ用の一覧 API、削除の監査 | PR #672。保存は関数だけで、公開の POST は D2（5.2 の注記） |
| D1 | プレビュー: 期間・vCenter・対象の規則（対象を絞るかの切り替え）、材料の組み立て、一時保存、トークン数の見積もり、設定と `/config`（既定は偽） | PR #675。決めたことは 4.1 の末尾 |
| D2a | 生成の部品: 指示の文、出力の検証、逆変換、根拠の変換、モック、実行の種類、copilot_cli の整形 | PR #679。決めたことは 6.4 の末尾 |
| D2b | 生成の API: 一時保存の消費、LLM の呼び出し（トランザクションの外）、保存、監査、同時実行とレート制限 | PR #682。決めたことは 4.2 の末尾 |
| E1 | 画面（タイムライン）: インシデントの選択、対象を絞るかの切り替え、プレビュー（対応表とトークン数） | PR #685。決めたことは 4.2 の末尾の「E1 で決めたこと」 |
| E2a-0 | サーバー: 文の要点と 1 件に `input_sha256`、保存の時点の上限の符号 `incident_llm_text_limit_after_generate`、LLM が未設定の 503 の符号 `llm_not_configured`、プレビューの `server_time`、集計の枠の取り合いの 503 の符号 `aggregation_busy`（E2a のレビューの指摘から、サーバーの分を先に分けた） | PR #687 |
| E2a-1 | 画面の部品（送る経路を持たない）: 結果の表示（`LlmResult`。文・根拠のリンク・注意）、生成の応答と保存した文のスキーマ、種類の名前、`utils/abortSignals.ts`（`AbortSignal.any`・`AbortSignal.timeout` の代わりの処理。診断の画面と共有） | PR #689。E2a の行数を減らすため、E2a の再レビューで分けた。使うのは E2a |
| E2a | 画面（タイムライン）: 生成、二重送信の防止、応答が不確かなときの扱い、期限、結果と根拠のリンク | PR #690。決めたことは 4.2 の末尾の「E2a で決めたこと」 |
| E2b | 画面（タイムライン）: プレビューの 503 への対策（タイムラインの読み込み中は確かめる操作を止める、1 回だけの自動のやり直し） | PR #691。1,000 行に収めるため E2 から分けた。決めたことは 4.2 の末尾の「E2b で決めたこと」 |
| G | 画面（チャットのタブ）: 保存した文の一覧 | PR #699。決めたことは 7.2 の末尾の「G で決めたこと」 |
| F1 | サーバー: 経過への写しの API（`kind="llm"` の印、`llm_text_id`）、調査資料の出力の名前と数え方、写した本文を LLM に送らないことのテスト（F を 3 つに分けた） | PR #702。決めたことは 5.5 の末尾の「F1 で決めたこと」 |
| F2a | 画面（インシデント）: 保存した文の表示と削除、根拠から写しの行へのリンク。サーバー: 作成と編集の書き込みの失敗に件名と要約を出さない（F2 を 2 つに分けた） | PR #704。決めたことは 7.2 の末尾の「F2a で決めたこと」 |
| F2b | 画面（インシデント・タイムライン）: 要約欄と経過への写す操作、タイムラインの結果から保存した文へのリンク、インシデントの詳細から「LLM で要約」を開く操作、E2E | PR #705。決めたことは 6.3 の末尾の「F2b で決めたこと」 |
| F3 | 既定を有効にする、利用者ガイド・ヘルプ・運用ガイド、変更履歴 | PR #706。決めたことは 7.4 の末尾の「F3 で決めたこと」 |
| B2 | 材料の追加: 対象の状態（センサー、時刻と NTP、証明書とライセンスを含む）。読み方と欄の分類は着手のときに確定（下の注記） | 未着手。Issue #694 で追う |
| B3 | 材料の追加: ストレージ（マウント、LUN とパス、NFS の接続先、デバイスの照会）。読み方と欄の分類は着手のときに確定（下の注記） | 未着手。Issue #694 で追う |
| B4 | 材料の追加: 影響範囲と原因 VM。読み方と欄の分類は着手のときに確定（下の注記） | 未着手。Issue #694 で追う |

Issue #555 は、PR B-a〜F3 のマージで完了した（2026-12-24）。広げた材料（PR B2〜B4）は、Issue #555 から分けて Issue #694 で追う（2026-12-22 の決定）。

- 注記（PR B2・B3・B4）: 広げた材料の読み方と欄の分類（2.4・3.4）は、各 PR の着手のときに、その時点の main のコードで読み直して確定する。本書の 2.4・3.4 は着手の時点の出発点である。B〜F（今の材料）の設計はこの注記の対象外とする。

対象は Issue #555（UXP-04）。障害調査の UX 改善レポート（[report.md](../reports/ux-troubleshooting/report.md) の UXP-04）の提案を、実装の前に計画にする。追跡は Issue #558、関連は Issue #557（UXP-06）と Issue #579（機能追加の提案の追跡）。Issue #579 は「登録しなかったもの」で、機能追加で増える情報を Issue #555 と Issue #557 の材料にすると定めている（2.5）。

本書では、LLM に送る情報をまとめて **材料** と呼ぶ。材料の元は、インシデントの写し、タイムラインの手掛かり、紐付けたスナップショットの結果（PR B〜F）と、対象の状態・ストレージ・影響範囲・原因 VM（PR B2〜B4。**広げた材料** と呼ぶ）である。LLM が書く 3 つの区画（期間内に起きたこと、疑う順と根拠、次に確かめること）を **生成した文** と呼ぶ。コードの場所は `src/vcenter_event_assistant/`（バックエンド）と `frontend/src/`（画面）から書く。行番号は、改訂 6 の時点の main（5106c544）のものである。

## Context

現在のタイムラインは、障害パターン、最初の兆候、構成変更、平常との差を自動で抽出し、「原因は判定していません」と示している。LLM を使うには、「この範囲をチャットで分析」でチャットへ移り、質問を入力する必要がある（レポートの UXP-04）。

インシデントの内容は、現在 LLM に一切渡していない（[利用者ガイド](../userguide/incidents.md) の 62 行目「チャットには渡りません」）。

Issue #555 の決定（コメント、2026-12-08）と、本書の 13 章の決定（2026-12-08 は PR #597 で記録、2026-12-10 は本書の 13.16）は次のとおりである。本書はこれらを変えない。

- 使えるのは operator 以上。viewer には操作を出さない。
- 既定で有効にする。
- 送る内容は、送信の前にプレビューで確認できる。プレビューには、トークンと元の名前の対応表を画面にだけ出す（13.12）。見積もりのトークン数だけを出し、金額は出さない（13.10）。
- 生成した文は、インシデントと一緒にサーバーに保存する。インシデントの保持期間に合わせて消える（13.1）。viewer 以上が見られる（13.2）。インシデントの詳細と、チャットのタブの区画の両方から参照できる（13.3）。
- 匿名化の仕組みを広げて対応できる項目は LLM に渡す。匿名化で対応できない情報は渡さない。例外は設けない（13.4）。イベントの本文と手掛かりの本文は送らない（13.5）。件名と要約は送らない（13.6）。
- 対象を絞るかどうかを、送信の前に利用者が選べる。既定は絞らない（13.8）。
- 生成した文は、要約欄と経過（メモ）に写せる（13.11）。admin が 1 件ずつ削除できる（13.13）。
- イベントの種別（`event_type`）は、形を見ずにすべてそのまま送る（13.16 の U1）。
- 他の計画書で「LLM には渡さない」と決めていた情報（ストレージ、対象の状態、検知のまとまりのデータストア名）も、Issue #555 の生成に限り、匿名化して送る。材料の元は、タイムラインの応答と写しから広げる（13.16 の U2）。チャットとダイジェストには、引き続き渡さない。

## 1. 前提（コードで確かめたこと）

### 1.1 チャットの経路と、そのプレビュー

- `POST /chat` は operator 以上（`api/routes/chat.py:110`）。LLM が未設定なら 503（`chat.py:117-124`）。
- `POST /chat/preview` は `settings.effective_chat_preview_enabled` が偽なら 404（`chat.py:173-181`）。この設定の既定は None で、本番では無効（`settings.py:261-266`、`:522-527`）。
- 本番のプレビューは匿名化を強制するが（`chat.py:189-191`）、実際の送信は設定のとおりに動く（`services/chat/chat_llm_payload.py:395`）。つまり、チャットでは見た内容と送る内容がずれうる。
- 画面のプレビューは任意の操作で、押さなくても送れる（`frontend/src/hooks/useChatPanelController.ts:442-470`）。

本書の生成のプレビューは、この設定から切り離す（4 章）。

### 1.2 匿名化の仕組み（`services/llm/llm_anonymization.py`）

- 識別子として扱うキーは 5 つだけ（`_COLLECT_KEYS`、17〜23 行）。`entity_name`（entity）、`entity_moid`（moid）、`user_name` と `username`（user）、`vcenter_label`（vcenter）。値が文字列のときだけ集められ（`_collect_pairs`、156〜165 行）、同じ値は同じトークンになる。
- `LlmAnonymizer.token_for(category, value)`（57〜73 行）は、区分の名前を任意の文字列で受け、`__LM_{区分}_{連番}__` の形のトークンを返す。新しい区分（`device` など）は、このクラスを変えずに使える。`entity` の値が moid として登録済みなら `moid` の区分に寄せる（62〜63 行）。別名を同じトークンに結ぶ `share_token_with`（79 行）がある。
- 本文の置換（`anonymize_plain_text`、181〜236 行）は、キーが `message` の文字列にだけ働く（`_anonymize_node`、239〜252 行）。置換するのは、IPv4（25〜31 行）、登録済みの原文（2 文字以上）、既知の形式の moid（`_MOID_PATTERN`、40〜43 行。`naa.` などのデバイス ID には当たらない）。
- それ以外の文字列は、識別子キーでなければ **変換されずにコピーされる**（252 行）。
- vCenter 名は、キーとは別に登録する。`load_all_vcenter_anonymization_strings` は `vcenters` の今の名前と接続先だけを集める（`services/vcenter_labels.py:66-75`）。
- 逆変換は `deanonymize_text`（112〜120 行）。

チャットの `anonymize_chat_for_llm`（289〜333 行）は、JSON 全体を通すが、タイムラインは別に扱う。メトリクスの表題のホスト名だけをトークン化し、タイムラインの残りは変換せずに載せる。

### 1.3 今回送る材料は、チャットの材料とは別物である

チャットのタイムラインは、ダイジェストから作る別のモデルである（`services/chat/chat_incident_timeline.py:33-71`、`services/chat/chat_context_timeline_entries.py:105-173`）。本書の材料の根拠にはしない。

本書の材料の元は、次のとおり。

- タイムラインの応答 `IncidentTimelineViewResponse`（`api/schemas/incident_timeline_view.py:499-519`）と、その内部の型（132〜497 行）。組み立ては `services/incident_timeline_view.py`（2681 行）。
- インシデントの写しと状態（`db/models.py` の `Incident`（1185 行）、`IncidentEntry`（1210 行）、`IncidentDiagnosticRun`（1226 行）、`IncidentEvent`（1259 行）、`IncidentAlert`（1291 行）、`IncidentLog`（1320 行、Issue #548 で追加）、`IncidentSnapshot`（1358 行）と、紐付けたスナップショットの `IncidentTimelineManualSnapshot`（1160 行））。
- 広げた材料（PR B2〜B4）: `services/entity_state_views.py` の `get_entity_states`（307 行）、`get_entity_state_changes`（379 行）、`get_storage_mounts`（786 行）、`get_storage_paths`（962 行）、`get_expirations`（1228 行）、`services/storage_mapping.py` の `lookup_storage_device`（598 行）、`services/inventory_impact.py` の `get_inventory_impact`（445 行）、`services/top_vms.py` の `get_top_vms`（189 行）。どれも、対象（vCenter と moid）と、期間か時点を引数に取る。

タイムラインの要求（`IncidentTimelineViewRequest`、`api/schemas/incident_timeline_view.py:49-105`）には、インシデントの ID がない。期間（`from`、`to`）、vCenter、対象の絞り込み（`entity` と `entity_moid` を 1 つずつ）だけである。

### 1.4 インシデントの権限と書き込み

- 一覧・詳細・調査資料の出力は viewer（`api/routes/incidents.py:152`、`:223`、`:191`）。作成、編集、メモ、紐付けとその解除は operator（`:229`、`:265`、`:281`、`:324-383`）。インシデントの削除と経過の削除は admin（`:276`、`:301`）。
- 書き込みは `LockedIncident`（`routes/incidents.py:124-142`）を使う。`lock_incident` は `UPDATE ... RETURNING` で行をロックし、確定まで持ち続ける（`services/incidents.py:260-270`）。この関数は revision を変えず、値を据え置く。
- 書き込みの依存関係 `_incident_write_session`（`routes/incidents.py:85-87`、`WriteSession` は 91 行）は、リクエストの間ずっと 1 つのセッションを開く。LLM の呼び出しをこの形で行うと、トランザクションとロックを呼び出しの間ずっと持つ（4 章で避ける）。
- 認証の依存関係も、リクエストの間セッションを開いたままにする。`RequireOperator` が使う `get_current_principal` は `Depends(get_session)` でセッションを受け取り（`api/auth_deps.py:89-95`）、`get_session` はリクエストの終わりに確定する（`api/deps.py:20-37`）。診断のプレビューは、処理の前に `await session.commit()` で確定させている（`api/routes/diagnostics.py:371`）。調査資料の出力も、読み終えたら確定させてから生成する（`routes/incidents.py:211-213`）。明示的にセッションを開くには `session_scope`（`db/session.py:130-150`）を使う。`session_scope` は、例外が出ると rollback する（`:144-150`）。
- SQLite のエンジンは WAL を設定していない（`db/session.py:29-37`）。
- 経過（`IncidentEntry`）の `kind` は `note`、`change`、`link`、`diagnostic` の 4 つ（`api/schemas/incidents.py:16`）。DB の列は `String(16)` で、検査制約は無い（`alembic/versions/c2d3e4f5a6b7_add_incident_records.py:47-59`。後のマイグレーションも制約を足していない）。画面は `z.enum` で 4 つに限って読む（`frontend/src/api/schemas/incidents.ts:81`）。表示の名前は `frontend/src/panels/incidents/IncidentDetails.tsx:26`、調査資料の出力の名前は `services/incident_export.py:41`。調査資料の出力の概要の「メモ n 件」は `kind == "note"` だけを数える（`incident_export.py:92`）。
  - `note`: 利用者のメモ。`POST /incidents/{id}/entries` の本文は `body` だけで、上限は 4,000 字（`api/schemas/incidents.py:101-102`）。`kind="note"` を固定で入れる（`routes/incidents.py:292-294`）。上限 `MAX_NOTES`（1,000）は `kind == "note"` の行だけを数える（`:283-291`）。
  - `change`: 変えた項目ごとに「{項目}を「{前}」から「{後}」に変えました。」の文を、区切りなしでつなげて書く。項目の名前は `CHANGE_LABELS`（件名、状態、重大度、担当、要約、開始の時刻。`services/incidents.py:109-112`）。状態の値は `STATUS_LABELS`（`:113`）の名前、時刻は ISO の形、None は「未設定」（`_change_value`、`:309-316`）。要約の変更は「要約を更新しました。」とだけ書く（`:277-306`）。
  - `link`: 紐付けの件数を、定型の文と数で書く（`services/incidents.py:501-522`）。紐付けを外したときは「{種類} 1 件の紐付けを外しました。」（`routes/incidents.py:362-365`）。
  - `diagnostic`: 「診断「コマンドの題」をホスト名で実行した（結果）」の形（`services/diagnostics/runs.py:420-429`）。
- 経過の削除（admin）は、行を残して `body` を空にし、`deleted_by`、`deleted_at` を入れる（`routes/incidents.py:301-314`）。
- 書いた人の名前は、経過・作成・更新では `incident_actor_name` の「表示名（ユーザー名）」の形（`routes/incidents.py:105-113`）、診断の `run_by` は表示名だけ（`services/diagnostics/runs.py:411`）。
- 要約欄の上限は 20,000 字（`api/schemas/incidents.py:28`）。
- 監査: `auth/audit.py:22` の `audit(event, *, level, **fields)`。診断の `commit_audit`（`api/diagnostics_audit.py:10-19`）は、イベント名の前に `diagnostics.` を固定で付けるため、そのまま使わない。

### 1.5 保持期間

- インシデント: `incident_retention_days` の既定は 90（`settings.py:162-166`）。解決から経った分を `purge_old_incidents` が削除する（`services/ingestion.py:372-379`、0 は無効）。ガイドの「既定 90 日」と一致する（`docs/userguide/incidents.md:60`）。
- イベントと通知の行: `event_retention_days` の既定は 7（`settings.py:124-128`）。ログの行も既定 7 日（`log_retention_days`、129 行）。写しは行の保持と独立に残る（`incidents.md:29`、`:33`）。
- 写しを外すと（紐付けを外す）、その写しは削除される（`incidents.md:29`、`:33`）。
- 取り込みの間隔: イベントは既定 120 秒ごと、メトリクスは既定 300 秒ごと（`settings.py:54-55`）。取り込まれる行の `occurred_at` は取り込みの時刻より前であり、コレクタが止まっていた後は、さらに古い時刻の行がまとめて入る。

#### 1.5.1 タイムラインの API の制約

- 要求の `vcenter_id` は 1 つか、指定なし（全 vCenter）だけ（`api/schemas/incident_timeline_view.py:56`）。
- 期間は 90 日まで。超えると検証で弾かれる（`normalize_time_span`、`:31-46`。`:104` で呼ぶ）。
- 対象の絞り込みは、`entity`（名前）と `entity_moid` を 1 つずつだけ受ける。`entity_moid` には `vcenter_id` が要る（`:57-62`、`:102-103`）。`entity_moid` で絞ると、関連する対象として一致したイベントも入る（`items[].entity_match` が `related`。`:183-192`）。ログは `entity_moid` だけでは除かれ、`entity` を一緒に渡すとログの `host` と名前の完全一致で絞る（`services/incident_timeline_view.py:2516-2531`）。
- 組み立ての関数は `build_incident_timeline_view(session, body, owner_key=...)`（`services/incident_timeline_view.py:883`）。集計の枠（全体と利用者ごとの同時実行数）を取り、空きが無ければ 503 を返す（`timeline_aggregation_slot`、`:859-880`）。枠は呼び出しごとに取って返すので、順に呼べば同じ利用者でも続けて呼べる。行数の上限を超えると 422 を返す（`:916-920`）。
- 警報の手掛かり（`IncidentTimelineAlarmClues`）は、要求に `alarm_interval_id` が要る（`api/schemas/incident_timeline_view.py:522-536`）。
- 保存した結果の `highlights.detected_pattern_rows` は、この欄を足す前に保存した結果では None（`:454-461` の説明）。

### 1.6 フロントの現状

- `GET /config` は、LLM の設定の有無も機能の有効・無効も返さない（`api/routes/config.py:25-39`）。フロントは `frontend/src/hooks/useAppConfig.ts` で読む。
- チャットのタブの表示は `hasRole('operator')` で出し分けている（`frontend/src/App.tsx:127`）。
- 送信前のプレビューの部品 `ChatPromptPreviewModal` は、引数が `ChatPreviewResponse` で、チャット専用である（`frontend/src/panels/chat/ChatPromptPreviewModal.tsx:30-35`）。
- 画面の書き込みの規則（`docs/development/frontend.md:183-200`）: 一度送ると取り消せない要求には、二重送信の防止と、応答が不確かなときの扱いを決める。何も変えない POST は `apiQuery`、変更の要求は `apiPost`（`:198-200`）。一覧は `useListLoad` と `ListState`（`frontend.md:172`）。
- 根拠のリンク先: タイムラインの一覧の行は `id="timeline-item-<項目の ID>"` と `data-item-id` を持ち（`frontend/src/panels/timeline/TimelineItemList.tsx:41-43`、`:120`）、`revealItem` でその行へ移れる（`TimelinePanel.tsx:841-850`）。インシデントの詳細の写しの行は `id="incident-<インシデント ID>-event-<写しの ID>"`（`alert`、`log` も同じ形）を持つ（`IncidentDetails.tsx:279`、`:296`、`:315`）。

### 1.7 LLM の呼び出し

- LLM の種類は `openai_compatible`、`gemini`、`copilot_cli`（`settings.py:11`）。
- 用途の種類は `digest` と `chat`。定義は `services/llm/llm_profile.py:10` と `services/llm/llm_factory.py:13` の 2 か所にある。実行の種類は `period_chat` と `digest`（`services/llm/llm_tracing.py:14`）。
- LangSmith のトレースが有効なとき（`langsmith_tracing_enabled` と API キーがあり、モックでないとき）、呼び出しにトレーサーを付け、入力と出力を LangSmith に送る（`services/llm/llm_tracing.py:45-60`）。metadata には `vcenter_id` などを入れている（`:39-41`）。
- 時間切れ: `llm_chat_timeout_seconds` の既定は None で（`settings.py:889`）、未設定ならダイジェストの `llm_digest_timeout_seconds`（既定 60 秒、`settings.py:883`）に落ちる（`services/llm/llm_profile.py:103-107`）。実際の値は `resolve_llm_profile(settings, purpose="chat").timeout_seconds` で得る。
- `with_structured_output` を使う箇所はない。`bind_tools` は WEB 検索だけ（`services/chat/chat_web_search.py:165`）。
- copilot_cli は LangChain の ChatModel を使わず、1 本の文字列のプロンプトで呼ぶ（`services/llm/llm_factory.py:40-44`、`services/llm/copilot_cli_llm.py`）。
- モック（`mocks/mock_llm.py:75-77`）は固定の文を返す。モックのモードと E2E では、JSON を期待する検証で必ず捨てられる。

### 1.8 漏れを止めるテスト（`tests/test_storage_nfs_not_exported.py`）

- `GUARDED`（104〜117 行）に挙げたパッケージ（`services.llm`、`services.chat`、`services.digest`、`services.incident_timeline_view`、調査資料の出力、通知、監査など）から import を推移的にたどり、状態の表・対応の表を読むモジュール（`READERS`、83〜91 行。`services.entity_state_views`、`services.storage_mapping` など）に届かないことを確かめる。
- 名前の照合（`PATTERN`、30〜35 行）で、状態の表・`storage.nfs`・状態を読む関数の名前を参照してよいモジュールを `ALLOWED`（37〜54 行）に固定している。
- `services.event_patterns.group_relations`（データストアの名前を読む）は、`VETTED_READERS`（65〜72 行）に挙げた入口からだけ届いてよい。新しい入口から届くとテストが落ちる。
- `device_datastores` の名前を書いてよいモジュールは `DEVICE_DATASTORES_ALLOWED`（76〜81 行）に限る。
- このテストが見るのは、`GUARDED` のパッケージの下のモジュールだけである。
- タイムラインの応答の型（`api/schemas/incident_timeline_view.py`）が import するのは、型の定義（`api.schemas.base`、`api.schemas.inventory`、`services.event_patterns.definitions`）だけである（7〜17 行）。`group_relations` には届かない。
- 「LLM には渡さない」と書いた説明が、型とモジュールにある: `device_datastores` の型の説明（`api/schemas/incident_timeline_view.py:320-325`）、`group_relations.py:282`、`api/schemas/inventory.py:405`（NTP サーバー）、`services/storage_mapping.py:7`、`:615`、`:812`、このテストの冒頭の説明（1〜19 行）と `VETTED_READERS` の説明（56〜64 行）。

本書のモジュールをこのテストにどう載せるか、説明をどう直すかは、9.1 と 10 章に書いた（設計）。

### 1.9 プラグインと収集が入れる文字列

- プラグインの入力の型は、イベントの `event_type`（必須の文字列）、`severity`、`entity_type`（`packages/plugin-api/src/vcenter_event_assistant_plugin_api/__init__.py:117-130`）と、ログの `severity`（`:149-159`）を、任意の文字列で受ける。上限は長さだけ（`limits.py:33` の `MAX_EVENT_TYPE` = 512、`:35` の `MAX_SEVERITY` = 64、`:39` の `MAX_EVENT_ENTITY_TYPE` = 256）。
- プラグインの宣言（`CollectorManifest`、`__init__.py:100-113`）は、メトリクスの定義（`metric_definitions`）は持つが、イベントの種別を宣言する欄は無い。
- vSphere のイベントは、`eventTypeId` があればその値を種別に使い、無ければ型の名前を使う（`collectors/events.py:109-115`）。重大度は小文字にそろえる（`:141-143`）。
- 遠隔のログのコレクタの組み込みの種類は、ESXi の `vmkernel`、`hostd`、`vpxa` と、vCenter の `vpxd`（`packages/remote-log-collector/src/vea_remote_log_collector/config.py:8-13` の `PRESETS`）。重大度は `LEVEL`（`parser.py:7`）の語を小文字にし、`warn` を `warning` にそろえる（`:50-56`）。
- ライセンスのキー（`licenseKey`）は、収集で照合に使うだけで、状態の表に保存しない（`collectors/entity_state.py:1817-1821`）。証明書の `subject` と `issuer` も保存しない（`:1478-1483`）。

## 2. 匿名化の調査（送る欄の許可リスト）

### 2.1 方式

JSON 全体に匿名化をかけて送る方式は採らない。1.2 のとおり、変換されるのは `message` と 5 つの識別子キーだけで、それ以外の文字列は素通りするためである。

代わりに、材料を組み立てる関数が、送る欄を **許可リスト** で選んで送信用の構造を作る。許可していない欄は、構造に入れない。欄ごとの区分は次の 3 つ。

| 区分 | 扱い | 例 |
|---|---|---|
| 識別子（I） | 値の全体を、区分ごとのトークンに置き換える（`token_for`）。同じ値は同じトークンになる | 対象名、moid、vCenter 名、ホスト名、デバイス ID、データストア名、人名 |
| そのまま（P） | 数値、真偽、時刻と、出どころを示せる文字列（下の総則）だけ | 重大度（型の Literal）、件数、時刻、障害パターンの題と説明（コードの定数） |
| 送らない（N） | 欄ごと入れない | 件名、要約、本文、経過のメモ、機器の出力、内部の ID |

区分を決める規則:

- **値の全体が 1 つの名前か ID である欄は I にする。** 匿名化の仕組み（全体の置換）で対応できるため、決定のとおり渡す。人名も I にする（Issue #555 の 2 つ目のコメントは、担当とメモを書いた利用者の名前を、匿名化できるものとして渡す対象にしている）。
- **自由記述や、複数の値を含む文は N にする。** 登録した名前だけの置換では、登録していない固有名が残る。決定のとおり、渡さない（例外なし）。
- **内部の ID（行の ID、外部キー、ハッシュ）は N にする。** 材料の中では、リクエストごとに振る短い ID（`E1`、`A2` など）で指す（5.3）。
- **P の文字列の欄の総則（2026-12-10 の追補）。** P にできる文字列の欄は、値が次の 3 つの出どころのどれかであることを、コードで示せるものだけにする。
  1. **型の列挙**: 材料を組み立てるときに使う pydantic の型の `Literal`（か `Enum`）の欄。型が値を検査するので、DB や保存した結果から読み直しても一覧の外の値は入らない。
  2. **コードの定数**: コードの中の定数の表から、材料を組み立てるときに引いた値（障害パターンの題と説明、構成変更の名前、状態のキーの名前、組み込みの診断コマンドの題）。**応答や DB に入っている値をそのまま送らず、鍵（`pattern_id`、`kind`、`key`、`command_ref`）を一覧で確かめてから、今のコードの表から引き直して送る。**
  3. **サーバーの定型**: サーバーが組み立てた定型の文を、正規表現の全体一致で読み、列挙の値だけを取り出したもの（経過の `change` と `link`。2.2）。
- **それ以外の文字列（収集した値、プラグインの値、切り詰めただけの値、DB の文字列の列に入っている値）は、どの応答のどの欄を通っても、一覧の規則（一覧に有る値だけ P。無ければ N）か I か N にする。迷えば N。** 同じ値が別の応答の別の欄を通って出るとき（例: ホストの証明書の `status` が、`host.certificate` の値と `ExpirationItem.certificate_status` の両方に出る）も、欄ごとに同じ規則を当てる。サーバーが書いた値でも、DB の文字列の列（型の `Literal` で検査されない列）から読むものは、コードの列挙の型か定数の集合を一覧にして、一覧の規則で検査する。
- **形の検査（正規表現）だけを通った値は P にしない。** `vmnicN`・`vmkN`・`vmhbaN` のような形の値も、利用者の入力か収集した値なので、I（区分 `nic`、`adapter`）にする。
- **例外は `event_type` だけ**（利用者の決定。13.16 の U1。下の項）。
- **プラグインや外部が任意の文字列を入れられる欄**（`metric_key`、`log_kind`、イベントの `severity`・`entity_type`、ログの `severity`。1.9）は、組み込みの値の一覧に有る値だけ P にし、無い値は N にする。一覧は 2.1.1。
- **イベントの種別（`event_type`）は、例外として扱わず、利用者の決定（13.16 の U1）により、形を見ずにすべてそのまま P で送る。** プラグインは宣言なしに 512 字までの任意の文字列を入れられ（1.9）、vSphere の `eventTypeId` も外部の製品が付けうる。プレビューと利用者ガイドに、種別はそのまま送ること、プラグインや他社の製品が入れた文字列も含むことを書く（4.1、7.4）。
- **定型の文は、正規表現で全体が一致したものだけを読む。** 一致しない値は N（経過の `link` と `change` の本文。2.2）。
- **どの規則にも当てはまらない値は N にする。** 診断の引数で 4 つの型のどれにも全体一致しない値、型として読めないスナップショットの結果などがこれにあたる。

I の区分（`token_for` に渡す名前）は、既存の `entity`、`moid`、`user`、`vcenter` に、次を足す。チャットの関数（`_COLLECT_KEYS`、`anonymize_chat_for_llm`）は変えない（9.2）。

| 区分 | 値 |
|---|---|
| `host` | ホスト名。種類がホストの対象の名前（`entity_type` が `HostSystem` か、ログの `host`）、ログの `host`、診断の接続先、マウントと LUN のホスト名。**ホスト名は、欄によらずこの 1 つの区分にそろえる**（同じホストが別のトークンにならないように） |
| `device` | ストレージのデバイス ID（NAA など） |
| `datastore` | データストア名 |
| `ip` | 診断の引数の IPv4 |
| `sensor` | センサーの名前 |
| `ntp` | NTP サーバーの名前 |
| `license` | ライセンスの名前とエディションのキー |
| `path` | ストレージのパスの名前 |
| `nfs_server`、`nfs_path` | NFS のサーバーの名前と、輸出のパス |
| `command` | カスタムの診断コマンドの題 |
| `nic` | 診断の引数の `vmnicN`・`vmkN` |
| `adapter` | ストレージのアダプタの名前（`vmhbaN`） |

区分 B（本文の中の名前だけを置換して送る）は、13.5 の決定（本文を送らない）により、材料には無い。このため置換の辞書は、識別子の欄のトークン化と、生成した文の逆変換にだけ使う。

#### 2.1.1 組み込みの値の一覧

一覧はアプリの中に定数で持ち、出どころとの一致をテストで固定する（9.1）。

| 欄 | 一覧 | 出どころ |
|---|---|---|
| イベントの `severity`（写しの `IncidentEvent.severity`） | `error`、`warning`、`info`、`user` | vSphere の `EventSeverity` を小文字にした値（`collectors/events.py:141-143`）。一覧はアプリに写す |
| `entity_type`（写し、タイムライン、検知、構成変更、状態の変化） | アプリのコレクタと組み立ての関数が書く値（vSphere の管理対象の型の名前と、ログの項目の `host`（`services/incident_timeline_view.py:215`）） | PR B で、書く箇所から一覧を作る（14 章） |
| ログの `severity`（`IncidentLog.severity`） | `panic`、`critical`、`error`、`warning`、`info`、`debug`、`verbose` | `parser.py:7`、`:50-56`（`warn` は `warning` にそろえる） |
| `log_kind` | `vmkernel`、`hostd`、`vpxa`、`vpxd` | `PRESETS`（`config.py:8-13`）。別のパッケージにあるので、アプリに写し、`PRESETS` と一致することをテストで固定する |
| `metric_key` | 組み込みのメトリクスのキー | アプリの定義 |
| 広げた材料の列挙の欄（`datastore_type`、`inaccessible_reason`、マルチパスの `policy`、証明書の `status` など） | vSphere の列挙の値 | PR B2〜B4 で、欄ごとに一覧を作る |
| DB の文字列の列に入るサーバーの列挙（インシデントの状態と重大度、経過の種類、通知の水準・状態・種類、診断の種類・製品・結果・エラーの符号、スナップショットの種類、状態のキー、構成変更の種類、障害パターンの ID、診断コマンドの ID と引数の名前、収集が書く定数（`vm.tools`・`vm.heartbeat` の `reason`、`host.hardware_status` の `category`、`vcenter.license` の `target`・`expiration`、`vcenter.certificate` の `source`）） | 型の `Literal` か、コードの定数の集合 | `IncidentStatus`、`IncidentLevel`・`EntryKind`（`api/schemas/incidents.py:15-16`。`llm` を足す）、通知の水準（`api/schemas/alerts.py:24`）と `AlertRuleType`（`:17`）、通知の状態（`firing`・`resolved`・`stale`。`db/models.py:1088` の注記と、`stale` を書く `services/alerting/alert_eval_metric.py:136`。材料の側の定数 `ALERT_STATES` に持ち、`services/alerting` の下で状態に書く値を洗うテストで一致を固定する。書く側の定数にはしていない）、`Product`・`ErrorCode`（`services/diagnostics/ssh.py:22-23`）、診断の種類と結果（`api/schemas/diagnostics.py:114`、`:126`）、スナップショットの種類（`api/schemas/chat.py:305`）、`ENTITY_STATE_RULES` のキー、`CONFIG_CHANGE_LABELS` のキー、組み込みの障害パターンの定義、診断のカタログ。一覧は型と定数から自動で作る（9.1） |

重大度は、タイムラインの項目ではすでに正規化した `level`（`TimelineLevel`、`api/schemas/incident_timeline_view.py:20`）を P で送る。写しの `severity` は、一覧に有る値だけを送る。

### 2.2 インシデントの写しの欄ごと

| モデルと欄 | 区分 | 理由 |
|---|---|---|
| `Incident.started_at`、`resolved_at`、`created_at`、`updated_at` | P | 要約の骨組み |
| `Incident.status`、`level` | 一覧の規則（`IncidentStatus`、`IncidentLevel`） | DB の文字列の列から読むため（2.1 の総則） |
| `Incident.title`（件名）、`summary`（要約） | N | 13.6 の決定。自由記述 |
| `Incident.assignee`、`created_by`、`updated_by` | I（user） | 人名。値の全体を置き換える |
| `Incident.id`、`revision` | N | 内部の値 |
| 写しと経過のすべての表の `id`、`incident_id`（`IncidentEntry`、`IncidentEvent`、`IncidentAlert`、`IncidentLog`、`IncidentDiagnosticRun`、`IncidentSnapshot`） | N | 内部の ID と外部キー。写しの `id` は根拠の参照（5.3）に使うが送らない |
| `IncidentEvent.event_type` | P（すべて。13.16 の U1） | 2.1 |
| `IncidentEvent.severity`、`entity_type` | 一覧（2.1.1）に有れば P、無ければ N | プラグインが任意の文字列を入れられる（1.9） |
| `IncidentEvent.notable_score`、`occurred_at`、`added_at` | P | 数値、時刻 |
| `IncidentEvent.entity_name` | I（`entity_type` が `HostSystem` なら host、それ以外は entity） | 値の全体を置き換える |
| `IncidentEvent.entity_moid`（moid）、`vcenter_name`（vcenter）、`user_name`、`added_by`（user） | I | 値の全体を置き換える。`vcenter_name` は写しの値そのものを登録する（2.6） |
| `IncidentEvent.message`、`user_comment` | N | 13.5 の決定（本文）。`user_comment` も自由記述 |
| `IncidentEvent.event_id`、`vcenter_id`、`collector_id`、`vmware_key` | N | 内部の ID |
| `IncidentAlert.occurred_at`、`added_at` | P | 時刻 |
| `IncidentAlert.alert_level`、`state`、`rule_type` | 一覧の規則（通知の水準の `Literal`、状態の定数（`firing`・`resolved`・`stale`）、`AlertRuleType`） | DB の文字列の列（`db/models.py:1307-1309`）から読むため |
| `IncidentAlert.rule_name` | N | 利用者が付けたルールの名前。自由記述 |
| `IncidentAlert.entity_moid`（moid）、`vcenter_name`（vcenter）、`added_by`（user） | I | 同上 |
| `IncidentAlert.context_key` と `entity_name`（共通の対象の鍵の通知） | `context_key` を `parse_event_pattern_context_key` と `parse_event_pattern_scope`（`services/alerting/alert_eval_common.py:47`、`:79`）で読めたら、`scope_kind` を P（読み取りの関数が返す `cluster`・`device` の定数。サーバーの定型）、値を I（`cluster` なら moid、`device` なら device）で送る。`entity_name` の末尾の「（ホスト n 台）」が全体一致で読めたら、n を P で送る。`entity_name` と `context_key` そのものは送らない | 写しの `entity_name` は「クラスタ cl01（ホスト 16 台）」「デバイス naa…（ホスト n 台）」の形（`services/alerting/alert_eval_event_pattern.py:188`、`alert_entity_resolution.py:321-328`、写すのは `services/incidents.py:399-401`）。全体を 1 つのトークンにすると、タイムラインの `scope.*` のトークンと結び付かず、台数も消える |
| `IncidentAlert.entity_name`（上以外の通知） | I（host か entity。`IncidentEvent.entity_name` と同じ規則。種類が分からなければ entity） | 値の全体を置き換える |
| `IncidentAlert.context_key`（上以外の通知） | N | 内部のキー（`services/alerting/alert_eval_common.py:92-94`） |
| `IncidentAlert.alert_history_id`、`rule_id`、`vcenter_id` | N | 内部の ID |
| `IncidentAlert.condition`、`stage` | N | 対象を列に持つ通知の、イベントの種別か条件の ID と、段（Issue #576 の PR B1c で追加）。DB の文字列の列で、一覧が無い |
| `IncidentLog.log_kind` | 一覧（2.1.1。`vmkernel`、`hostd`、`vpxa`、`vpxd`）に有れば P、無ければ N | プラグインが任意の値を宣言できる |
| `IncidentLog.severity` | 一覧（2.1.1）に有れば P、無ければ N | 1.9 |
| `IncidentLog.occurred_at`、`collected_at`、`effective_at`、`message_truncated`、`added_at` | P | 時刻、真偽 |
| `IncidentLog.host`（host）、`vcenter_name`（vcenter）、`added_by`（user） | I | 値の全体を置き換える。`host` が IPv4 でも同じ |
| `IncidentLog.message` | N | 13.5 の決定（ログの本文も本文として扱う） |
| `IncidentLog.log_id`、`vcenter_id`、`collector_id`、`source_id`、`file_generation`、`byte_offset` | N | 内部の ID と位置 |
| `IncidentEntry.created_at`、`deleted_at` | P | 時刻 |
| `IncidentEntry.kind` | 一覧の規則（`EntryKind` と `llm`） | DB の列に検査制約が無い（1.4） |
| `IncidentEntry.author`、`deleted_by` | I（user） | 人名 |
| `IncidentEntry.body`（`kind` が `note`、`diagnostic`、改訂 6 で足す `llm`） | N | 自由記述。`diagnostic` にはコマンドの題とホスト名が文に入る（1.4）。診断の内容は、診断の実行の構造の欄から送る |
| `IncidentEntry.body`（`kind` が `change`） | 本文を送らない。状態・重大度・開始の時刻の文だけを正規表現で読み、`{field, from, to}` の構造で P として送る（値は `STATUS_LABELS` の名前、`IncidentLevel` の値、ISO の時刻か「未設定」に限る）。「要約を更新しました。」は `{field: summary}` として送る。件名と担当の文は捨てる。サーバーは文を「状態・重大度・要約・開始の時刻・件名・担当」の順に書く（PR B-b で順を変えた。`services/incidents.py` の `CHANGE_LABELS`）。読むときは先頭から定型の文を順に読み、件名か担当の文に当たったら、そこから後ろは読まない。読み終えた残りが空でも件名・担当の文の始まりでもなければ、何も送らない。順を変える前の行（件名の文が先頭、担当の文が要約より前）は、件名か担当の文より後ろの変化を送らない | 状態の変化は、この本文にしか残らない（1.4）。件名と担当の値は「」や 。を禁じていないので、値に定型の文を書かれると区切りが一意に決まらない。自由記述の文を末尾に置くことで、その前の定型の文は偽れず、すべて読める |
| `IncidentEntry.body`（`kind` が `link`） | 本文の全体が、定型の文（「{種類} n 件を追加しました。」「n 件は{理由}。」「{種類} 1 件の紐付けを外しました。」。種類と理由は定数の一覧）のつながりに一致したときだけ P。一致しなければ N | DB の値なので、形を確かめてから送る（`services/incidents.py:501-522`、`routes/incidents.py:362-365`） |
| `IncidentDiagnosticRun.executed`、`exit_status`、`elapsed_ms`、`started_at`、`finished_at`、`stdout_truncated`、`stderr_truncated`、`ssh_port` | P | 数値、真偽、時刻 |
| `IncidentDiagnosticRun.command_kind`、`product`、`status`、`error_code` | 一覧の規則（`builtin`・`custom`、`Product`、結果の `Literal`、`ErrorCode`） | DB の文字列の列（`db/models.py:1234-1250`）から読むため |
| `IncidentDiagnosticRun.command_ref`、`command_title` | 組み込みのコマンド（`command_kind` が `builtin`）は、`command_ref` を一覧の規則（カタログの ID）で確かめ、題は DB の `command_title` を使わず、今のカタログから引き直して P で送る（コードの定数）。カタログに無い ID は両方 N。カスタムは `command_title` を I（command）、`command_ref` を N | 組み込みの題はカタログの定数。DB の値をそのまま送らない（2.1 の総則） |
| `IncidentDiagnosticRun.params` | 組み込みのコマンドは、カタログの引数の型で区分を決める。カスタムのコマンドは値の形で型を決める。型ごと: `vmnic`・`vmk` は I（nic）、`ipv4` は I（ip）、`device` は I（device）。どの型にも全体一致しない値は N。キーは組み込みのコマンドだけ、カタログの引数の名前の一覧の規則で P、カスタムは送らない（値だけを並べる） | 引数は 4 つの型のどれかに全体一致する値に限られる（`services/diagnostics/catalog.py:14-19`、`:70-76`）。保存した行には型が無い |
| `IncidentDiagnosticRun.host_name`、`ssh_host`（host）、`ssh_username`、`run_by`（user） | I | 値の全体を置き換える |
| `IncidentDiagnosticRun.command_line`、`stdout`、`stderr` | N | 機器の出力と、引数を埋め込んだ文。固有名の位置が決まらない |
| `IncidentDiagnosticRun.target_id` | N | 内部の ID |
| `IncidentSnapshot.added_at` | P | 紐付けた時刻 |
| `IncidentSnapshot.added_by` | I（user） | 人名 |
| `IncidentSnapshot.snapshot_id` | N | 内部の ID（紐付けたスナップショットの行を指す） |
| `IncidentTimelineManualSnapshot.from_time`、`to_time`、`timestamp_utc`、`created_at` | P | 期間、時刻 |
| `IncidentTimelineManualSnapshot.snapshot_kind` | 一覧の規則（`manual`・`auto`） | DB の文字列の列（`db/models.py:1171`） |
| `IncidentTimelineManualSnapshot.result_payload` | タイムラインの応答と同じ型（保存時の `POST /api/incident-timeline/view` の結果。`db/models.py:1175-1178`）なので、2.3 の表で欄を選ぶ。型として読めない結果は材料に入れず、プレビューに「読めなかった保存の結果 n 件」と出す | 材料に入れる範囲は 3.3 |
| `IncidentTimelineManualSnapshot.operator_note`、`trigger_evidence`、`graph_context`、`build_request_payload`、`view_request_payload` | N | 自由記述（自動のスナップショットでは、ルール名とキーが入る。`services/incident_timeline_snapshot.py:93-106`）、画面の状態、要求の写し |
| `IncidentTimelineManualSnapshot.id`、`trigger_id` | N | 内部の ID |

経過のメモと診断の出力について: Issue #555 の 2 つ目のコメントは、どちらも匿名化できれば渡す対象に挙げている。しかし、どちらも自由記述と機器の出力で、登録した名前だけの置換では登録していない固有名が残る（13.5 a と同じ理由）ため、N のままにする（13.16 の U3）。

### 2.3 タイムラインの手掛かり（`IncidentTimelineViewResponse`）の欄ごと

`api/schemas/incident_timeline_view.py` の型による。保存した結果（3.3）も同じ型で読み直すので、`Literal` の欄は型が検査する。型が `str` の欄は、2.1 の総則で扱う。欄は一つずつ分類し、分類表はテストで全欄を確かめる（9.1）。手掛かりの `title` と `detail` の出どころは、14 章の「確かめたこと」に書いた。`entity_type` の欄はどの型でも 2.1.1 の一覧の規則、`entity_name` の欄は 2.2 の `IncidentEvent.entity_name` と同じ規則（ホストなら host、それ以外は entity）による。

| 型と欄 | 区分 | 理由 |
|---|---|---|
| 応答の `from_utc`、`to_utc`、`anchor_utc`、`bucket_seconds`、`total_items`、`truncated`、`config_change_items_total`、`config_change_items_shown`、`config_change_items_truncated` | P | 期間と件数 |
| 応答の `omitted_sources[]`（`source`、`reason`） | P | 列挙 |
| `overview[]`（`IncidentTimelineOverviewBucket`）の全欄 | P | 件数と時刻 |
| `items[]`（`IncidentTimelineViewItem`）の `id` | N（材料の短い ID に置き換える） | 内部の値 |
| `items[].title` | N（種別と件数、`ref` の欄から作る） | 通知はルール名、ログはホスト名を含む文 |
| `items[].detail` | N | 13.5 の決定。メトリクスの `detail` は数値だけの文だが、同じ値を `ref` の欄（P）で送る |
| `items[].kind`、`timestamp_utc`、`end_utc`、`level`、`score`、`count`、`entity_match` | P | 型の `Literal`、時刻、数値 |
| `items[].config_change_kind` | 一覧の規則（`CONFIG_CHANGE_LABELS` のキー） | 型は `str`。組み立てでは定数の表から引く（`rules/config_changes.py:242-244`）が、保存した結果から読み直すため |
| `items[].entity_type` | 一覧の規則（2.1.1） | 1.9 |
| `items[].entity_name` | I（ログの項目は `row.host` なので host。`services/incident_timeline_view.py:2605-2606`） | 値の全体を置き換える |
| `items[].vcenter_name` | I（vcenter） | 同上 |
| `items[].vcenter_id` | N | 内部の ID |
| `items[].ref.event_type` | P（すべて。13.16 の U1） | 2.1 |
| `items[].ref.scope_kind`、`threshold_pct`、`peak_value`、`peak_at_utc`、`sample_count`、`continues_from_before`、`continues_after` | P | 型の `Literal`、数値、時刻 |
| `items[].ref.alert_rule_type`、`alert_state` | 一覧の規則（`AlertRuleType`、通知の状態の定数） | 型は `str`。DB の通知の行の文字列をそのまま写している（`services/incident_timeline_view.py:2136-2137`） |
| `items[].ref.metric_key` | 一覧の規則（2.1.1） | コレクタのプラグインが足すキーは任意の文字列になりうる |
| `items[].ref.entity_moid` | I（moid） | 値の全体を置き換える |
| `items[].ref.scope_value` | I（`scope_kind` が `cluster` なら moid、`device` なら device） | 共通の対象の鍵の値（クラスタの moid かデバイス ID。`services/alerting/alert_eval_common.py:79-89`） |
| `items[].ref.alert_rule_name` | N | 利用者が付けた名前 |
| `items[].ref.event_id`、`alert_history_id`、`alert_rule_id`、`log_id` | N | 内部の ID |
| `highlights.first_signal` | `items[]` と同じ | 型が `IncidentTimelineViewItem` |
| `highlights.top_entities[]`（`IncidentTimelineTopEntity`） | `entity_name`（host か entity）、`entity_moid`（moid）、`vcenter_name`（vcenter）は I。`entity_type` は一覧の規則。`item_count`、`first_seen_utc` は P。`vcenter_id` は N | 出来事の多い対象 |
| `highlights.new_event_types[]`（`IncidentTimelineNewEventType`） | 全欄 P（`event_type` は 13.16 の U1 の例外。`count`、`first_seen_utc`、`max_score`、`member_count`） | 種別名と数値 |
| `highlights.new_log_patterns[]`（`IncidentTimelineNewLogPattern`） | `vcenter_name` は I（vcenter）、`hosts` は要素ごとに I（host）。`template`、`pattern_key` は N（ログの本文から作る）。`log_kind` は一覧の規則。`count`、`max_severity_rank`、`first_utc`、`first_seen_at`、`warning_first_seen_at` は P。`vcenter_id` は N | ログの型 |
| `highlights.log_patterns_warming_up[]` | `vcenter_name`（vcenter）、`host`（host）は I。`log_kind` は一覧の規則。`warmup_ends_at` は P。`source_id`、`vcenter_id` は N | 準備中の一覧 |
| `highlights.detected_pattern_rows[]`（単独の検知とまとまり。Issue #573） | 下の 3 行 | 障害パターンは、この欄から送る（3.3） |
| 同上の `kind`、単独の検知の `detection`（`IncidentTimelineDetectedPattern`） | `kind` は P。`detection` は `level`、`subject`（型の `Literal`）、`first_utc`、`last_utc`、`event_count` が P。`pattern_id` は一覧の規則（組み込みの障害パターンの ID）。`title`、`description` は応答の値を使わず、`pattern_id` から今の定義を引き直して P で送る（組み込みの 8 件すべてで文字列の定数。`services/event_patterns/definitions.py:50-`。型は `str` で、保存した結果から読み直すため。一覧に無い `pattern_id` は 3 つとも N）。`entity_type` は一覧の規則。`vcenter_name`（vcenter）、`entity_name`（host か entity）、`entity_moid`（moid）、`device_id`（device）は I。`event_ids`、`vcenter_id` は N | `device_id` は本文か引数から取り出したデバイス ID の形の値だけ（`services/event_patterns/detection.py:26-27`、`device_ids.storage_device_id`）。値の全体を置き換えられる |
| 同上の `group`（`IncidentTimelineDetectedPatternGroup`） | `pattern_id`、`title`、`description` は `detection` と同じ（一覧の規則と、定義からの引き直し）。`level`、`host_count`、`first_utc`、`last_utc`、`event_count`、`members_total`、`relations_observed_at`、`relations_status`、`relations_unobserved_hosts` は P。`vcenter_name` は I（vcenter）。`scope.kind` は P、`scope.moid` は I（moid）、`scope.name` は I（entity）、`scope.device_id` は I（device）。`members[]` は `detection` と同じ。`group_id`、`vcenter_id` は N | `group_id` は応答の中だけの値 |
| 同上の `group.candidate_datastores`、`group.device_datastores` | `total`、`stale` は P。`items[]` の `name` は I（datastore）、`moid` は I（moid） | 2026-12-10 の利用者の決定（13.16 の U2）で、匿名化して送る。Issue #573 の PR G の決定（LLM に渡さない）は、Issue #555 の生成に限って変わる（[detection-grouping](2026-12-09-detection-grouping.md) の PR G の項に注記した） |
| `highlights.detected_patterns[]`、`detected_patterns_total` | 送らない（重複）。ただし `detected_pattern_rows` が None の保存の結果では、こちらを単独の検知の行として送る（3.3） | `detected_pattern_rows` と同じ検知を、まとめずに並べた欄。両方送ると数が重なる |
| `highlights.detected_pattern_rows_total` | P | 数 |
| `highlights.omitted_patterns` | 要素ごとに一覧の規則（組み込みの障害パターンの ID） | 省いた障害パターンの `pattern.id`（`services/event_patterns/query.py:105-123`）。型は `list[str]` |
| `highlights.config_changes[]`（`IncidentTimelineConfigChange`） | `kind` は一覧の規則（`CONFIG_CHANGE_LABELS` のキー）。`label` は応答の値を使わず、`kind` から `CONFIG_CHANGE_LABELS` を引き直して P で送る（`services/incident_timeline_view.py:1549`）。`event_types` は P（13.16 の U1 の例外）。時刻、`event_count`、`diffs_total`、`diffs_first_success_at`、`diffs_multiple_targets` は P。`entity_type` は一覧の規則。`vcenter_name`（vcenter）、`entity_name`（host か entity）、`entity_moid`（moid）は I。`user_names` は要素ごとに I（user）。`event_ids`、`vcenter_id` は N。`diffs` は N | `diffs`（`IncidentTimelineConfigDiff`、`api/schemas/inventory.py:160-176`）の `old_value`、`new_value` は任意の値（ポートグループ名、MAC など）。`element` も要素の名前を含む |
| `highlights.unusual_event_types[]`（`IncidentTimelineUnusualEventType`） | `event_type`（13.16 の U1 の例外）、`count`、`band`（`BaselineBand` の全欄）、`hour_start_utc` は P。`vcenter_name` は I（vcenter）。`vcenter_id` は N | 平常より多い種別 |
| `highlights.unusual_metrics[]`（`IncidentTimelineUnusualMetric`） | `entity_name`（host か entity）、`entity_moid`（moid）、`vcenter_name`（vcenter）は I。`value`、`direction`、`band`、`hour_start_utc` は P。`metric_key` は一覧の規則。`vcenter_id` は N | 平常との差 |
| `highlights.unusual_log_hosts[]`（`IncidentTimelineUnusualLogHost`） | `host`（host）、`vcenter_name`（vcenter）は I。`error_count`、`band`、`hour_start_utc` は P。`vcenter_id` は N | 平常より多いホスト |
| `highlights` の状態と件数（`baseline_status`、`baseline_weeks`、`unusual_metrics_omitted`、`config_changes_total`、`config_change_counts`（キーは一覧の規則。`CONFIG_CHANGE_LABELS` のキーに無いキーの件数は送らない）、`config_changes_truncated`、`new_log_patterns_total`、`new_log_patterns_out_of_retention`、`log_patterns_backfill_pending`、`log_patterns_warming_up_total`、`unusual_*_total`） | P | 状態、件数、真偽 |
| 警報の手掛かり（`IncidentTimelineAlarmClues`、539〜599 行） | 材料に含めない（3.2）。含めるときの区分: `alarm_name` は N（vCenter の利用者が付けた名前）。`entity_moid`、`entity_name` は I。`from_utc`、`to_utc`、`anchor_utc`、件数、真偽、`member_scope`、`member_entity_types`、`member_omitted_reason` は P。`entity_type` は一覧の規則。`alarm_interval_id`、`vcenter_id` は N。`first_signal`、`member_first_signal`、`new_event_types`、`config_changes`、`omitted_sources` は上の区分に従う | 要求に `alarm_interval_id` が要り、インシデントからどの区間を選ぶかの規則が無い |

### 2.4 広げた材料の欄ごと（PR B2〜B4）

2026-12-10 の利用者の決定（13.16 の U2）で、他の計画書が「LLM には渡さない」と決めていた情報も、Issue #555 の生成に限り匿名化して送る。区分の規則は 2.1 と同じ。読み方（どの関数を、どの対象と期間で、何件まで）は 3.4。

#### 2.4.1 対象の状態（PR B2。`EntityStateItem`、`EntityStateChangeItem`、`ExpirationItem`）

| 型と欄 | 区分 | 理由 |
|---|---|---|
| `EntityStateItem.truncated`、`verified_at`、`carried_over` | P | 真偽と時刻 |
| `EntityStateItem.key`、`key_label` | `key` は一覧の規則（`ENTITY_STATE_RULES` のキー。`services/entity_state.py:141-`）。`key_label` は応答の値を使わず、`key` から `KEY_LABELS` を引き直して P で送る | 型は `str`。DB のキーの列から読む（`KEY_LABELS.get(row.key, row.key)` は、表に無いキーではキーそのものを返す） |
| `EntityStateItem.element` | 空の文字列なら P、それ以外は N | センサーは `{種類}/{名前}` か `id:{ID}`、ライセンスは割り当て先の ID を含む。名前は値の欄から I で送る |
| `EntityStateItem.value`（キーごとの許可リスト） | 下の行 | 値は JSON。キーごとに欄を選び、許可していない欄と、一覧に無いキーの値は送らない。値の形は、収集の正規化の関数を全部読んで確かめた（14 章）。entity-state の計画書の「状態の値は LLM に渡さない」（640 行目）は、Issue #555 の生成に限って変わる |
| `vm.power` の値 `{power_state}` | 一覧の規則（vSphere の電源の列挙） | `collectors/entity_state.py:222` |
| `vm.tools` の値 `{running, version, reason}` | `running` は一覧の規則（Tools の動作の列挙）。`reason` は一覧の規則（`POWERED_OFF`・`NOT_REPORTED` の定数）。`version` は文字列のままでは送らず、数字だけなら整数に直して数値として送り、それ以外は N | `:230-246`。`version` は Tools が報告する収集した値（2.1 の総則） |
| `vm.heartbeat` の値 `{status, reason}` | `status` は一覧の規則（ハートビートの色の列挙）。`reason` は一覧の規則（定数） | `:235`、`:251-254` |
| `vm.snapshots` の値 `{count, oldest_created_at}` | P | 数と時刻（`:204-207`） |
| `host.boot` の値 `{boot_time}`、`host.maintenance` の値 `{in_maintenance}` | P | 時刻と真偽（`:288`、`:295`） |
| `host.connection` の値 `{connection_state}`、`host.overall_status`・`datastore.overall_status` の値 `{status}` | 一覧の規則（接続の状態と、全体の状態の色の列挙） | `:273`、`:284`、`:305` |
| `host.time` の値 `{skew_seconds, round_trip_seconds, uncertainty_seconds, exceeds, threshold_seconds}` | P | 数値と真偽（`measure_skew`、`:1149-1155`） |
| `host.sensors` の値（要約）`{available, runtime, numeric_sensors, hardware_elements, dropped, non_hardware_sensors}` | P | 真偽と件数だけ（`_empty_reading`・`normalize_health_runtime`、`:505-517`、`:588-595`）。センサーの欄は持たない |
| `host.sensor` の値 `{name, type, health, reading, unit_modifier, base_units, rate_units}` | `name` は I（sensor）。`health` は一覧の規則（ヘルスの状態のキーの列挙。`_status_key` で小文字）。`type`、`base_units`、`rate_units` は一覧の規則（vSphere のセンサーの種類と単位の列挙。種類は列挙に無い値も切ってそのまま保存するため、`:537-538`）。`reading`、`unit_modifier` は P | `normalize_health_runtime`（`:542-555`） |
| `host.hardware_status` の値 `{category, name, status}` | `category` は一覧の規則（`memory`・`cpu`・`storage` の定数）。`status` は一覧の規則（ヘルスの状態のキーの列挙）。`name` は I（sensor） | `normalize_health_runtime`（`:567-581`）。センサーの数値の欄は持たない。部品の名前は値の全体が名前 |
| `host.ntp` の値 `{protocol, servers, server_count, running, policy, ptp_running}` | `servers` は要素ごとに I（ntp）。`protocol`、`policy` は一覧の規則（時刻の方式と、サービスの方針の列挙）。`server_count`、`running`、`ptp_running` は P | `normalize_ntp`（`:1096-1103`）。entity-state の計画書の「NTP サーバーの名前は LLM に渡さない」（463 行目）は、Issue #555 の生成に限って変わる |
| `host.certificate` の値 `{not_after, status}` | `not_after` は P。`status` は一覧の規則（`unknown`・`good`・`expiring`・`expiringShortly`・`expirationImminent`・`expired`） | `normalize_certificate_info`（`:1479-1490`）。`subject` と `issuer` は保存していない（1.9） |
| `vcenter.certificate` の値 `{not_after, source}` | `not_after` は P。`source` は一覧の規則（定数 `tls_peer`） | `:2047-2050`。`status` の欄は無い |
| `vcenter.license` の値 `{license_name, edition_key, evaluation, target, entity_name, expires_at, expiration}` | `license_name`、`edition_key` は I（license）。`entity_name` は I（host か entity）。`evaluation`、`expires_at` は P。`target` は一覧の規則（`vcenter`・`host`・`cluster`・`other` の定数。`_target`、`:1800-1808`）。`expiration` は一覧の規則（`date`・`none`・`unreadable` の定数） | `normalize_license_assignments`（`:1841-1849`）。ライセンスのキーは読まず保存しないので、材料に入る経路が無い（1.9） |
| `vcenter.licenses` の値（要約）`{assignments, dated, evaluation, unreadable, skipped, dropped, unassigned}` | P | 件数だけ（`:1869-1876`、`:2078`） |
| 要約した値（`truncated` が真。上限を超えた値を規則の `summarize` が縮めたもの。`services/entity_state.py:109-123`、`:182-193`、`:200-`） | 上の同じキーの許可リストのうち、残った欄だけを送る。`truncated` は P。先頭だけにした名前（`name`、`license_name`）は、切った値の全体を I にする | 要約でも欄の名前は同じ |
| `EntityStateChangeItem` | `entity_moid` は I（moid）、`entity_name` は I（host か entity）。`entity_type` は一覧の規則。`key`、`key_label` は `EntityStateItem` と同じ（一覧の規則と引き直し）。`kind`（型の `Literal`）、`truncated`、`occurred_at`、`changed_after`、`observed_at` は P。`element` は上と同じ。`old_value`、`new_value` は上のキーごとの許可リスト（`host.hardware_status` の変化も `{category, name, status}` の許可リストで読む）。`kind` が `summary` の行の値 `{removed}` は P（`services/entity_state.py:433-443`）。`truncated` が真の行の `old_value`、`new_value` は、JSON として読めない文字列のまま返る（`services/entity_state_views.py:372-376`）ので N。`id`、`vcenter_id` は N | 期間の中の変化 |
| `EntityStateRecording` の欄（`status`、時刻） | `status`、時刻は P。`last_error`、`last_warning` は N | 記録の状態。エラーの文は自由記述 |
| `ExpirationItem` | `kind`、`state`（型の `Literal`）、`expires_at`、`days_left`、`evaluation`、`verified_at`、`carried_over` は P。`certificate_status` は `host.certificate` の `status` と同じ一覧の規則（`normalize_certificate_info` が切っただけの値を、`_expiration_item` が検査せずに写す。`services/entity_state_views.py:1203`）。`assignee_kind` は `vcenter.license` の `target` と同じ一覧の規則（`:1207`）。`entity_type` は一覧の規則。`vcenter_name` は I（vcenter）、`entity_moid` は I（moid）、`entity_name`、`assignee_name` は I（host か entity）、`license_name`、`edition_key` は I（license）。`element`、`vcenter_id` は N | 証明書とライセンスの期限 |

#### 2.4.2 ストレージ（PR B3。`StorageMountsResponse`、`StoragePathsResponse`、`storage.nfs`、`DeviceLookupResponse`）

| 型と欄 | 区分 | 理由 |
|---|---|---|
| `StorageMountItem.host_moid`、`datastore_moid` | I（moid） | 値の全体 |
| `StorageMountItem.host_name` | I（host） | 同上 |
| `StorageMountItem.datastore_name` | I（datastore） | storage-paths の計画書の「マウントの状態・変化は LLM に渡さない」（455 行目）は、Issue #555 の生成に限って変わる |
| `StorageMountItem.datastore_type`、`inaccessible_reason` | 一覧の規則（vSphere の列挙） | 外の値は N |
| `StorageMountItem.mounted`、`accessible`、`verified_at`、`carried_over` | P | 真偽と時刻 |
| `StorageMountChangeItem` | 名前と moid は上と同じ。`kind`、`truncated`、`changed_after`、`observed_at` は P。`id` は N | 期間の中の変化 |
| `StorageMountChangeItem.old_value`、`new_value` | `storage.mount` の値の許可リスト: `mounted`、`accessible`、`vmknic_active` は P（真偽か None）。`datastore_type`、`inaccessible_reason`、`access_mode`、`mount_failed_reason` は一覧の規則（今の値の `StorageMountItem` と同じ一覧）。`kind` が `summary` の値 `{removed}` は P。`truncated` が真の行の値は N | 変化の値は、今の値と違い、保存した値の全体を JSON のまま返す（`services/entity_state_views.py:873-874`、`_change_value`）。値の形は `mount_value`（`collectors/storage_paths.py:266-276`）で、今の値の 4 つの欄に加えて `access_mode`、`mount_failed_reason`、`vmknic_active` を持つ |
| `StoragePathLun.device_id` | I（device） | 値の全体 |
| `StoragePathLun.host_scoped`、`operational`、`path_count`、`path_states`、`verified_at` | P（`operational` の要素と `path_states` のキーは vSphere の列挙。一覧の規則） | 状態と数 |
| `StoragePathLun.policy` | 一覧の規則（組み込みのマルチパスの方式） | 他社の方式は名前が任意 |
| `StoragePathChangeItem.path_name` | I（path） | API は `vmhbaN:CN:TN:LN` の形のパスの名前だけを返し、ほかの形（IQN・WWN・アドレスを含む）は返さずに数える（`services/entity_state_views.py:970-974`）。返った値の全体を置き換える |
| `StoragePathChangeItem.adapter` | I（adapter） | `vmhbaN` の形だけを返す（`_adapter`、`services/entity_state_views.py:921-923`）が、収集した値なので、形の検査だけでは P にしない（2.1 の総則） |
| `StoragePathChangeItem.device_id` | I（device） | 値の全体 |
| `StoragePathChangeItem.key`、`kind`、`host_scoped`、`truncated`、`changed_after`、`observed_at` | P | 型の `Literal`、真偽、時刻 |
| `StoragePathChangeItem.old_value`、`new_value` | API は状態の項目だけに絞って返す（`_states`、`services/entity_state_views.py:931-940`）。絞った後の欄も、今の値と同じ検査を当てる。`key` が `path` の値 `{state}` は一覧の規則（パスの状態の列挙。`path_states` のキーと同じ一覧）。`key` が `lun` の値 `{operational, policy, path_count}` は、`operational` の要素と `policy` を一覧の規則（`StoragePathLun` と同じ一覧。`policy` は組み込みのマルチパスの方式だけ）、`path_count` は整数なら P。`kind` が `summary` の値 `{removed}` は P | 他社のマルチパスの方式の名前は任意なので、履歴の値でも素通しにしない |
| `StoragePathChangeItem.id` | N | 内部の ID |
| `StoragePathsResponse` の件数と状態（`luns_total`、`paths_total`、`hidden_path_names`、`hidden_change_names`、`hidden_luns`、`hidden_change_devices`、`summary_over`、`full_status`、`full_interval_seconds`、`recorded_since`、`full_read_at`、`paths_verified_at`） | P | 数と状態と時刻 |
| `StorageMountsResponse`、`StoragePathsResponse` の `target`（`InventoryTarget`） | 2.4.3 の `InventoryTarget` と同じ | 対象 |
| `StorageMountsResponse` の `mounts_total`、`changes_total`、`recorded_since` | P | 数と時刻 |
| `StorageMountsResponse`、`StoragePathsResponse` の記録の欄（`status`、時刻、`last_error`、`last_warning`） | 2.4.1 の `EntityStateRecording` と同じ（エラーと警告の文は N） | 同じ記録の型 |
| `storage.nfs` の値（`nfs_value`、`collectors/storage_mapping.py:116-129`） | `remote_host` と `remote_host_names` の要素は I（nfs_server）。`remote_path` は I（nfs_path）。`type`、`security_type` は一覧の規則（NFS の版と認証の方式の列挙。保存は文字列を切っただけ）。`protocol_endpoint`（真偽か None）、`remote_host_names_count` は P。要約した値（`_summarize_nfs`、`services/storage_mapping.py:86-97`）の `remote_path_omitted` は P。`server_key` は N | storage-paths の計画書の N3（LLM には渡さない）は、Issue #555 の生成に限って変わる。`server_key` は `remote_host` から作る重複の値 |
| `DeviceLookupResponse`（デバイスの照会） | `device_id` は I（device）、`host_moid` は I（moid）。`datastores[]` の `moid` は I（moid）、`name` は I（datastore）、`scope`、`valid_from`、`valid_to` は P。`vms.items[]` の `moid` は I（moid）、`name` は I（entity）。`datastore_status`、`vm_status`、`at`、`datastores_recorded_since`、`datastores_last_success_at`、`vms_recorded_since`、`vms.total` は P。`vcenter_id` は N | storage-paths の計画書の「照会の結果は LLM に渡さない」（465 行目）は、Issue #555 の生成に限って変わる |
| `ExpirationsResponse` の全体の欄（2.4.1 の期限を読む応答） | `warn_days`、`expiry_enabled`、`evaluated_at`、`counts`、`state_counts`、`total` は P。`next_cursor` は N（最初のページだけ読む）。`vcenters[]`（`ExpirationRecording`）は、`vcenter_name` が I（vcenter）、`vcenter_id` が N、ほかは 2.4.1 の `EntityStateRecording` と同じ | 2.4.1 の表は `ExpirationItem` だけだったので足した |

#### 2.4.3 影響範囲と原因 VM（PR B4。`InventoryImpactResponse`、`InventoryTopVmsResponse`）

| 型と欄 | 区分 | 理由 |
|---|---|---|
| `InventoryTarget`（`target`、`groups[].items[]`、`changes.items[].other`。`other` は下の `datastore_lun` の行を除く）の `moid` | I（moid） | 値の全体 |
| 同上の `name` | I（host か entity） | 同上 |
| 同上の `entity_type` | 一覧の規則 | 1.9 |
| `InventoryImpactItem.removed`、`InventoryImpactGroup.relation`、`total` | P | 列挙と数 |
| `InventoryChange.kind`、`at`、`action`、`InventoryChanges.total` | `kind` は一覧の規則（関係の種類の定数と `datastore_lun`）。`at`、`action`、`total` は P | 関係の種類（`services/inventory_impact.py:270-324`）と時刻 |
| `InventoryChange` のうち `kind` が `datastore_lun` の行の `other` | `other.moid` は LUN の要素（`{ホストの moid}/{デバイス ID}` か `{デバイス ID}`）、`other.name` は「デバイス ID（ホスト名）」の組み合わせの文で、どちらも 1 つの名前ではない。`other.moid` を `_split_element`（`services/storage_mapping.py:716-719`）と同じ規則で分け、デバイス ID は I（device）、ホストの moid は I（moid）で送る。`other.name` は N。`other.entity_type` は送らず、`kind` が `datastore_lun` であることから、材料の側で定数 `StorageDevice` を付ける（コードの定数） | `add_impact_luns` がデータストアの起点のときに足す変化（`services/storage_mapping.py:893-905`） |
| `InventoryImpactResponse.at`、`status`、`recorded_since`、`last_success_at`、`observed_before`、`observed_after` | P | 状態と時刻 |
| `InventoryImpactLun.device_id` | I（device） | 値の全体 |
| `InventoryImpactLun.host_moid` | I（moid） | 同上 |
| `InventoryImpactLun.host_name` | I（host） | 同上 |
| `InventoryImpactLun.element` | N | デバイス ID とホストを組み合わせた要素。値は `device_id` と `host_*` から送る |
| `InventoryImpactLuns.status`、`recorded_since`、`last_success_at`、`total` | P | 状態と数。`luns` は `get_inventory_impact` だけでは入らず、`add_impact_luns` を呼んだときだけ入る（3.4）。storage-paths の計画書の「LUN のグループは LLM に渡さない」（517 行目）は、Issue #555 の生成に限って変わる |
| `InventoryTopVmsResponse.host_moid` | I（moid） | 値の全体 |
| `InventoryTopVmsResponse.is_host` | P | 真偽 |
| `host_peaks[]`（`HostMetricPeak`）、`metrics[]`（`TopVmMetric`）の `metric_key` | 一覧の規則 | 2.1.1 |
| `host_peaks[]`、`metrics[]` の `peak_value`、`peak_at_utc` | P | 数値と時刻 |
| `TopVm.vm_moid` | I（moid） | 値の全体 |
| `TopVm.name` | I（entity） | 同上 |
| `TopVm.peak_value`、`peak_at_utc`、`points` | P | 数値と時刻 |

#### 2.4.4 広げても送らないもの

- イベントの引数（`events.arguments`）: キーと値が任意で、本文と同じく固有名の位置が決まらない（N）。`fault_type` はプラグインが任意の文字列を入れられ（`limits.py:44`）、組み込みの一覧を持てないので N。
- ライセンスのキー: 保存していない（1.9）。
- パスの名前のうち、`vmhbaN:CN:TN:LN` 以外の形: API が返さない（2.4.2）。
- `EntityStateRecording.last_error`、`last_warning`: 自由記述。

### 2.5 機能追加で増えた情報（Issue #579）を材料にするか

Issue #579 は、機能追加で増える情報を、Issue #555 と Issue #557 の材料にすると定めている。増えた情報ごとに、材料にするか、どの PR で入れるかをまとめる。

| 増えた情報（Issue） | 今の置き場所 | 区分 | 材料にするか（PR） |
|---|---|---|---|
| 検知のまとまり（Issue #573）: 共通の対象、ホストの数、メンバー、関係の観測の時刻 | タイムラインの応答 `detected_pattern_rows` | 2.3 の表のとおり。クラスタの名前と moid、デバイス ID は I | する（B） |
| 検知のまとまりのデータストア（Issue #573 の B2 の候補、PR G の載っていたデータストア） | タイムラインの応答（同上） | 名前は I（datastore）、moid は I（moid） | する（B）。13.16 の U2 |
| 共通の対象の鍵の通知（Issue #573 の PR F） | タイムラインの `items[].ref.scope_*`、写しの `IncidentAlert.context_key` と `entity_name` | 2.2、2.3 | する（B） |
| ログの紐付け（Issue #548） | 写し `IncidentLog` | 2.2 の表のとおり。ホストは I、本文は N | する（B。本文を除く） |
| 障害パターンのデバイス ID（PDL。Issue #398、引数からの取り出しは Issue #570） | タイムラインの検知の `device_id` | I（device） | する（B）。ストレージの計画書は扱いを Issue #555 に委ねている（[storage-paths](2026-12-08-storage-paths.md) の 838 行目） |
| イベントの引数と fault の型（Issue #570、[event-arguments](2026-12-08-event-arguments.md)） | `events.arguments`、`arguments_truncated`、`fault_type`（`db/models.py:503-505`） | どちらも N（2.4.4） | しない（匿名化で対応できない） |
| VM とホストの状態（Issue #564）、ハードウェアのヘルスとセンサー（Issue #561）、時刻ずれと NTP（Issue #565） | 状態の表 `inventory_entity_states` と変化の表 | 2.4.1 | する（B2）。13.16 の U2 |
| 証明書とライセンスの期限（Issue #565） | 状態の表 | 2.4.1 | する（B2）。ライセンスのキーは保存していない |
| ストレージのマウント（Issue #562） | 状態の表 `storage.mount` | 2.4.2 | する（B3） |
| NFS の接続先（Issue #562） | 状態の表 `storage.nfs` | 2.4.2。サーバーとパスは I | する（B3）。13.16 の U2 |
| LUN とパス（Issue #562） | 状態の表 `storage.lun`、`storage.path` | 2.4.2。パスの名前は返る形だけ I | する（B3） |
| デバイスの照会（Issue #562） | 対応の表 | 2.4.2 | する（B3） |
| 影響範囲と原因 VM（案 1、案 4） | 関係の表、対応の表、メトリクス | 2.4.3 | する（B4） |

### 2.6 登録の範囲と、名前の結び付き

- 置換の辞書には、送る構造の I の欄の値を登録する。区分 B の欄が無いため（2.1）、送らない欄の値を登録する必要は無い。
- 写しの `vcenter_name` は、紐付けた時点の名前のまま残る。`load_all_vcenter_anonymization_strings` は今の名前だけを集める（`services/vcenter_labels.py:66-75`）。送る構造では写しの値をそのまま I にするので、名前を変えた vCenter の古い名前もトークンになる。テストで、名前を変えた後の写しが置き換わることを確かめる（9.1）。
- **ホスト名は、欄によらず `host` の区分にそろえる**（2.1）。ログの項目の `entity_name`（`row.host`）、写しの `IncidentLog.host`、種類がホストの対象の名前、診断の接続先、マウントと LUN のホスト名が、同じホストなら同じトークンになる。種類の分からない名前（`entity_type` が一覧に無い）は `entity` の区分になり、ホストでも別のトークンになりうる。
- 人名は 1 つの区分（user）だが、書き方が欄で違う（経過・作成・更新は「表示名（ユーザー名）」、診断の `run_by` は表示名だけ。1.4）。同じ人が別のトークンになりうる。値から確かに結べる規則が無いため、結ばない。
- 同じ値が、区分の違う欄に現れることがある（クラスタの名前が `scope.name`（entity）と状態の対象名に入るなど）。LLM の文を戻すときは、どちらも同じ原文に戻る。
- 2 文字未満の名前も、I の欄では全体を置き換える（本文の置換ではないため、既存の 2 文字の下限は関係しない）。

### 2.7 チャットとダイジェストとの線引き

- 13.16 の U2 の決定は、Issue #555 の生成についてだけである。チャット（`services/chat`）とダイジェスト（`services/digest`）には、広げた材料も、データストア名も、引き続き渡さない。1.8 のテストの `GUARDED` からこの 2 つを外さない（9.1）。
- チャットは、ダイジェストの `message` を送っている（`services/digest/digest_context.py:54-63`）。本書の材料は 13.5 の決定で本文を送らないので、本文についてはチャットより厳しい。

## 3. 生成とインシデントの結び付き

### 3.1 生成はインシデントに紐付けて行う

- 生成の API は `/incidents/{id}/llm-texts` の下に置く。保存先がインシデントであるため。
- タイムラインの画面から生成する場合、画面は先にインシデントを選ぶ（一覧から選ぶ）。インシデントを選ばないと、生成の操作は無効になり、「インシデントを選ぶと生成できます」と出す。
- 紐付かない生成は作らない（13.7）。

### 3.2 期間と対象の規則

- 期間の始まり: `started_at`。無ければ、紐付けたイベント、通知、ログの最も早い時刻（ログは `effective_at`）。どれも無ければ、生成を拒否する（409、「期間を決められません」）。
- 期間の終わり: `resolved_at`。解決していなければ、プレビューの時刻（`now`）。期間はプレビューの時点で決まり、プレビューの一時保存（5.1.1）に入る。生成の要求は期間を送らない。
- 期間の幅: タイムラインの API は 90 日までしか受け付けない（1.5.1）。幅が 90 日を超えるときは、終わりから 90 日に切る。切ったことと、切る前と後の期間をプレビューに出す（13.8）。
- **対象の組**: 紐付けた写し（イベント、通知）の `(vcenter_id, entity_moid)` の組。写しの件数の多い順に 5 つまで（5 は改訂 6 で決めた値。13.8 の決定に数は無い）。超えた分をプレビューに出す。vCenter の 3 台の上限も当てる（選んだ組の vCenter が 3 台を超えたら、写しの多い vCenter の組を残す）。moid の無い写し（古い行、共通の対象の鍵の通知）と、ログの写し（ホスト名だけ）は、組にならない。プレビューに「対象を特定できない写し n 件」と出す。写しそのものは材料に入る（2.2）。
- **対象の範囲は、プレビューの要求の `target_scope` で利用者が選ぶ（13.8）。** 値は `all`（絞らない。既定）と `linked`（紐付いた対象に絞る）。画面で切り替えたら、プレビューを作り直す。生成は、プレビューで決めた範囲で送る（生成の要求では選べない）。
- **`all`（絞らない）**: 紐付けた写し（イベント、通知、ログ）の vCenter ごとに、`vcenter_id` を指定し、対象を指定せずにタイムラインを組み立てる（1 回の要求で複数の vCenter を指定できないため）。vCenter は 3 台までとし、超えたら写しの件数の多い順に 3 台を選ぶ。選ばなかった vCenter をプレビューに出す（13.8）。紐付けた写しが無ければ、vCenter を指定せずに 1 回組み立てる。
- **`linked`（紐付いた対象に絞る）**: 対象の組ごとに、`vcenter_id` と `entity_moid`、名前があれば `entity` を指定して組み立てる（`entity` を渡すと、そのホストのログも入る。1.5.1）。
  - 対象ごとの組み立ては、順に呼ぶ（枠は呼び出しごとに取って返す。1.5.1）。結果は対象ごとの区画にする。まとめない。
  - 絞ったときの手掛かりの範囲は、タイムラインの画面で同じ対象に絞ったときと同じである（同じ関数を呼ぶ）。関連する対象として一致したイベント（`entity_match` が `related`）も入る。
  - 対象の組が 1 つも無いときは、プレビューを 409（「絞る対象がありません」）にし、画面は「絞らない」に戻すよう案内する。
- **組み立ての失敗**: ある vCenter（`all`）か対象（`linked`）の組み立てが 422（行数の上限）になったら、その区画だけ省き、プレビューに「行数の上限で省いた vCenter（または対象）」として出す。ほかの区画と写しで材料を作る。503（混雑）は、プレビュー全体を 503 にする（8.1）。
- 古いインシデント: イベントとログの行の保持は既定 7 日である（1.5）。それより古い期間では、タイムラインの手掛かりはほぼ空になり、材料はインシデントの写しと、紐付けたスナップショットの結果（3.3）が中心になる。この場合も生成はするが、プレビューに「イベントの行が保持期間を過ぎているため、写しと保存した結果だけで作ります」と出す。
- 警報の手掛かり（`IncidentTimelineAlarmClues`）は、材料に含めない。要求に `alarm_interval_id` が要り（1.5.1）、インシデントからどの区間を選ぶかの規則が無いため。
- タイムラインの画面の今の絞り込みは、生成には使わない。画面は、期間、vCenter、対象の範囲を表示して、利用者が確かめられるようにする。

### 3.3 材料の組み立て（PR B〜F の材料）

送る構造は、次の区画で作る。各区画は 2 章の許可リストで欄を選び、件数の上限（13.9）で切る。

| 区画 | 元 | 件数の上限 |
|---|---|---|
| インシデント | `Incident` の P と I の欄、経過の行（`kind`、時刻、書いた人。`link` は定型の文、`change` は読めた構造。2.2） | 経過は新しい順に 50 行 |
| 写し: イベント | `IncidentEvent` | 50 件（13.9） |
| 写し: 通知 | `IncidentAlert` | 20 件（13.9） |
| 写し: ログ | `IncidentLog`（本文を除く） | 20 件（改訂 6 で決めた値。13.9 の決定の後に増えた写しのため、通知と同じ数にした） |
| 写し: 診断 | `IncidentDiagnosticRun`（2.2 の欄） | 新しい順に 10 件（同上） |
| 手掛かり | タイムラインの応答（vCenter ごと、または対象ごとの区画）。`highlights` と `items[]` | 手掛かりは種類ごとに 20 件（13.9）。`items[]` は手掛かりの 1 種類として 20 件 |
| 保存した結果 | 紐付けたスナップショットのうち `result_payload` のあるもの。`highlights` だけ。アラートの発火時の材料の行のある自動のスナップショットは除き、数だけを `excluded_alert_evidence_results` に返す（Issue #577 の PR E1b。渡すかは後で別に決める） | 新しい順に 3 件。中の手掛かりは種類ごとに 20 件（同上） |

- 障害パターンは `detected_pattern_rows` から送り、`detected_patterns` は送らない（2.3）。保存した結果で `detected_pattern_rows` が None のとき（この欄より前に保存した結果。1.5.1）は、`detected_patterns` を単独の検知の行として送る。
- `items[]` の 20 件の選び方: `highlights.first_signal` の項目を先に入れ、残りを `level` の高い順（`critical`、`error`、`warning`、`info`）、`score` の高い順（None は後ろ）、`timestamp_utc` の古い順、`id` の順に並べて先頭から取る。
- 写しの選び方と並べる順（PR B-b）: イベントは `notable_score` の高い順に 50 件を選び、時刻の順に並べる。通知は `occurred_at` の古い順に 20 件、ログは `effective_at` の古い順に 20 件、診断は `started_at` の新しい順に 10 件、経過は `created_at` の新しい順に 50 行、保存した結果は作った時刻の新しい順に、読めたもの 3 件（`result_payload` が空のものは結果なしとして数えず、型に合わないものは読めない件数だけを送る）。通知とログを古い順に取ることは 13.9 の決定に無く、PR D1 のレビューで確かめる。
- 既知の制約（PR F1 のレビュー）: 経過の 50 行は種類を問わず新しい順に取るので、本文を送らない行（`note`・`llm`・`diagnostic`）が枠を埋めると、状態の変更（`change`）や紐付け（`link`）の記録が材料から外れうる。メモでも前から起きるが、写しは区画ごとに 1 行できるので増えやすい。PR F1 では直さない。`change` と `link` を先に選ぶかは、材料を広げる Issue #694 で検討する候補とする。
- 経過、ログ、診断、保存した結果の上限は、13.9 の決定に無い値で、改訂 6 で決めた。利用者の決定と違うものではないが、PR D1 のレビューで確かめる。

### 3.4 広げた材料の読み方（PR B2〜B4）

広げた材料は、タイムラインの応答と写しの外にある。どの関数を、どの対象と期間で、何件まで読むかを、次のとおり決める。値と上限は改訂 6 の追補で決めたもので、13 章の決定には無い。

- **対象**: 3.2 の「対象の組」（最大 5）。`target_scope` が `all` でも `linked` でも同じ組を使う（状態とストレージは対象ごとの情報で、vCenter 全体を読むと件数が決まらないため）。期限（証明書とライセンス）と、`ServiceInstance` の下の状態（vCenter の今の値と変化、ホストとクラスタのライセンス）は、3.2 で選んだ vCenter（最大 3）ごとに読む。ライセンスは、読んだ行を要素の基で対象の組に配る。デバイスの照会は、タイムラインの検知とまとまりのデバイス ID（`device_id`、`scope.device_id`）について読む。
- **時点**: 関数が返す値は、「今の値」「指定した時刻（`at`）の時点の値」「期間の中の変化」の 3 種類に分かれる。インシデントが解決したときに省くのは「今の値」だけで、`at` の時点の値と期間の中の変化は、解決したかに関係なく読む（解決したインシデントでは、今の値は期間の時点の値と違いうるため）。省く対象は次の表の「今の値」の列だけから決め、関数の単位では決めない。1 回で 2 種類以上を返す関数は、解決したインシデントでも呼び、「今の値」の欄だけを捨てる。
  - 関数と欄ごとの時点（事実。コードで確かめた）:

    | 関数 | 今の値（解決したら捨てる） | `at` の時点の値 | 期間の中の変化 |
    |---|---|---|---|
    | `get_entity_states`（`services/entity_state_views.py:307-356`） | `items`（状態の表の今の行。`verified_at` が最後に確かめた時刻） | なし | なし |
    | `get_entity_state_changes`（`:379-445`） | なし | なし | `items`（`changed_after < to` かつ `observed_at > from` の行。`:403-411`） |
    | `get_expirations`（`:1228-`） | `items`（要求の時刻 `utcnow` で判定。`:1249`） | なし | なし |
    | `get_storage_mounts`（`:786-`） | `mounts`、`mounts_total` | なし | `changes`、`changes_total`（型は `api/schemas/inventory.py:460-470`） |
    | `get_storage_paths`（`:962-`） | `luns`（パスは LUN ごとの状態別の本数 `path_states` として入る。`api/schemas/inventory.py:473-484`）と、今の行の数と時刻（`luns_total`、`paths_total`、`hidden_path_names`、`hidden_luns`、`full_read_at`、`full_status`、`paths_verified_at`。「ホストの LUN とパスの今の値」、`:971`。型は `api/schemas/inventory.py:511-536`） | なし | `changes`、`changes_total`、`hidden_change_names` と、変化の数の欄 |
    | `lookup_storage_device`（`services/storage_mapping.py:598-`） | なし | `datastores`、`vms`（「`at` の時点で」、`:607`）。`at` は検知の `first_utc` | なし |
    | `get_inventory_impact`（`services/inventory_impact.py:445-489`） | なし | `groups`（`_read_group(..., at, ...)`、`:464-468`）。`at` は期間の始まりで、記録の範囲に合わせて切り詰めた値が応答の `at` に入る（`:462`、`:474`） | `changes`（`:482-488`） |
    | `add_impact_luns`（`services/storage_mapping.py:801-910`） | なし | `luns`（応答の `at` の時点の対応。`:815-816`、`:829`、`:857`） | `changes` に足す `datastore_lun`（`:859-870`、`:893-910`） |
    | `get_top_vms`（`services/top_vms.py:189-`） | なし | なし | 期間の指標（`from_time`・`to_time`） |

    - 解決したインシデントで捨てるのは、`get_entity_states` と `get_expirations` の全体（呼ばない）と、`get_storage_mounts` の `mounts`、`get_storage_paths` の `luns` とパスの今の状態だけである。影響範囲の `groups` と `luns`、照会の `datastores` と `vms` は過去の時点の値なので、捨てない。
    - 改訂 6 の Codex の 4 回目の修正で、`add_impact_luns` の `luns` を今の値として捨てると書いたのは誤りで、5 回目の指摘で直した。
  - 今の値を省いても、同じ情報の履歴は省かない。対象の moid とは別の moid に保存される情報（`ServiceInstance` の下のライセンスと vCenter の証明書）も、変化は解決したインシデントで読む（下の「対象の moid の外に保存される情報」）。
  - 履歴を残さないキー（`host.connection`、`host.sensors`、`vcenter.licenses`。`services/entity_state.py:148`、`:154-159`、`:215-217` の `history=False`）は、変化の行が無い。解決したインシデントでは、これらは材料に入らない（事実。読み方では補えない）。
- **読み方**: プレビューの読み取りの短いセッションの中で、サービスの関数を直接呼ぶ（API のルートは通さない）。各関数は、記録が無効なら None か `status` の無効を返す（`services/entity_state_views.py:133`、`services/storage_mapping.py:112`）。その場合は区画を省き、プレビューに「読めなかった材料（記録が無効）」として出す。

| 材料（PR） | 関数 | 対象と引数 | 件数の上限 |
|---|---|---|---|
| 状態の今の値: 要素の無いキー（B2） | `get_entity_states(vcenter_id, moid)` | 対象の組ごと（解決していないときだけ） | 対象ごとに 30 件を、下の要素を持つキーと分け合う（下の「今の値の 30 件の分け方」） |
| 状態の今の値: ハードウェアの状態とセンサー（B2） | `get_entity_states(vcenter_id, moid, key="host.hardware_status")` と `get_entity_states(vcenter_id, moid, key="host.sensor")` の 2 回 | 種類がホストの対象の組ごと（解決していないときだけ） | 同上 |
| 状態の今の値: ホストとクラスタのライセンス（B2） | `get_entity_states(vcenter_id, "ServiceInstance", key="vcenter.license", element_bases=<その vCenter の、種類がホストかクラスタの対象の moid>)`（`element_bases` は PR B2 で足す。下の「要素の基で絞る引数」） | 選んだ vCenter ごとに 1 回（解決していないときだけ）。返った行を、要素の基（`#` の前）で対象に配る | 対象ごとに 5 件（同上の 30 件に含める） |
| 状態の変化（B2） | `get_entity_state_changes(vcenter_id, moid, from_time, to_time, cursor=None)` | 対象の組ごと、期間 | 対象ごとに 30 件を、下の 2 行と分け合う（最初のページの 200 件から、下の「変化の 30 件の選び方」で選ぶ） |
| 状態の変化: ホストとクラスタのライセンス（B2） | `get_entity_state_changes(vcenter_id, "ServiceInstance", from_time, to_time, cursor=None, key="vcenter.license", element_bases=<その vCenter の、種類がホストかクラスタの対象の moid>)` | 選んだ vCenter ごとに 1 回、期間（解決したインシデントでも読む）。返った行を、要素の基で対象に配る | 対象ごとに 5 件（上の行の 30 件に含める） |
| 状態の変化: NFS の接続先（B3） | `get_entity_state_changes(vcenter_id, moid, from_time, to_time, cursor=None, key="storage.nfs")` | 種類がデータストアの対象の組ごと、期間（解決したインシデントでも読む） | 対象ごとに 5 件（状態の変化の 30 件に含める） |
| vCenter の今の値（B2） | `get_entity_states(vcenter_id, "ServiceInstance")`（`key` を省くと、要素の無い `vcenter.licenses` と `vcenter.certificate` が返る） | 選んだ vCenter ごと（解決していないときだけ） | vCenter ごとに 2 件 |
| vCenter の変化（B2） | `get_entity_state_changes(vcenter_id, "ServiceInstance", from_time, to_time, cursor=None, key="vcenter.certificate")` と、同じ形の `key="vcenter.license"`（要素では絞らない）の 2 回 | 選んだ vCenter ごと、期間（解決したインシデントでも読む）。ライセンスは、`kind` が `summary` の行と、新しい値か古い値の `target` が `vcenter` の行（vCenter 自身の割り当て）だけを取る | vCenter ごとに 10 件（証明書の変化、ライセンスの `summary` の行、vCenter 自身の割り当ての変化の順に埋める。各組の中は新しい順） |
| 期限（B2） | `get_expirations(vcenter_id, days=None, kind=None, cursor=None)` | 選んだ vCenter ごと（解決していないときだけ） | vCenter ごとに 20 件 |
| マウント（B3） | `get_storage_mounts(vcenter_id, host_moid か datastore_moid, from_time, to_time)` | 種類がホストかデータストアの対象の組ごと、期間 | 対象ごとに、今の値 30 件（解決していないときだけ）と変化 30 件 |
| LUN とパス（B3） | `get_storage_paths(vcenter_id, host_moid, from_time, to_time)` | 種類がホストの対象の組ごと、期間 | 対象ごとに、LUN 30 件（解決していないときだけ）と変化 30 件 |
| NFS の接続先（B3） | `get_entity_states(vcenter_id, moid, key="storage.nfs")` | 種類がデータストアの対象の組ごと（解決していないときだけ） | 対象ごとに 1 件 |
| デバイスの照会（B3） | `lookup_storage_device(vcenter_id, device_id, at, host_moid)` | 検知とまとまりのデバイス ID、`at` は検知の `first_utc` | デバイスは 5 つまで。データストア 10 件、VM 20 件 |
| 影響範囲（B4） | `get_inventory_impact(vcenter_id, moid, at, from_time, to_time)` の後に、同じ応答に `add_impact_luns(session, settings, result, vcenter_id, from_time, to_time)`（`services/storage_mapping.py:801`）を呼ぶ | 対象の組ごと、`at` は期間の始まり、期間 | `add_impact_luns` を呼んだ後に、対象ごとに、関係の対象を合わせて 30 件、変化 20 件（`add_impact_luns` が足した `datastore_lun` の変化を含む）、LUN 20 件で切る |
| 原因 VM（B4） | `get_top_vms(vcenter_id, host_moid, from_time, to_time, limit=5)` | 種類がホストの対象の組ごと、期間 | 指標ごとに 5 台 |

- **要素を持つキーを別に読む理由（事実）**: `get_entity_states` は、`key` を省くと要素の無いキー（`_PLAIN_KEYS`）だけを返し、要素を持つキー（`host.sensor`、`host.hardware_status`、`vcenter.license`）は `key` を指定したときだけ返す（`services/entity_state_views.py:122`、`:307-338`）。省いたままだと、期間の中に変化の無かった既存のハードウェアの故障が材料に入らない。
- **対象の moid の外に保存される情報（事実）**: 状態の変化を読む `get_entity_state_changes` は、`change.moid == moid` と、`key` を省けば `ENTITY_STATE_RULES` のキー（`_KEYS`）で絞り、要素では絞れない（`services/entity_state_views.py:115`、`:379-411`）。対象の moid で読むと、次の情報が落ちる。
  - ライセンスの割り当て（`vcenter.license`）は、moid が `ServiceInstance`（`VCENTER_MOID`、`services/entity_state.py:132`）、要素が割り当て先の entityId で保存される。entityId は vCenter の `instanceUuid`、ホストの moid、クラスタの moid のどれかで、同じ割り当て先が重なると 2 つ目から `#2`、`#3` を付ける（`collectors/entity_state.py:1800-1808`、`:1811-1865`）。値の `target` は `vcenter`・`host`・`cluster`・`other` のどれか（`:1845`）。今の値を `element=<ホストの moid>` の完全一致で読むと、`#2` 以降が落ちる。同じ読み方は、ホストの詳細画面（`frontend/src/panels/entity/EntityStateSection.tsx:93`）にもある（この計画では直さない）。
  - vCenter の証明書（`vcenter.certificate`）は `ServiceInstance` の要素の無い行で、履歴を残す（`services/entity_state.py:219`）。今の値は期限（`get_expirations`）で読むが、変化はどの対象の読み方にも入らない。
  - NFS の接続先（`storage.nfs`）は、データストアの moid の行で履歴を残す（`services/storage_mapping.py:99-105`、`history` は既定の真）。`_KEYS` に無いので、`key` を省いた変化の読み取りには入らない（`services/entity_state_views.py:10-12`、`:115`）。`key="storage.nfs"` を渡せば読める（`:408`）。
- **要素の基で絞る引数（設計）**: PR B2 で、`get_entity_states` と `get_entity_state_changes` に `element_bases: Sequence[str] | None = None` を足す。渡すと、要素が基のどれかと一致する行か、基に `#` を続けた文字列で始まる行だけを返す（`element IN (基) OR element LIKE 基 || '#%'`。`LIKE` の特殊文字はエスケープする。SQLAlchemy の `startswith(..., autoescape=True)`）。絞りを問い合わせの中で行うのは、`ServiceInstance` の下のライセンスの変化を読んでから材料のモジュールで絞ると、ほかのホストの割り当ての変化が多い期間に、最初のページ（200 件）から対象の行が押し出されるため。`get_entity_state_changes` の `element` の完全一致の引数は足さない（今の値の `element` は変えない）。API のルートには出さない。
- **vCenter 自身のライセンスの変化（設計）**: vCenter 自身の割り当ての要素（`instanceUuid`）は、材料のモジュールが読む関数の結果に無い（状態の収集の記録の `state_instance_uuid` には入るが、読む関数を増やさない）。そこで vCenter の変化の行では、`key="vcenter.license"` の最初のページから、新しい値か古い値の `target` が `vcenter` の行だけを取る。`truncated` が真の行は `target` を読めないので取らず、件数（P）だけを付ける。ページの総数（`total`）が 200 を超えたときは、「vCenter 自身の割り当ての変化を読み切れていない」印（P）を付ける。
  - 1 回の収集で 20 件を超える割り当てが消えたときは、要素ごとの `removed` の行を書かず、要素が空の `kind="summary"` の行（値は `{removed}`）を 1 件だけ書く（`services/entity_state.py:139`、`:206`、`:428-444`）。この行は `element_bases` の絞りに掛からないので、対象の区画には入らない。vCenter の変化の行で、`target` の行より先に取る（対象の割り当ての消えが、この要約に含まれうるため）。
- **キーごとの保存先と、対象の種類ごとに読めるか（事実と設計）**: 「今」は今の値、「履歴」は期間の中の変化。〇は 3.4 の表の読み方で読めるもの、－はその種類の対象には保存されないもの。（改）は改訂 6 の Codex の 4 回目の指摘で読み方を足したもの。

  | キー | 保存先の moid と要素 | 対象がホスト | 対象が VM | 対象がデータストア | 対象がクラスタ |
  |---|---|---|---|---|---|
  | `vm.power`・`vm.tools`・`vm.heartbeat`・`vm.snapshots` | VM の moid、要素なし | － | 今〇・履歴〇 | － | － |
  | `host.boot`・`host.maintenance`・`host.overall_status`・`host.time`・`host.ntp`・`host.certificate` | ホストの moid、要素なし | 今〇・履歴〇 | － | － | － |
  | `host.connection`・`host.sensors` | ホストの moid、要素なし（履歴を残さない） | 今〇・履歴なし | － | － | － |
  | `host.hardware_status`・`host.sensor` | ホストの moid、要素は部品・センサー | 今〇（`key=` で 2 回）・履歴〇（`key` を省いた読み取りに入る） | － | － | － |
  | `datastore.overall_status` | データストアの moid、要素なし | － | － | 今〇・履歴〇 | － |
  | `vcenter.license`（ホスト・クラスタへの割り当て） | `ServiceInstance`、要素は割り当て先の moid（重なりは `#N`） | 今〇（改。`#N` を含める）・履歴〇（改） | － | － | 今〇（改）・履歴〇（改） |
  | `vcenter.license`（vCenter 自身への割り当て）・`vcenter.certificate` | `ServiceInstance`、要素は `instanceUuid`・なし | 対象ではなく vCenter ごと: 今は期限（期限が近いか切れたものだけ）と vCenter の今の値の行（証明書だけ）で〇（改）、履歴は vCenter の変化の行で〇（改） | 同左 | 同左 | 同左 |
  | `vcenter.licenses` | `ServiceInstance`、要素なし（履歴を残さない） | 対象ではなく vCenter ごと: 今は vCenter の今の値の行で〇（改）、履歴なし | 同左 | 同左 | 同左 |
  | `storage.mount` | ホストの moid、要素はデータストアの moid | 今〇・履歴〇（`host_moid`） | － | 今〇・履歴〇（`datastore_moid` で要素を引く。`services/entity_state_views.py:811`、`:820`） | － |
  | `storage.nfs` | データストアの moid、要素なし | － | － | 今〇・履歴〇（改） | － |
  | `storage.lun`・`storage.path` | ホストの moid、要素はデバイス ID など | 今〇・履歴〇（`get_storage_paths`） | 影響範囲の LUN（`add_impact_luns`） | 影響範囲の LUN と `datastore_lun` の変化（`add_impact_luns`） | 影響範囲の LUN（`add_impact_luns`） |

  - VM とクラスタの対象は、表の外の情報（VM が載るホストの状態、クラスタのホストの状態）を読まない。それらは影響範囲（B4）の関係の対象として名前と種類だけが入る。読む対象を広げるのは、この計画の範囲の外にする。
  - クラスタの対象は、自分の moid の状態の行を持たない（`ENTITY_STATE_RULES` にクラスタのキーが無い）。`get_entity_states` と `get_entity_state_changes` を対象の moid で呼ぶと空が返る。区画にはライセンスと影響範囲だけが入る。
- **今の値の 30 件の分け方（設計）**: 対象ごとに 30 件を、次の順で埋める。
  1. 要素の無いキーの全件（ホストは最大 8 キー、VM は 4 キー、データストアは 1 キー。`services/entity_state.py:141-`）と、ホストかクラスタのライセンスの割り当て（要素の基が対象の moid のもの。`#N` を含め、要素の順に 5 件まで。超えた件数を P で付ける）。
  2. `host.hardware_status` と `host.sensor` の要素のうち、状態（`status`、`health`）が `green` でないもの。`red`、`yellow`、それ以外（`unknown` と一覧に無い値）の順に、同じ順位ではハードウェアの状態をセンサーより先にし、要素の名前の順に並べて、残りの枠を埋める。
  3. 状態が `green` の要素は送らない。代わりに、キーごと・状態ごとの件数（P）と、枠を超えて送れなかった `green` でない要素の件数（P）を、対象の区画に付ける。要約のキー `host.sensors`（件数と真偽だけ）は 1 に含まれる。
- **変化の 30 件の選び方（設計）**: 最初のページ（新しい順に 200 件。`PAGE_SIZE`、`services/entity_state_views.py:87`）から、要素の無いキーの変化、`host.hardware_status` と `host.sensor` の変化のうち新しい値か古い値の状態が `green` でないもの、`kind` が `summary`・`removed` のもの、残りの順に取り、各組の中は新しい順にする。ページの総数（`total`）と、選ばなかった件数を P で付ける。
  - 30 件の枠は、対象の moid の変化と、対象の外に保存される変化（ホストとクラスタのライセンス、データストアの NFS の接続先）で分け合う。先に外の変化を新しい順に 5 件まで取り（ライセンスと NFS は同じ対象に重ならない）、残りの枠（25 件以上）を対象の moid の変化で上の順に埋める。外の変化が 5 件に満たなければ、余りは対象の moid の変化に回す。上限を 5 件にするのは、割り当ての付け替えが続く期間に、対象自身の状態の変化を押し出さないため。外の変化も、読んだ総数と選ばなかった件数を P で付ける。
  - ライセンスの変化は、vCenter ごとに 1 回の呼び出しで、その vCenter のホストとクラスタの対象（最大 5）の分をまとめて読む。最初のページ（200 件）に収まらないときは、対象ごとに `element_bases` を 1 つにして読み直す（対象ごとの 5 件を、ほかの対象の行に押し出されないようにするため）。
- **ルートが後から足す処理（事実と設計）**: 3.4 の関数のうち、API のルートが関数の結果に後から情報を足しているのは、影響範囲だけである。`get_inventory_impact` は LUN のグループを入れず（`luns` は None）、ルート（`api/routes/inventory.py:102-118`）が `add_impact_luns` で `luns` と、データストアが起点のときの LUN の変化（`changes` の `datastore_lun`）を足す。本体から直接呼んでも LUN が入らないことは、`tests/test_inventory_api.py:1553` の `test_impact_luns_are_added_only_by_route` が固定している。材料の読み方では、ルートと同じ順で `add_impact_luns` を呼び、件数の上限はその後に当てる。
  - このテストは「本体を直接呼んでも LUN が入らない」ことを確かめるもので、材料のモジュールが `add_impact_luns` を呼んでも落ちない。名前と冒頭の注記（「今はルートだけが呼ぶ」）、`add_impact_luns` の説明（`services/storage_mapping.py:812-813`「影響範囲の API のルートだけが呼ぶ」）、ルートの注記（`api/routes/inventory.py:113-114`）は、PR B4 で「ルートと Issue #555 の材料だけが呼ぶ」に直す。
  - 漏れ止めのテスト（1.8）では、`add_impact_luns` は `READERS` の `services.storage_mapping` にある。材料のモジュールからの到達は、PR B3 で `services.storage_mapping` の入口に足すもの（9.1）で許す。`services.inventory_impact` が `services.storage_mapping` を import しない（本体から対応の表を読まない）ことは変えない。
  - ほかの関数（状態、変化、期限、マウント、パス、照会、原因 VM）のルートは、引数の検査だけで、結果に情報を足さない（`api/routes/inventory.py:122-142`、`:191-256`、`:326-452`）。照会のルートは、`device_id` が `DEVICE_ID_PATTERN` に全体一致すること、`host_moid` が `/` を含まないことを確かめてから呼ぶ（`:443-446`）。材料の読み方でも、同じ検査を通ったデバイス ID とホストの moid だけで呼ぶ。
- 広げた材料は、対象ごとの区画にまとめ、2.4 の許可リストで欄を選ぶ。
- 入力のトークン数の上限を超えるときは、広げた材料から先に切る（8.2）。
- 読む関数は、どれも状態の表・対応の表・関係の表を読む。1.8 のテストへの載せ方は 9.1。

## 4. 生成の流れ（プレビューの一時保存、トランザクションとロック）

### 4.0 プレビューと送信を一致させる方法

決定の「送る前にプレビューで確認できる」を満たすには、プレビューで見た内容と、実際に送る内容が一致しなければならない。

- **プレビューで組んだ送信用の構造を、サーバーに一時保存し、生成ではそれをそのまま送る。** 生成の要求は、一時保存の ID とハッシュだけを送る。サーバーは材料を組み直さない。
  - 一致が構造で保証される。取り込みの遅れ、保持期間の削除、インシデントの編集の影響を受けない。
  - 生成のときにタイムラインを組み立て直さないため、集計の枠を二度取らず、混雑の 503 を生成の段階で起こさない。広げた材料も読み直さない。
  - 一時保存は 1 回だけ使える（消費する）。同じプレビューでの二重送信を、サーバーの側でも止められる（`docs/development/frontend.md:188`）。
  - 複数のワーカーで動かすため、一時保存はプロセスのメモリではなく DB の行にする（5.1.1）。
- 採らなかった案: 生成のときに材料を組み直してハッシュを照合する。取り込みの遅れに上限が無く（1.5）、未解決のインシデントで食い違いの 409 が繰り返されうるため。

### 4.1 プレビュー

`POST /incidents/{id}/llm-texts/preview`（operator）。本文は `kind` と `target_scope`（`all` か `linked`。省くと `all`）。

1. 確かめる順: 機能が無効なら 404。LLM が未設定なら 503（`chat.py:117-124` と同じ形）。匿名化が無効なら 409（強制して送ることはしない）。
2. 認証の依存関係のセッションを、処理の前に確定させる（1.4。`api/routes/diagnostics.py:371` と同じ）。
3. 読み取りの短いセッション（`session_scope`）で、インシデントの写しを読む。期間、vCenter、対象を決め（3.2）、`build_incident_timeline_view`（`services/incident_timeline_view.py:883`）を順に呼ぶ。ルートの処理は使わない。広げた材料（3.4。PR B2 から）も同じセッションで読む。
4. 2 章の許可リストで送る構造を組み（3.3、3.4）、I の欄をトークンに置き換え、件数の上限で切り、トークン数を見積もる。切り詰めはプレビューの中で行う。
5. 送信用の構造を正規化した JSON（キーを並べ、行の並びは時刻と ID で決める）の SHA-256 を `input_sha256` とする。
6. 期限切れの一時保存を、全利用者の分だけ消す短いセッションを開き、コミットする（5.1.1。`purge_expired_llm_previews_committed`）。呼ぶのは、この要求のセッションで書き込みを始める前に限る（書き込みのセッションの中で呼ばない。先に書き込みを始めていると、ファイルの SQLite では書き込みのロックを 30 秒待って失敗する）。削除に失敗しても要求は落とさず、警告を残して先へ進む（期限切れの行は、読む側が `expires_at` を見て使わないことと、60 秒ごとのジョブで守る）。続けて、書き込みの短いセッションで、一時保存の行（5.1.1）を作る。送信用の構造、対応表（トークン → 原文）、`refs`、`kind`、`target_scope`、期間、`input_sha256`、`input_summary`（欄の区分ごとの件数。生成のときに写す）、作った利用者、有効期限を入れる。同じ利用者・同じインシデントの古い一時保存は、一意の制約での `ON CONFLICT DO UPDATE` で置き換える（新しい `preview_id` になる）。
7. 応答: `preview_id`、送る構造（匿名化後）、トークンと元の名前の対応表（画面に出すだけ。13.12）、送らなかった欄の一覧（区分 N、欄の名前だけ）、`input_sha256`、期間（90 日で切ったかどうかと、切る前の期間を含む）、`target_scope`、選んだ vCenter と選ばなかった vCenter、選んだ対象と選ばなかった対象、対象を特定できない写しの数、行数の上限で省いた vCenter と対象、読めなかった保存の結果の数、読めなかった材料、写しと保存した結果だけで作るかどうか（3.2）、見積もりの入力トークン数（13.10）、有効期限。
8. 画面には、イベントの種別はそのまま送ること、プラグインや他社の製品が入れた文字列も含むことを、送る内容の近くに出す（13.16 の U1）。

プレビューは `chat_preview_enabled` から切り離す。本書の機能の有効（7 章）だけで決まる。本番で匿名化を強制する（`chat.py:189-191`）ことは真似しない。

プレビューは外部へ送らない。一時保存の行を作るが、利用者には見えず、送り直しても同じ利用者・同じインシデントの古い行を置き換えるだけで、二重の登録にならない。このため、フロントは問い合わせとして `apiQuery` で呼ぶ（`frontend.md:198`）。

PR D1 で決めたこと（本文に記述が無かった点。2026-12-11）:

- 場所: `services/incident_llm_preview.py`（`create_preview`）と、`api/routes/incident_llm_texts.py` の `POST /incidents/{id}/llm-texts/preview`。1 の確かめは `require_llm_summary` にまとめ、生成（PR D2）も使う。匿名化が無効の 409 の符号は `llm_anonymization_disabled`。
- 断る応答: インシデントが無ければ 404。期間を決められない（開始の時刻も写しも無い、または終わりが始まり以前）ときは 409 `incident_llm_period_unknown`。`linked` で絞る対象（moid のあるイベントと通知の写し）が無いときは 409 `incident_llm_no_targets`。符号は `X-VEA-Error-Code` に入れる。タイムラインの組み立ての 503（混雑）はプレビュー全体を 503 にし、422（行数の上限）はその区画だけ省く（3.2）。
- 区画の作り方: `all` は vCenter ごとに 1 区画（写しの多い順に 3 つ）。写しに vCenter が無ければ、vCenter で絞らない区画を 1 つ作る。`linked` は対象（vCenter と moid の組）ごとに 1 区画で、写しの多い順に 5 つ。選んだ対象が 4 つ以上の vCenter にまたがるときは、写しの多い 3 つの vCenter の対象だけを残す。対象の名前はイベントの写しを通知の写しより優先する。「対象を特定できない写し」は、ログの写しと、moid か vCenter の無いイベント・通知の写しの数である。`linked` のとき、応答の `vcenters`・`vcenters_dropped` は空にする。`all` のとき、応答の `targets`・`targets_dropped` は空、`unidentified_copies` は 0 にする（区画を対象で選ばず、5 つを超えた対象の行も vCenter の区画に入るため。PR E1 の Codex のレビュー）。範囲で変わるのはタイムラインの区画だけで、写しはどちらの範囲でも材料に入る。画面の注記も「区画を作らなかった」と書く。
- 区画の印: 送る構造の `timelines` の各区画に、どの vCenter・対象の区画かを示す欄は足さない（`vcenter_id` は区分 N。区画の中の行の vCenter と対象の名前はトークンで出る）。
- 切り詰め（8.2）: 広げた材料はまだ無いので、手掛かりの区画を後ろ（写しの少ない vCenter・対象）から丸ごと外し、次に保存した結果を古い側から外す。区画の中の行の数は減らさない（3.3 の件数の上限で既に切ってある）。外した数を応答の `token_trimmed` に出す。外せる区画が尽きても上限を超えるときは、断らずにそのまま返す（応答の `estimated_input_tokens` と `max_input_tokens` で画面が判断する。生成で断るかは PR D2 で決める）。外した区画にだけ出ていたトークンは対応表から外す。`refs` は外さない（LLM には送らない値。PR D2 で根拠の ID を受け付けるときは、送った構造に出る ID だけにする）。
- 送る値と画面の値: 応答の `payload` は一時保存の行の `payload` と同じ値で、`input_sha256` は同じ正規化した JSON（`canonical_payload_json`。`ensure_ascii=False`・キーを並べる・区切りに空白を入れない）の SHA-256 である。見積もりのトークン数も同じ文字列で数える。
- 対応表: 7 と 13.12 の決定のとおり、応答の `token_map`（トークンと原文の組の一覧）で画面に返す。ログと監査には出さない（テストで確かめる）。
- `input_summary`: `{"sections": {区画: 件数}, "identifiers": {識別子の区分: 件数}}`。原文とトークンは入れない。
- 「写しと保存した結果だけで作る」（応答の `copies_only`）: 期間の終わりが、イベントの保持期間（`EVENT_RETENTION_DAYS`）より前のとき真。
- 「読めなかった材料」は、今は読めなかった保存の結果の数（`unreadable_saved_results`）だけである。広げた材料（PR B2〜B4）で足す。
- 一時保存の書き込み（upsert）は `without_values`（9.4）で包む。読み取りと書き込みの間にインシデントが削除されたときは、外部キーの違反で失敗する（特別には扱わない。プレビューをやり直すと 404 になる）。
- 時刻: インシデントの時刻は UTC で比べ、期間の前後は秒にそろえて判定する。応答の時刻は UTC（`Z`）で返す。
- レビューを受けて決めたこと（2026-12-11）:
  - 並べる順: 写しの数が同じ vCenter は、vCenter の名前（写しに残る、最も新しい写しの名前）の順、名前も同じなら ID の順にする。対象は、写しの数、vCenter の名前、対象の名前、moid の順にする（ID の文字列の順は、利用者が画面で追えないため使わない）。名前の無いものは後ろにする。
  - 対象の名前: 最も新しいイベントの写し（同じ時刻なら id の大きいほう）の名前にする。イベントの写しに名前が無いときだけ、最も新しい通知の写しの名前を使う。DB の返す並びに依らない。
  - レート制限: `POST /incidents/*/llm-texts/preview` は、タイムラインの表示と同じ枠（`incident_timeline_view`、60 秒）で数える（`main.py` の `_RATE_LIMITED_PATTERNS`）。区画の数（最大 5）だけタイムラインを組み立てるため。
  - 確かめる順: 1 の確かめは依存関係（`_llm_summary_gate`）にし、本文の検査より前に行う。機能が無効なら、本文の欄が不正でも 404 を返す。ただし本文が JSON として読めないときは、FastAPI が依存関係より前に 422 を返す（変えない）。
  - 途中の削除: 一時保存の書き込みが整合性の違反で失敗したら、インシデントの有無を読み直し、無ければ 404 にする。ほかの違反はそのまま 500 にする（値は `without_values` で落ちている）。
  - 有限でない数: 出どころの無い数の欄（P）の NaN と無限大は送らない（`_scalar`。JSON の値として正しくないため）。
  - PR #671 の 4 欄の確かめ（PR #671 を取り込んで足した。2026-12-11）: PR #671（Issue #578 の G1）が保存の結果に足す `impact`・`top_vms`・`alarm_intervals`・`omitted_sections` は、分類表で N（送らない）である。本物の型に合う値（名前・moid・vCenter 名に目印）を保存した結果に入れ、`saved_results` が 1 件のまま（「読めない」に回らない）、送る構造・`refs`・`input_summary` に目印が出ないことを確かめる（`tests/test_incident_llm_preview_api.py` と `tests/test_incident_llm_preview_canaries.py`）。保存した結果は `highlights` だけを送るので、分類が効くのは区画の応答のほうである。区画の応答に 4 欄が入っても送らないことも確かめる（今のタイムラインの組み立ては 4 欄を入れない）。

### 4.2 生成

`POST /incidents/{id}/llm-texts`（operator）。本文は `preview_id` と `input_sha256`。

1. **確かめる**: 4.1 の 1 と同じ順で、404、503、409 を返す。認証の依存関係のセッションを確定させる（4.1 の 2）。
2. **期限切れの削除（短いセッション）**: 全利用者の期限切れの一時保存を消し、コミットする（5.1.1）。この後の手順が 409 になっても、削除は残る（`session_scope` は例外で rollback するため、別のセッションで先に確定させる。1.4）。前提と失敗の扱いは 4.1 の 6 と同じ（書き込みを始める前に呼ぶ。失敗しても要求は落とさない）。
3. **消費（書き込みの短いセッション）**: 先に件数の上限（5.2）を確かめる。上限に達していれば 409 を返し、一時保存は消費しない（利用者は古い文を削除してもらってから、同じプレビューで生成できる）。次に、一時保存の行を、`id`、インシデント、作った利用者、有効期限内であること、`input_sha256` の一致を条件に、`DELETE ... RETURNING` で取り出す。取り出せなければ 409（`preview_expired`。「プレビューをやり直してください」）。コミットして閉じる。
4. **LLM の呼び出し（トランザクションもロックも持たない）**: 取り出した送信用の構造をそのまま送る。タイムアウトは 8 章。応答は 6 章の検証を通し、取り出した対応表で戻す。戻すときは、すべてのトークンを 1 つの正規表現で 1 回だけ置き換え、置き換えた結果を再び置き換えない（連鎖しない）。チャットが使う既存の `deanonymize_text` は変えず、別の関数にする（PR D2。PR B のレビューで、原文にトークンの形の値があると別の値へ戻ることが見つかったため）。戻した後の文は、この段階では保存しない。トレースの metadata には、インシデントの ID と名前を入れない（8.4）。
5. **書き込み（短いセッション）**: `lock_incident` で存在の確認とロックを取る（`services/incidents.py:260-270`）。revision は変えない。行が無ければ（生成の間に削除された）404 を返し、何も保存しない。件数の上限を再度確かめ、超えていれば 409 を返し、保存しない（消費した一時保存は戻らない）。`incident_llm_texts` の行を 1 つ追加し、コミットする。`input_summary` と `estimated_input_tokens` は、取り出した一時保存の値をそのまま写す。
6. **監査**: コミットの後に `audit()` で記録する（8.4）。

注意点:

- 生成の route には、書き込みの依存関係（`WriteSession`、`routes/incidents.py:91`）を付けない。付けると、LLM の呼び出しの間ずっとトランザクションとロックを持つ。読み取りと書き込みは `session_scope`（`db/session.py:130-150`）で明示的に開き、すぐ閉じる。
- 一時保存は 3 で消費するため、LLM の呼び出しや検証が失敗したら、プレビューからやり直す。送った後の失敗ではプレビューを消して取り直させる規則（`frontend.md:189`）と一致する。
- 4 の間にインシデントが編集されても、生成は失敗しない。送るのはプレビューで確かめた構造である。
- 生成は `updated_at` と `revision` を更新しない。更新すると、編集中の利用者が 409 になり（`routes/incidents.py:124-135`）、一覧の並び（最終更新の新しい順）も変わるため。
- 生成の要求は外部へ送るため、フロントは `apiPost` で送る。送信中は二重送信を止める。応答が不確かなとき（通信の切断、時間切れ）は、同じ画面から再送させず、一覧を読み直して、送った時刻より後の同じ種類の行を探す（時計のずれを見込む。`frontend.md:190`）。
- 画面の時間切れは、LLM の実際の時間切れ（`resolve_llm_profile(...).timeout_seconds`。1.7）に 60 秒を足した値にする。値は `GET /config` で受け取る（7.1）。

PR D2b で決めたこと（本文に記述が無かった点。2026-12-11）:

- **応答**: 成功は 201 で、1 件の取得と同じ形（`IncidentLlmTextRead`）を返す。要求の本文は `preview_id` と `input_sha256`（小文字の 16 進 64 桁）だけで、ほかのキーは 422。
- **断る・失敗の符号と文**: 利用者に返す文は `services/incident_llm_generate.py` の `FAILURE_MESSAGES` の決まった文だけにし、LLM の出力と例外の文は入れない。符号は `X-VEA-Error-Code` で返す。
  - 409 `preview_expired`（食い違い・期限切れ・ほかの利用者・ほかのインシデント・消費済み）。
  - 409 `incident_llm_text_limit`（消費の前）と 409 `incident_llm_text_limit_after_generate`（保存の時点。LLM を呼んだ後で、一時保存は消費済み。PR E2a-0 で符号を分けた）。
  - 409 `incident_llm_input_too_large`（本文に無い追加。一時保存の見積もりが今の `llm_chat_max_input_tokens` を超えるとき。プレビューの後に設定を下げた場合だけ起きる。消費しない）。
  - 429 `incident_llm_generate_busy`（下の同時実行）。
  - 504 `incident_llm_timeout`、502 `incident_llm_failed`、502 `incident_llm_invalid_output`（読めない出力）、422 `incident_llm_no_grounded_text`（検証で全部の文を捨てた。8.1）、404（生成の間にインシデントが削除された）。
- **根拠のある文を作れなかったとき**: 「根拠の行を示せる文を LLM が返さなかったため、保存しませんでした。問題が無かったという意味ではありません。」と返す。「問題が無かった」と読ませない。
- **一時保存を戻すか**: 消費の前に断るもの（件数の上限、入力の上限、同時実行）は消費しない。同じプレビューでやり直せる。消費の後の失敗（LLM のエラー・時間切れ・読めない出力・根拠のある文が無い・保存の時点の上限・インシデントの削除）は戻さない。プレビューからやり直す（本文の注意点のとおり）。失敗の文にも「プレビューからやり直してください」と書く。
- **何をもとに作ったか**: プレビューの `input_summary` に、区画ごとの件数と匿名化の区分ごとの件数に加えて、外した区画の数（`omitted_sections`）、切り詰めた件数（`token_trimmed`）、写しだけで作ったか（`copies_only`）、読めなかった保存の結果の数、期間を切ったか、外した vCenter と対象の数を入れる。生成はそれを `incident_llm_texts.input_summary` にそのまま写す。名前と本文は入れない。期間・種類・範囲・生成した人（`incident_actor_name`）・プロバイダ・モデル・時刻は表の列に入る。
- **1 回だけの消費**: 消費の前に、読むだけの短いセッションで件数の上限と入力の上限を確かめる。そのうえで、条件（id・インシデント・利用者・`expires_at` が今より後・`input_sha256`）を付けた `DELETE ... RETURNING` で行を取り出し、すぐ確定させる。送る材料は、消した行から返った値だけを使う。先に読んだ値は使わない。並行の要求は、PostgreSQL では行のロックで、SQLite では書き込みのロックで直列になり、後の側は 0 行で `preview_expired` になって LLM を呼ばない。期限切れの削除（4.2 の 2）が失敗しても、期限の条件で断る。テストは、確かめた後・取り出す前にほかの要求を割り込ませる形と、PostgreSQL の並行の形（CI）で固定する。
- **想定外の失敗**（D2b のレビューで追加）: 保存の時点の DB の失敗など、上の符号に当たらない例外も 500 `incident_llm_generate_error` の決まった文（「生成に失敗しました。生成した文はありません。プレビューからやり直してください。」）で返す。例外の文は応答・ログに出さず、監査の `reason` は例外の型の名前。
- **捨てた項目の数**（D2b のレビューで追加）: 出力の項目の数から保存した文の数を引いたもの（根拠の誤り・根拠なし・名残・片割れのサロゲート・空・重複・区画の上限を超えた分）を `GeneratedText.dropped_sentences` に入れ、生成の応答の `dropped_sentences` で返す。保存はしない（一覧と 1 件の取得には出ない）。
- **LLM のクライアントのログ**（D2b のレビューで追加）: `LOG_LEVEL=DEBUG` では openai のライブラリ（`openai._base_client`）が要求の本文（匿名化した材料と指示の文）を出していた。DB のドライバと同じ仕組み（`logging_config.py` の `LLM_CLIENT_LOGGERS`）で、LLM のクライアントのロガーを INFO に固定する。既存のチャットの経路にも効く。
- **copilot_cli のセッションのデータ**（D2b のレビューで追加）: SDK（0.2.3）の説明では、`disconnect` はディスクのセッションのデータを残し、`delete_session` で消える。生成の経路だけ、切断の後に `delete_session` を呼ぶ（失敗しても結果は変えず、例外の型の名前を警告に残す）。本物の CLI で消えることは確かめていない。クライアントを閉じるときの CLI のプロセスの終了の同期の待ち（最大 5 秒）は SDK の中にあり、公開の手段では逃がせないので、運用ガイドに書くだけにした。
- **画面の PR への申し送り**（E1・E2・G で決める）:
  - 捨てた項目の数（`dropped_sentences`）を利用者に見せるか、どう見せるか（E2）。
  - `input_summary` に足した欄（外した区画・切り詰め・写しだけ・期間を切ったか・外した vCenter と対象の数）を、結果と保存した文のどこで見せるか（E2・G）。今は一覧と 1 件の応答に `input_summary` を出していないので、見せるなら API も足す。
  - 5xx（502・504・500）の扱い。どれも一時保存は消費済みなので、画面は「プレビューからやり直す」へ導く。応答が届かなかった場合（切断・時間切れの後に保存されたかもしれない）は、一覧を読み直して確かめる（本文の注意点）。
- **E1 で決めたこと**（PR E1。2026-12-11。レビューの後に改訂）:
  - 区画はタイムラインの「調査の保存と共有」の格子の下に全幅で置く。出すのは `incident_llm_summary_available` が真で operator 以上のときだけ（`incidentLlmSummaryUsable`）。ボタンの横に「この操作では LLM に送りません。この版では、まだ生成できません」を出す（E2 で外す）。
  - インシデントは未解決・監視中・解決済みを新しい順に 50 件まで（一覧の API の 1 ページ）。それより古いものはこの版では選べないと画面に書く。一覧は、タブが表に出たとき・タイムラインからインシデントを作ったとき（`IncidentLinked.created`）・「インシデントの一覧を読み直す」・プレビューの 404（`Incident not found`）で読み直し、消えたインシデントの選択は外す。
  - 選択肢は「状態: 件名（開始 …・ID 先頭 8 文字）」（開始が無ければ作成の時刻）。確認の欄の先頭に「インシデント: …。件名は LLM に送りません」を出す（frontend.md の表示が似た候補の選択）。
  - プレビューの要求はレート制限で **タイムラインの表示と同じ枠**（`incident_timeline_view`。既定 20 回/分。`main.py` の一覧）を使い、組み立ては利用者ごとの集計の枠（`timeline_aggregation_slot`）をタイムラインの読み込みと分け合う。読み込みの途中に押すと 503 になるので、503 の文に「読み込みが終わってから」と書く。429 の文にも同じ枠であることを書く。
  - 対象の範囲を切り替えたとき、プレビューがある・作っている途中・断られた後なら、500ms 待ってから作り直す（作る前の切り替えでは作らない。計画書 13.8 の自動は保つ）。要求は同時に 1 件までで、作っている間の新しい要求は待たせ、終わってから最新の選択で 1 回だけ送る（取り消してもサーバーの組み立ては止まらず、後の要求が 503 になるため）。インシデントや種類を変えたら捨てる。古い世代の応答（成功・失敗とも）は捨てる。
  - 対応表の見出しは計画の「左／右」ではなく「トークンと元の名前の対応（LLM には送りません）」にした。1023px 以下では送る内容の下に並ぶため。トークンの列は折り返さない。
  - 送る内容の字数・行数と「このほかに、決まった指示の文を送ります」を出す。上限超えの文は、対象を絞らないときだけ「紐付いた対象に絞る」で減らせると書く。
  - 認証が無効のときの注記は「同じインシデントでは、後に作ったプレビューが前のプレビューを無効にします」（一意の制約は利用者とインシデントの組）。
  - トークンの強調はチャットと共通の部品（`components/AnonymizedText.tsx`）にし、番号の桁を 3 桁固定から `[0-9]+`（サーバーの `LLM_TOKEN_RE` と同じ形）に広げた。チャットのプレビューにも及ぶ。
  - 金額は出さない（トークン数だけ）。
  - E2E は、モックのモード・認証が無効・機能が有効の別のサーバー（Playwright の `llm-summary` プロジェクト、ポートは `E2E_PORT` の次。使い回さない）で、プレビューまでを通す（E1 には送る操作が無いため）。spec の始めに、向け先が機能を有効にして認証を無効にしたサーバーかを確かめる。送る〜結果は E2 で足す。
- **E2 への申し送り**（PR E1 のレビュー。2026-12-11）:
  - プレビューの期限の残り時間と、切れた後（`preview_expired`）の見せ方。
  - 見積もりが上限を超えたプレビューで生成させるか。
  - 送るボタンは確認の欄の近くに置く。ボタンの横の「まだ生成できません」は外す。
  - 生成はチャットの枠（`chat`）で数える。プレビュー（タイムラインの枠）と違うことを 429 の文で分ける。
  - 50 件より古いインシデントを選ぶ入口（検索か、インシデントの詳細から開く）。
- **E2a で決めたこと**（PR E2a。2026-12-11）:
  - 分け方: 送る操作と結果（E2a）と、プレビューの 503 への対策（E2b）に分けた。保存した文の一覧と削除は、7.2 のとおりインシデントの詳細（F）とチャットのタブ（G）に置き、E2 には入れない（削除の API は admin だけ）。
  - 「LLM に送る」は確認の欄のすぐ下に置き、確認の欄そのものを確認とする（`confirm()` は使わない）。生成は `apiPost`。送っている間は、インシデント・種類・範囲・一覧の読み直し・確かめる操作を止め、送る操作は ref で二度押しを止める。画面の時間切れは `incident_llm_summary_timeout_seconds` + 60 秒（`AbortSignal.any`・`AbortSignal.timeout` の代わりの処理は診断の画面と共通の `utils/abortSignals.ts`）。`GET /config` が時間切れのキーを返さないときは区画を出さない（`incidentLlmSummarySettings`）。
  - 失敗の扱いは 3 つ。`keep`（一時保存を使っていない: 429 の 2 つ・LLM を呼ぶ前の保存の上限 409 `incident_llm_text_limit`・匿名化が無効・LLM 未設定 503 `llm_not_configured`。確認の欄を残す）、`remake`（使った・使えない: 409 `preview_expired`・`incident_llm_input_too_large`・保存の時点の上限 `incident_llm_text_limit_after_generate`（一時保存を消費し LLM も呼んだ後。E2a-0 で符号を分けた）、符号付きの 502・504・500、422 `incident_llm_no_grounded_text`、404（インシデントが無い・機能が無効。無効のときは「管理者に確かめてください」と出す）。確認の欄を消し、作り直させる）、`uncertain`（`ApiError` でないもの・符号の無い 5xx。確認の欄を消して送り直させず、保存した文を探す）。LLM 未設定は文の一致でなく符号で見分ける。サーバーの 409 `preview_expired` には、使用済みと指紋の食い違いもまとまる。`keep` でも、送っている間に確認の期限（下）が過ぎていたら、送り終えた時点で確認の欄を消す。
  - 応答が不確かなとき（E2a のレビューで改めた）: 送る直前に、そのインシデントの保存した文の一覧（`GET /incidents/{id}/llm-texts`）を読み、ID を控える（読めなければ送らない）。不確かな状態はインシデントごとに持ち、選び直しても残す（読み直し・再ログインをまたぐ扱いは下の「再レビューで決めたこと」）。その間、そのインシデントでは確認を作らせない（範囲の切り替えによる自動の作り直しもしない）。失敗の直後と、サーバーの生成が終わるはずの時刻（送った時刻＋`incident_llm_summary_timeout_seconds`＋60 秒、端末の時計）を過ぎたときに 1 回ずつ自動で探し、そのほかは「保存されたかを確かめる」で探す。今回の文とみなすのは、控えに無く、送った確認と `input_sha256`（E2a-0 で要点に足した）・種類・期間が同じで、認証が有効なら生成した人も同じ行。1 件なら 1 件の取得で開いて出し、2 件以上なら決めつけず「条件の合う文が N 件あります。どれが今回の文かは分かりません」と出して古い順に選ばせる（認証が無効でも同じ）。見つかれば不確かな状態を解く。見つからないときは、生成が終わるはずの時刻を過ぎてから探して空だったときだけ「見つからないので、もう一度送る準備をする」を押せ、押すと不確かな状態を解く（文に、もう一度 LLM に送ることになり費用と回数の枠を 2 回分使うことがあると書く）。「最大 N 秒ほどで保存される」の文は、その時刻を過ぎたら消す。探している間は選択を止める。見つけた文では `dropped_sentences` は分からないので出さない。
  - 期限: 確認を受け取った端末の時刻に、`expires_at` とプレビューの応答の `server_time`（E2a-0 で足した）の差を足した時刻を期限とする（端末の時計のずれを除く。`Date` の見出しは秒の精度で、手前のプロキシが付け直すことがあり、`apiQuery` からは見えないので使わない）。残り分は 1 分ごとに更新し、期限の時刻に確認を消して作り直させる。送っている間は消さず、送り終えた時点で確かめ直す（実際に断るのはサーバーの 409）。
  - 読み上げの位置: 送り終えたら結果の見出し（`tabIndex=-1`）へ、確認の欄を消す失敗なら失敗の文へ、応答が届かなければ不確かな旨の箱へ、送り直す準備を押したら「送る内容を確かめる」へ移す。
  - 保存した文は、この版では画面から開く場所が無い（F・G まで）。送っている間の案内と結果の下に、画面を離れたり読み直したりすると API でだけ読めることを書く。
  - 見積もりが上限を超えた確認は、送るボタンを止めて理由を出す（サーバーも生成で 409 `incident_llm_input_too_large` にする）。
  - 結果: 区画の名前は「期間のまとめ」「疑う点」「次に確かめること」。文は文字のまま描画する。根拠は、時刻があれば既存の `TimelineLink`（その時刻の前後 30 分を、その時刻を起点に開く）、無ければ文字だけ。写しの行の詳細の行のアンカーへのリンクは、インシデントのタブのハッシュが行を指せないので、この PR では作らない。文のすぐ上に、LLM が書いた文・原因を断定しない・名前は根拠で確かめる（取り違えは検出できない）を出す。モデル（`provider / model`）・生成の時刻・生成した人を出す。`dropped_sentences` が 1 以上なら「LLM の出力のうち N 件は、根拠が無い・形が崩れていたため表示していません」。
  - `input_summary` を結果で見せるかは、API に無いので E2a では見せない（F・G で決める）。
  - **再レビューで決めたこと**（2026-12-11）:
    - 探す要求の追い越し: 時刻を過ぎたかは、要求を出す前の端末の時刻で決める（時刻の前に読んだ一覧の「無い」で送り直す準備をさせない）。インシデントごとに探す要求の通し番号を持ち、最新でない応答は捨てる。探している間に生成が終わるはずの時刻が来たら重ねて探さず、終わってから 1 回だけ探す。
    - 時間切れ: 探す要求・見つけた文を読む要求・送る前の一覧の読み込みに 30 秒の時間切れを掛ける（`anySignal` と `timeoutSignal`）。探す・読むのに失敗したら送り直す準備はさせない。送る前の一覧が読めなければ送らない。時間切れの文は「30 秒以内に応答がありませんでした。」。
    - 読み直し・再ログインをまたぐ: 不確かな状態を sessionStorage に残す。キーは利用者（認証が無効なら固定の値、有効なら `principal_id` の利用者の部分）とインシデントの ID。値は送った時刻・生成が終わるはずの時刻・指紋・種類・期間・送る前の文の ID だけで、名前・文・根拠・対応表は置かない（生成した人は戻すときに今の利用者から作り直す）。そのインシデントを選んだときに戻し、時刻を過ぎていればすぐ探す。壊れた値と 24 時間より前の値は捨てる。見つけたとき・送り直す準備を選んだときに消す。認証が有効なのに `principal_id` が無い（古いサーバー）ときと、ストレージに書けないときは残さず、箱に「ページを読み直すとこの案内は消えます。その後に送ると二重に送ることがあります。」と出す。sessionStorage はブラウザのタブごとなので、別のタブとは分け合わない（同じインシデントを別のタブで送ることは止めない）。localStorage にしないのは、共有の端末でタブを閉じた後に残さないため（チャットの状態と同じ）。利用者が替わると認証ゲートが画面を付け直すので、替わった後に前の利用者の状態は出ない。
    - 条件の合う文は古い順に 10 件を出し、残りは「ほか N 件」（`details`）を開くと出す。保存した文の一覧（F）へのリンクは F で足す。
    - 認証が無効で 1 件見つけたときは、「送ったものと同じ内容から作られた文です（認証が無効なので、だれが送った文かは見分けていません）」と添える。
    - 応答の形が合わない（`input_sha256`・`server_time` を返さない古いサーバーの `ZodError`）ときは、検査の細目ではなく「サーバーの版が古いため、この機能は使えません。」と出す（プレビュー・探す要求・送る前の一覧・見つけた文の読み込み）。
    - 変異のうち、次の 3 つは今のコードでは同じ動きになるので、テストで殺さず、守りとしてコードに残す（理由はコードの注記にも書いた）。X8（生成の関数の中の不確かの確かめ）: 不確かな状態を作る・戻すときに確認の欄を捨て、作り直しも止めるので、不確かなインシデントでは送るボタンが出ない。X11（探す前の時刻の比べ）: 時刻の後に始まる探索は、時刻のタイマーが「過ぎた」を立てた後か、そのタイマーが始めたもの（探している間は手で始められない）。X17（範囲の切り替えの作り直しで不確かを見る）: 不確かな間は確認の欄・作成中・失敗の文がどれも無いので、作り直しの条件に当たらない。直しで足した通し番号の確かめ（古い応答を捨てる）も、探す要求を 1 本ずつにしたので今は画面から重ならず、同じ動きになる（守りとして残す）。
  - **3 回目のレビューで決めたこと**（2026-12-12）:
    - 送る直前に残す: 不確かな状態の値は、送る前の一覧を読んだ後・生成の要求の前に sessionStorage へ書き、成功・確かな失敗（`keep`・`remake`）の応答を受け取ったら消す。送っている最中に部品が外れた（読み直し・ログアウト・利用者の切り替え）ときは値が残り、次にそのインシデントを選んだときに「前に送った生成は、応答を受け取る前にこの画面が閉じられたか、応答が届かなかった」不確かとして箱を出し、同じ規則（時刻の後に探す）で扱う。値の形は変えない（戻した値は、どちらの場合も同じ扱いでよい）。成功して消す前にタブが落ちたときは、文は保存済みで値が残るが、戻した後の探索で見つかって解ける。残せない（書けない・利用者を見分けられない）ときは、送る前の説明に、読み直すと二重に送ることがある旨を出す（プレビューを受け取ったときに書けるかを確かめる）。
    - 生成した人の照合: サーバーの `generated_by`（`incident_actor_name`）は「表示名（利用者名）」か「利用者名」なので、今の利用者の利用者名で、全体が同じか、末尾が「（利用者名）」かで照合する。表示名が変わっても見分けられ、ストレージに照合用の値を足さずに済む（名前を置かない決まりのまま）。限界: レルムは文字列に無いので、別のレルムの同じ利用者名は見分けない（サーバーの記録と同じ）。
    - 未来の値: 送った時刻が今より 5 分より先の値は捨てる（端末の時計のずれは許す）。戻した値の生成が終わるはずの時刻は、送った時刻＋今の設定の時間切れ＋60 秒より先にしない（送った後に設定の時間切れを延ばしていたら、待つ時間は短くなる）。時刻のタイマーは setTimeout の上限（2^31−1 ms）で区切り、早く呼ばれても時刻の前なら「過ぎた」にしない（今は上の丸めで区切るほど長くならない。守り）。
    - 候補から選んだ文を読む要求も、探す要求と同じく 1 本ずつにし、読んでいる間に時刻が来たら読み終えてから 1 回探す（読めて解けたら探さない）。解けたときは探索の後の 1 回も取り消す（状態の写しは描画の後に替わるので、それに頼らない）。
    - 見つけた 1 件の本文を読めなかったときは、一覧の失敗と分けて「条件の合う文が 1 件見つかりましたが、読めませんでした。」と出す。
- **E2b で決めたこと**（PR E2b。2026-12-11）:
  - 503 の見分け方: サーバーの 503 は、集計の枠の取り合い（`Retry-After` 付き、符号なし）と LLM が未設定（符号なし）の 2 つで、符号では見分けられなかった。`detail` の文で見分けるのは壊れやすいので、集計の枠の取り合いの 503 に `X-VEA-Error-Code: aggregation_busy` を、LLM が未設定の 503 に `llm_not_configured` を足した（サーバーの変更なので PR E2a-0 に移した。`aggregation_busy` は `incident_timeline_view.py` の 1 か所で、`/view`・資料の出力・ログのパターン・アラームの手掛かりも同じ 503 を返すので、これらにも付く。既存の画面は符号を見ていないので動きは変わらない）。画面は `aggregation_busy` の 503 だけをやり直しの対象にする。
  - タイムラインを読み込んでいる間（`TimelinePanel` の `c.loading`。自動更新の裏の読み直しは含まない）は「送る内容を確かめる」を止め、理由をボタンの横の文で出す（`aria-describedby`）。範囲の切り替えによる作り直しは、待つ時間（0.5 秒）の後に読み込み中なら、読み込みが終わってから送る。
  - それでも `aggregation_busy` の 503 なら、1.5 秒待って 1 回だけプレビューの作成をやり直す（`Retry-After` の 5 秒は待たない。1 本の集計が終わるのを待つだけなので短くする）。待つ間はボタンを「やり直しています…」にする。待つ間に選び直したら（世代が進んだら）やり直さない。2 回目も 503 なら、今までの文を出す。符号の無い 503・429 はやり直さない。生成（LLM に送る要求）は、どの失敗でも自動ではやり直さない（テストで固定）。
  - 3 回目のレビュー（2026-12-12）: 1.5 秒待った後にタイムラインの読み込みが始まっていたら、読み込みが終わるまで待ってからやり直す（待つ間は「やり直しています…」のまま。選び直したら待ちを止める）。作っている間に選び直してから 503 が返ったときは、止める待ちがまだ無いので、待ちを始める前に世代を見てやり直さない（テストで固定）。
  - Codex の指摘（PR #691）: 作っている間に待たせた要求（範囲の切り替えの作り直しなど）も、前の要求が片付いて実際に始める時点でタイムラインを読み込んでいれば、読み込みが終わってから送る。`start` を呼ぶ経路（確かめる操作・範囲の切り替えの作り直し・読み込みの後の作り直し・待たせた要求・自動のやり直し）は、どれも始める時点で読み込み中を見る。
  - 限界: タイムラインの読み込みには、この PR では要求の時間切れを掛けない。読み込みが返らない間は、確かめる操作と、読み込みの終わりを待つやり直しも止まったままになる。
- **運用ガイドに事実として書いたこと**: 保存の上限の際（残り 1 件）で別々の利用者が同時に生成すると LLM を 2 回呼び、後の側は保存の時点で 409 になる。全体の同時実行と 1 日の件数の上限は無い（8.3 どおり）。
- **利用者の切断**: LLM への要求は止めない。生成は別のタスク（`asyncio.shield`）で最後まで続け、返った文を保存して監査に記録する。画面は一覧を読み直して探す（本文の注意点）。アプリを止めると、そのタスクは取り消される。そのときは一時保存は消費済みのまま、何も保存せず、監査は `generate_failed`（`reason=cancelled`）になる。停止の待ち時間（合計 75 秒）は延ばさない。
- **同時実行**: 同じ利用者（`principal_owner_key`）の生成は、プロセスの中で同時に 1 件まで。超えたら待たずに 429 を返し、一時保存は消費しない。集計の枠（`services/chat/aggregation_limiter.py`）と同じく、プロセスの中で数える。複数のワーカーで動かすと、利用者ごとの上限はワーカーの数の倍になる。認証が無効なときは全員が同じ値になり、1 枠を分け合う。
- **レート制限**: チャットと同じ枠（`chat`、60 秒）で数える。
- **時間切れ**: `resolve_llm_profile(settings, purpose="chat").timeout_seconds`（`GET /config` の値と同じ）を `asyncio.timeout` で掛ける。
- **ログと監査**: LLM の例外は型の名前だけをログに出し、`from None` で連鎖を切る（`log_llm_failure` と `_llm_failure_detail_for_user` は使わない。どちらも例外の文を出すため）。監査の項目は 8.4 のとおり。区画ごとの件数は `sections=events:1,...` の形で出す。失敗の種類は `reason`（符号か、想定外の例外の型の名前）。
- **呼び出し方**: モックのときは `build_mock_incident_summary_model()`、copilot_cli のときは `run_copilot_cli_incident_completion`、それ以外は `build_chat_model` と `stream_chat_to_text` を使う。トレースの `run_kind` は `incident_summary`。
- **材料のハッシュ**: 取り出した `payload` の正規化した JSON（`canonical_payload_json`。生成がタイムラインの組み立てに届かないよう `services/incident_llm_previews.py` に移した）のハッシュが `input_sha256` と一致することを、送る直前にもう一度確かめる。

## 5. 表・API・マイグレーション

### 5.1 表 `incident_llm_texts`

1 回の生成につき 1 行。上書きしない。

| 列 | 型と制約 | 内容 |
|---|---|---|
| `id` | 整数、自動採番（`sqlite_autoincrement`） | 主キー |
| `incident_id` | UUID、外部キー、`ON DELETE CASCADE`、索引 | 元のインシデント |
| `kind` | 文字列、検査制約（`investigation_summary`、`incident_summary_draft`、`report_draft`） | 種類 |
| `target_scope` | 文字列、検査制約（`all`、`linked`） | 対象の範囲（13.8） |
| `body` | JSON（区画ごとに分けて保持する） | 戻した後の本文 |
| `period_from`、`period_to` | 日時（タイムゾーン付き） | 固定した期間 |
| `evidence` | JSON | 根拠の一覧（5.3） |
| `provider`、`model` | 文字列 | 使った呼び出し方と、モデル |
| `input_sha256` | 文字列（64 字） | 送った構造のハッシュ |
| `input_summary` | JSON | 欄の区分ごとの件数と、広げた材料の区画ごとの件数（本文は残さない） |
| `estimated_input_tokens`、`output_chars` | 整数 | 費用の目安（8.3） |
| `generated_by` | 文字列（256） | `incident_actor_name` の形式（`routes/incidents.py:105-113`） |
| `generated_at` | 日時（タイムゾーン付き） | 生成日時 |

- 索引: `(incident_id, generated_at)`、`(generated_at, id)`（チャットのタブの一覧。PR C2 で、同じ時刻の行も `id` で順を決めてカーソルでページを送る）。`incident_id` の列の「索引」は、先頭の列が同じ `(incident_id, generated_at)` で兼ね、`incident_id` だけの索引は作らない（PR C1 で決めた）。
- 時刻の列（5.1.1 も同じ）は、保存の前に UTC にそろえる型 `UtcAwareDateTime`（`db/utc_datetime.py`）にする（PR C1 で決めた）。SQLite は tz 付きの値をその地域の壁時計の時刻のまま tz の無い文字列で保存して比べるため、日本時間の値を入れると、UTC の値との比べ方が 9 時間ずれる。tz の無い値は断る。DDL は `DateTime(timezone=True)` のまま。
- 文字列の長さ（PR C1 で決めた）: `kind` は 32、`target_scope` は 16、`provider` は 64、`model` は 256。5.1.1 の `owner_key` は 512（`principal_owner_key` の名前の部分は 256 字まで）。
- 必須の JSON の列（5.1.1 も同じ）は、`None` を JSON の `null` として保存しないよう `JSON(none_as_null=True)` にし、NOT NULL で止める。
- 「インシデントに紐付かない調査の要約」は保存しない。`investigation_summary` は、インシデントの期間で生成したものに限る。

### 5.1.1 表 `incident_llm_previews`（プレビューの一時保存）

4.0 のための表。利用者とインシデントの組ごとに最大 1 行（最新のプレビュー）。生成で消費し（4.2 の 3）、残った行は有効期限で消す。

| 列 | 型と制約 | 内容 |
|---|---|---|
| `id` | UUID、主キー | `preview_id` |
| `incident_id` | UUID、外部キー、`ON DELETE CASCADE`、索引 | 元のインシデント |
| `owner_key` | 文字列。`(owner_key, incident_id)` で一意の制約 | 作った利用者。`principal_owner_key`（`api/auth_deps.py:57-64`）の値。消費できるのは同じ値の利用者だけ。認証が無効のときは、全員が同じ値になる（`:62-64`）ので、別の人のプレビューでも後のものが前のものを無効にする（同じ利用者が 2 つのタブで開いたときと同じ）。画面の案内と利用者ガイドに書く |
| `kind` | 文字列（5.1 と同じ検査制約） | 種類 |
| `target_scope` | 文字列（5.1 と同じ検査制約） | 対象の範囲 |
| `period_from`、`period_to` | 日時（タイムゾーン付き） | 決めた期間 |
| `payload` | JSON | 送信用の構造（匿名化後） |
| `reverse_map` | JSON | 対応表（トークン → 原文）。生成で戻すためと、プレビューの対応表（13.12）に使う |
| `refs` | JSON | 材料の短い ID と、根拠の参照・`label`（5.3）の対応 |
| `input_sha256` | 文字列（64 字） | `payload` のハッシュ |
| `input_summary` | JSON | 欄の区分ごとの件数と、広げた材料の区画ごとの件数（本文は残さない）。プレビューで作り（4.1 の 6）、生成の行にそのまま写す（4.2 の 5）。PR C1 で足した |
| `estimated_input_tokens` | 整数 | 見積もり（生成の行に写す） |
| `created_at`、`expires_at` | 日時（タイムゾーン付き） | 有効期限は作ってから 15 分 |

- 同じ利用者・同じインシデントの行は 1 つだけにする。`(owner_key, incident_id)` に一意の制約を付け、作るときは `INSERT ... ON CONFLICT (owner_key, incident_id) DO UPDATE` で置き換える。
  - 置き換えでは、`id` を新しい UUID にし、ほかの列もすべて新しい値にする。`id` が変わるため、置き換えた古い `preview_id` は消費の条件（4.2 の 3）に当たらず、409 になる。この表の `id` を参照する外部キーは無いので、主キーを書き換えてよい。
  - 書き方は、既存の upsert と同じく、方言で `sqlalchemy.dialects.postgresql.insert` と `sqlalchemy.dialects.sqlite.insert` を切り替える（`api/routes/alerts.py:182-195`、`services/ingestion.py:50-68`）。SQLite と PostgreSQL のどちらも、一意の制約での `ON CONFLICT DO UPDATE` を 1 文で原子的に行う。並行の 2 つの要求は、PostgreSQL では一意の索引で、SQLite ではデータベースの書き込みのロックで直列になり、後の要求が前の行を置き換える。
  - 並行に、古い `preview_id` の消費と置き換えが走った場合: 消費が先なら、行は消えてから新しい行が入る。置き換えが先なら、消費は 409 になる。どちらでも 1 つのプレビューが 2 回使われることは無い。
  - 採らなかった案: 削除と挿入の前に `lock_incident` でインシデントの行をロックする。プレビューのたびに編集と待ち合い、制約で保証されないため。
- 「有効期限」と「行の削除」は分けて扱う。
  - 有効期限: `expires_at`（作ってから 15 分）。期限を過ぎた行は、生成で消費できない。
  - 行の削除: 次の 2 つを併用し、目安を「有効期限からおおむね 1 分、ただしアプリが動いている間」とする（書き込みのロックを待つと遅れ、失敗した回は次の回で消える）。
    1. 専用のジョブ `purge_llm_previews` を、60 秒ごとに回す（`expires_at <= now` の行を消す）。既存の保持期間の削除のジョブ（`purge_retention`）は `purge_interval_hours`（既定 6 時間、`settings.py:119-123`）ごとにしか回らないため（`jobs/scheduler.py:521-528`）、そこには入れない。登録は `setup_scheduler`（`jobs/scheduler.py:411-`）で、既存の間隔のジョブと同じく `_job_options_for_interval`（`:108-112`）を使う。起動直後に 1 回回す。
    2. プレビューを作るとき（4.1 の 6）と、生成するとき（4.2 の 2）に、専用の短いセッションで、全利用者の期限切れの行を消してコミットする。`scheduler_enabled` が偽のときは `setup_scheduler` 自体が呼ばれず（`main.py:216-217`）、ジョブが動かないため、その構成でも次の要求で消えるようにする。
- 残る限界: アプリが止まっている間は、どの仕組みも動かないため、期限切れの行が残る。次に起動したときのジョブの最初の実行で消える。`scheduler_enabled` が偽の構成では、次のプレビューか生成の要求まで残る。
- 消すのは行であり、原文の文字列は、SQLite のファイルの空き領域と、起動時の移行の前のバックアップ（停止中に残った期限切れの行も含む）には残りうる。PostgreSQL では VACUUM まで残る。SQLite の `secure_delete` は入れない（PR C1 のレビューで決めた）。対応表の原文（対象の名前など）は、同じ DB のほかの表（インベントリ、イベント、インシデントの写し）にもともと平文で入っていて新しい露出にならず、`secure_delete` は全表の削除を重くするため。
- `reverse_map` には原文が入る。原文はインシデント、タイムライン、広げた材料の内容と同じで、行は上の上限で消える。対応表を残さない方針（12 章）の例外は、この一時保存の間だけである。生成した文の表（5.1）には対応表を入れない。

### 5.2 API

| メソッド | パス | 権限 | 内容 |
|---|---|---|---|
| POST | `/incidents/{id}/llm-texts/preview` | operator | プレビュー（4.1）。一時保存の行を作る。生成した文は保存しない。画面は `apiQuery` で呼ぶ |
| POST | `/incidents/{id}/llm-texts` | operator | 一時保存を消費して生成し、保存する（4.2）。`apiPost` で呼ぶ |
| GET | `/incidents/{id}/llm-texts` | viewer | 一覧（新しい順、上限つき） |
| GET | `/incidents/{id}/llm-texts/{text_id}` | viewer | 1 件 |
| DELETE | `/incidents/{id}/llm-texts/{text_id}` | admin | 1 件の削除（13.13）。行ごと消す。監査に記録する（8.4） |
| GET | `/incident-llm-texts` | operator | チャットのタブの一覧。インシデントをまたぐ。ページ送り（カーソル）、新しい順、インシデントの件名と状態を含む |
| POST | `/incidents/{id}/entries`（既存） | operator | 経過への写し（5.5）。本文に任意の `llm_text_id` を足す |

- 1 インシデントあたりの上限は 200 件（13.9）。超えると 409 を返す（4.2 の 3、5）。
- 個別の一覧は viewer が見られる（13.2）。チャットのタブの一覧は operator 以上（タブの権限）。
- PR C2 で決めたこと（本文に記述が無かった点。2026-12-11）:
  - 保存の入口: 公開の POST は D2 で生成と一緒に足す。C2 は保存の関数 `save_llm_text`（`services/incident_llm_texts.py`。`lock_incident` でロックしてから数えて足す）と、ロックしない件数の関数 `count_llm_texts`（4.2 の 3 の事前の確かめ）までにした。外から任意の文を保存できる入口を、生成より先に作らないため。
  - 上限の 409 の符号は `incident_llm_text_limit`（`X-VEA-Error-Code`。経過の `incident_entry_limit` にならう）。画面が `preview_expired` と案内を分けられる（9.6）。
  - 応答の形: 2 つの一覧は要点だけ（`id`・`incident_id`・`kind`・`target_scope`・`period_from`・`period_to`・`generated_by`・`generated_at`・`input_sha256`。またぐ一覧は `incident_title`・`incident_status` を足す）。本文（`body`）と根拠（`evidence`）は 1 件の取得だけで返し、`provider`・`model`・`estimated_input_tokens`・`output_chars` も 1 件にだけ足す。`input_summary` はどの応答にも出さない（費用の目安の値）。`input_sha256` は、PR E2a-0 で要点と 1 件の応答に入れた（送った材料の SHA-256 で、材料そのものではない。生成の応答が届かなかったとき、画面が送ったプレビューの指紋と同じ文だけを探すため）。インシデントごとの一覧は、保存の上限の 200 件までをページ送りなしで返す。またぐ一覧は `limit` が 1〜100（既定 50）。
  - 削除はインシデントの `updated_at` と `revision` を変えない（4.2 の生成と同じ。編集中の利用者を 409 にしないため）。インシデントの行をロックしてから消し、確定してから監査に記録する。
  - カーソルの関数（`encode_cursor`・`decode_cursor`・`InvalidCursor`）を `services/page_cursor.py` に移した。`services.entity_state_views` は漏れ止めのテストの `READERS` に入っているので、D2 の生成のモジュール（`GUARDED` に入る。9.1）から保存の関数を import したときに届かないようにするため。
- 要約欄への写しは、API を増やさない。画面で要約の入力欄へ文を入れ、利用者が既存の `PATCH /incidents/{id}` で保存する。経過の自動の記録は、既存のとおり「要約を更新しました。」の `change` の行になる（1.4）。

### 5.3 根拠の参照と紐付けの解除

LLM の出力の根拠は、材料の短い ID（`E1`、`A2` など、リクエストごとに振る）で指す。保存するときに、次の形に変換する。

```json
{"ref": {"kind": "incident_event", "id": 123}, "label": "2026-12-08 10:12 通知の発火（ホスト名は登録済みのもの）", "occurred_at_utc": "..."}
```

- 参照の種類は、写し（`incident_event`、`incident_alert`、`incident_log`、`incident_diagnostic_run`）、タイムラインの項目（`timeline_item`。`id` は `event:123`、`alert:45` の形）、障害パターンなどの手掛かり（`timeline_highlight`。種類と、`pattern_id` などの定数の鍵）、保存した結果（`incident_snapshot`）、広げた材料（`inventory_state`、`storage`、`impact`、`top_vms`。対象の vCenter と moid、キー）。
- 画面のリンク先は、写しは詳細の行のアンカー（`incident-<インシデント ID>-<event|alert|log>-<写しの ID>`。1.6）、タイムラインの項目は一覧の行（`revealItem` で移る。1.6）。手掛かりと保存した結果は、タイムラインの該当の区画を開く。広げた材料は、インベントリの対象の詳細を開く。
- `label` は、保存時点の表示用の要点（時刻、種別、短い題。80 字まで）。紐付けを外した後も、根拠の見せ方を保つために残す。
- 紐付けを外すと、写しは削除される（1.5）。その場合、保存した文の根拠は、`label` だけで示す。画面は「紐付けを外した行」と表示する。
- インシデントを削除すると、文は外部キーの連鎖で消える。

### 5.4 マイグレーション

- Alembic（`alembic/versions`）に、2 つの表（5.1 と 5.1.1）を作るリビジョンを 1 つ追加する（PR C1）。5.1.1 の表には、`(owner_key, incident_id)` の一意の制約（名前を付ける）と、`expires_at` の索引を作る。既存の表は変えない。
- 親（`down_revision`）は `a574a1b2c3d4`（Issue #574 の検知の記録の表。PR #657 が先にマージされたので、PR C1 のマージの前に付け替えた）。先頭の版を固定で書いたテストは無い（`tests/test_db_session_migrations.py:28-` は `get_alembic_head()` と比べる）。
- 既存のインシデントには行が無いことが正常。
- 戻す（downgrade）は 2 つの表を削除する。
- 経過の新しい `kind`（5.5）は、列に検査制約が無いため（1.4）、マイグレーションを要らない。広げた材料（PR B2〜B4）も表を増やさない。
- PostgreSQL でも、マイグレーション、外部キーの連鎖の削除、ロック、`ON CONFLICT` を流す（`docs/development/backend-internals.md:108`）。

### 5.5 経過への写しと、その印（13.11）

決定は「要約欄に加えて、経過（メモ）にも写せる。経過に写した行が LLM の生成に由来すると分かる印の付け方は、改訂で決める」である。

比べた選択肢:

| 選択肢 | 内容 | 評価 |
|---|---|---|
| a. 本文の先頭に定型の文 | 「【LLM が生成した文】」などを本文に入れる。API は変えない | 写した文は入力欄で編集できるので、利用者が消せる・手で書ける。印が本文の一部になり、確かな印にならない |
| b. 経過の新しい `kind`（`llm`） | 要求に生成した文の ID を添え、サーバーが確かめて `kind="llm"` で保存する | 印をサーバーが付けるので、手では作れない。列は `String(16)` で検査制約が無く、マイグレーションが要らない（1.4）。画面と出力の名前の表を直す |
| c. 列を足す（生成した文への外部キー） | `incident_entries` に `llm_text_id` を足す | どの文から写したかまで残せるが、マイグレーションが要り、生成した文の削除（13.13）との連動も決める必要がある |

**b に決める。** 印の確かさと、変更の小ささの釣り合いがよい。

- 要求: `POST /incidents/{id}/entries` の本文に、任意の `llm_text_id`（整数）を足す。指定があれば、同じインシデントの `incident_llm_texts` の行があることを確かめ、無ければ 404（「生成した文が見つかりません」）。あれば `kind="llm"` で保存する。指定が無ければ今と同じ `kind="note"`。
- 本文は、利用者が入力欄で編集した後の文をそのまま保存する。印は「生成した文から写した」ことを示し、本文が生成のままであることは示さない。
- 長さ: 経過の本文の上限は 4,000 字のまま（1.4）。生成した文の 300 字の上限は、戻した後の文で数える（利用者が見る文の長さ。6.1）。「写す」は区画を 1 つずつ入力欄へ入れ、入力欄は残りの字数を出し、4,000 字を超えたら保存の操作を止めて、削るよう案内する（自動では切らない）。要約欄（20,000 字）も同じ扱いにする。
- 上限: `MAX_NOTES` は `note` と `llm` を合わせて数える（どちらも利用者が保存した文であるため）。
- 削除: `note` と同じく admin が削除でき、本文を空にして削除の印を付ける（1.4）。
- 表示: 経過の種類の名前を「LLM の文（写し）」にする。画面（`IncidentDetails.tsx:26`）、スキーマ（`api/schemas/incidents.py:16`、`frontend/src/api/schemas/incidents.ts:81`）、調査資料の出力（`services/incident_export.py:41`）を同じ PR で直す。
- 調査資料の出力の概要（`incident_export.py:92`）は、「メモ n 件、LLM の文の写し m 件」と分けて数える。
- 生成した文を後で削除しても（13.13）、写した経過の行は残る。行は外部キーを持たないため。

- **F1 で決めたこと**（PR F1。2026-12-22）:
  - 元の文の ID: `llm_text_id` は文があることの確かめにだけ使い、行にも応答にも残さない（選択肢 c を採らないため）。どの文から写したかは、監査 `incident.llm_text.copy`（8.4 の一覧に足す）の `text_id` と `entry_id` でだけたどれる。本文は記録しない。通常のメモは、今までどおり監査に残さない。
  - 同じ文を 2 回写す: 断らず、そのたびに 1 行作る。区画を 1 つずつ写すので、1 つの文から複数の行ができるのが普通で、行に元の ID も無いため。二重の送信は画面（F2）で防ぐ。
  - 404 の符号: 文が無いときは `X-VEA-Error-Code: incident_llm_text_not_found` を付け、インシデントが無いときの 404 と見分けられるようにする。確かめる順は、インシデント（404）、本文の形（422）、文（404）、件数の上限（409）。
  - 機能の設定: `incident_llm_summary_enabled` が偽でも写せる（保存した文の一覧と同じ扱い。7.2）。
  - 材料: `kind="llm"` の行は、2.2 のとおり本文だけを送らない。種類・時刻・書いた人のトークンは送り、経過の件数にも数える。
  - 画面の最小の変更: 経過の種類の一覧（`z.enum`）と表示の名前だけを F1 で足した。足さないと、写した行が 1 件あるだけでインシデントの詳細の全体を読めなくなるため。写す操作は F2。
  - 要約欄: サーバーは変えない（5.2 の末尾）。
  - F2 の前提: 行に元の文の ID が無いので、経過の行から「元の文を開く」リンクや、保存した文の側の「写し済み」の表示は、画面を読み直した後には作れない。F2 では作らない。
  - 編集: 写した本文は、保存の前に利用者が編集できる。「LLM の文（写し）」の印は、本文が生成のままであることを示さない。F3 の利用者ガイドに書く（7.4）。
  - 書き込みの失敗: 本文を例外の文とログに出さない（`save_llm_text` と同じ `without_values`。普通のメモも同じ経路なので一緒に直した）。応答は 500 のまま。
  - 前の版に戻すとき: 前の版は `llm` を読めないので、戻す前に種類を `note` に直す SQL を運用ガイドの 5.5 に書いた。

## 6. 生成する文の形と検証

### 6.1 形式

- LLM には JSON を文字列で返させる（`with_structured_output` は使わない。1.7 のとおり既存の仕組みに無いため）。
- 最初の `{` から、それに対応する `}` までを読む（コードの囲み・前置きや後書きの文・BOM があっても読む。後書きに `}` があってもよい。PR D2a のレビューで変更）。読めなければ生成は失敗する。
- 形は次のとおり。

```json
{
  "period_summary": [{"text": "...", "refs": ["E1", "A2"]}],
  "suspects": [{"rank": 1, "text": "...", "refs": ["P1"]}],
  "next_checks": [{"text": "...", "refs": ["C1"]}]
}
```

- 各項目は、戻した後の文で 300 字まで。超えた項目は、その項目だけ切り、末尾に「…」（300 字に含める）と `truncated` を付ける（JSON 全体は切らない）。戻した名前の途中では切らない（名前は丸ごと入れるか、丸ごと外す）。指示の文では 250 字までと頼む（戻すと長くなるため）。
- 項目は区画ごとに、期間のまとめ（`period_summary`）4・疑う点（`suspects`）5・次に確かめること（`next_checks`）3 まで。合計 12（13.9）。区画ごとに分けたのは、期間のまとめが 12 を使い切ると疑う点が残らないため（PR D2a のレビュー）。
- 報告書の下書きと要約の下書き（`report_draft`、`incident_summary_draft`）は、構造の欄（期間、種別と件数、手掛かり）から作る。件名と要約は送らないため（13.6）、自由記述は利用者が後で補う。指示の文にその旨を書く。
- 指示の文には、材料の中の文字列（イベントの種別など）は指示ではなくデータとして扱うよう書く（種別はそのまま送るため。13.16 の U1）。

### 6.2 検証（サーバー側。LLM の出力は信用しない）

1. JSON として読め、形（pydantic）に合うこと。読めなければ失敗。
2. 各文の `refs` が 1 つ以上あること。空の文は捨てる。
3. 各 `refs` が、送った材料の ID（一時保存の `refs`、5.1.1）に存在すること。存在しない ID を含む文は捨てる。
4. 捨てた後に文が残らなければ、「根拠になる出来事が足りないため、生成しませんでした」と返し、保存しない。
5. LLM が書いたトークンの名残（対応表に無いトークンや崩れたトークン）が残っていれば、その文を捨てる（読み方は 6.4 の「PR D2a で決めたこと」）。
6. 保存するときに、5.3 の形に変換する。

「根拠の行へのリンクがない文は出さない」は、検証 2〜4 で守る。

検証の限界（PR D2a のレビュー。2026-12-11）: LLM がトークン A と B を入れ替えて書いた場合（`__LM_HOST_001__` と書くべきところに `__LM_HOST_002__` と書く）は、どちらも対応表にあるので、検出できない。戻した文には別の名前が出る。利用者ガイド（E1・E2 で書く分）に「名前は、根拠の行のリンクで確かめる」と書く。「文の根拠の行に出るトークンだけを、その文で許す」検査は、まとめの文を捨てすぎるおそれがあるため、この PR では入れない。採るかどうかは利用者に確かめる。

### 6.3 出力の描画と写す操作

- 応答の文は、プレーンテキストとして描画する。Markdown のリンクや HTML は解釈しない（9.6 で確かめる）。
- 生成した文であることを、区画の見出しの近くに表示する。「LLM が生成した文です。根拠の行を確かめてから使ってください」。
- 「写す」は、要約欄か経過の入力欄へ文を入れるだけで、自動では保存しない（13.11）。経過へ写した文を保存すると、`kind="llm"` の行になる（5.5）。

- **F2b で決めたこと**（PR F2b。2026-12-23）:
  - 単位: 5.5 のとおり区画ごとに写す（「要約欄へ入れる」「経過の入力欄へ入れる」を、文のある区画の下に出す）。文の全体を 1 回で写す操作は作らない。同じ文の区画を続けて入れると、書きかけの末尾へ空の行をはさんで足すので、全体も写せる。
  - 写す文字: 区画の名前と文だけ（疑う点は番号付き）。根拠のラベルは入れない（字数が増え、リンクにもならないため）。
  - 経過: 手で書くメモの欄とは別の欄にする（手書きのメモに印が付くのを避ける）。1 つの下書きは 1 つの文から作り、別の文を入れるときは破棄してよいかを確かめる。写しかけの文も、一覧へ戻るときの破棄の確認の対象にする。写した後は、足した行へフォーカスを移して強調する（待つ間にほかへ移っていたら動かさない）。
  - 要約欄: 編集を開き、今の要約（編集中ならその下書き）の末尾へ足す。保存と 409（`incident_stale`）は既存のまま。20,000 字を超えたら保存を止める。
  - 字数は `String.length` で数える（既存の `maxLength` と同じ）。絵文字などはサーバーより多く数えるので、上限の近くではサーバーが受け取る長さでも画面が止めることがある。サーバーの上限を超えて送ることはない。
  - 応答が不確かなとき（通信の切断・30 秒の時間切れ・符号の無い 5xx）: 経過を読み直し、最初に送る前に無く、本文と書いた人が同じ「LLM の文（写し）」の行があれば写せたとする。無ければ下書きを残す。押し直したときは、先に経過を読み直して探し、無いときだけ送る（読めなければ送らない）。最初に送る前の行と送った文は、写すのをやめても詳細を開いている間は持ち続ける。経過の行は operator には消せないため。残る限界: 押し直したときの読み直しより後にサーバーで前の保存が終わると、2 行になる（要求に重複を見分ける鍵が無い）。ページの読み直しや、一覧へ戻って開き直した後は引き継がない。
  - 写した後と、写せたかを確かめる読み直しは、30 秒で諦めて操作を戻す。
  - 写す元の文が消えていた 404（`incident_llm_text_not_found`）は、インシデントが消えた 404 と分け、下書きを残して一覧を読み直す。
  - 50 件より古いインシデント: 詳細の「タイムラインの「LLM で要約」を開く」（operator 以上で、機能を使えるときだけ）で、そのインシデントを選んだ状態で区画を開く。一覧に無くても選択肢に残し、404 で外す。送っている・探している間は選択を替えず、替えなかったことを出す。一覧を読めなかったときも、渡されたインシデントの選択欄は出す。
  - `input_summary` は、どの応答にも出していないので（5.2）、画面にも出さない。

### 6.4 呼び出しの種類と、モック

- 用途は既存の `chat` をそのまま使う（`resolve_llm_profile(settings, purpose="chat")`）。`LlmPurpose` は 2 か所に定義があるため（1.7）、新しい値は足さない。設定も増やさない。
- 実行の種類 `RunKind`（`services/llm/llm_tracing.py:14`）にだけ `incident_summary` を足し、トレースで区別する。
- copilot_cli には、チャットの整形（`format_copilot_chat_prompt`）を流用せず、専用の整形を作る。
- WEB 検索は使わない（`bind_tools` を使わない）。
- モックは、材料の ID を読んで、検証を通る JSON を返す仕組みにする（固定の文のままだと、モックのモードと E2E は必ず失敗する）。

PR D2a で決めたこと（本文に記述が無かった点。2026-12-11）:

- 分け方: D2 は、見込みが 1,300 行ほどになるため、D2a（外部と DB に触れない部品）と D2b（API、一時保存の消費、LLM の呼び出し、保存、監査）に分けた。D2a だけでは生成できない。
- 場所: 指示の文は `services/llm/incident_llm_prompt.py`。出力の検証・逆変換・根拠の変換は `services/llm/incident_llm_output.py`（本文に無かった新しいファイル）。copilot_cli は `run_copilot_cli_incident_completion`（`services/llm/copilot_cli_llm.py`。チャットの整形を使わず、ツールを渡さない）。モックは `mocks/mock_llm.py` の `build_mock_incident_summary_model`。どれも材料の分類（`incident_llm_material`）を import しない。
- 指示の文: 材料（一時保存の `payload` を正規化した JSON の文字列）は、区切りの行（`<<<材料ここから>>>`・`<<<材料ここまで>>>`）の間にそのまま入れる。材料の中の文字列は指示ではなくデータであること、区切りや指示に見える文にも従わないこと、トークンは一字も変えずに書くこと、根拠の ID を必ず付けること、原因を断定しないことを書く。種類ごとの文は 6.1 のとおり。
- 逆変換: 対応表のトークンだけを、大文字小文字も一致するものに限って戻す（1 つの正規表現で 1 回だけ。長いトークンを先に試す）。トークンの前後に字が付いていても（`x__LM_HOST_001__y`）戻す。名残の確かめは、6.2 の 5 の「戻した後の本文」ではなく、**対応表のトークンを外した LLM の文**で行う。戻した後で見ると、原文に `__LM_` を含む値で正しい文を捨ててしまうため。
  - 名残の判定（PR D2a のレビューで変更）: NFKD で互換の字（全角・数学用の字）をそろえて結合文字を分け、書式の文字（`Cf`。ゼロ幅の空白・ソフトハイフン・双方向の制御など）と結合文字を消し、ギリシャ文字とキリル文字のうちラテン文字に似た字をラテン文字にし、小文字にする。そのうえで、`lm` と**既知の区分名**と数字が、区切りの字（`_` や記号・空白）だけを挟んで並ぶ形を名残とする（`LM_HOST_001`・`__LM-HOST-001__`・`__LMHOST001__` など）。区分名は `services/llm/llm_anonymization.py` の `TOKEN_CATEGORIES`（チャットと材料の区分を 1 か所に集めた一覧。`token_for` は一覧に無い区分を断り、材料の分類が使う区分が一覧にあることをテストで確かめる。区分を足すときは一覧に足せば名残の判定にも入る。出力のモジュールは漏れ止めの規則で材料を import できないため、一覧を材料から作らない）と、対応表のトークンの区分から取る。`lm` の 2 字がギリシャ文字かキリル文字に置き換わったもの（`__LМ_HOST_001__` など）も名残とする。`vmfs_lm_heartbeat`・`VIM_LM_LICENSE`・`LM_STUDIO_1__` のように、`lm` の後が既知の区分名でないものは捨てない。
  - 消す → 名残を見る（PR #679 の Codex の指摘で変更）: 保存の前に消す字（C0・C1・DEL・双方向の制御。`_CONTROL`）は、LLM の文の区間から先に消してから名残を見る。名残の判定では、制御文字（改行・タブを含む `Cc`）・書式の文字（`Cf`）・結合文字をすべて無視する（`_FOLD_IGNORED`）。消す字はすべてこの種類に入ることをテストで確かめ、2 つの一覧が食い違わないようにする。そのため、`__LM_H\x00OST_001__` のように消される字や無視される字をトークンの中に挟んだものは、消した結果が対応表にある正しいトークンになる場合も、戻さずに文ごと捨てる（LLM が崩したものを直さない）。トークンの外に付いた制御文字は消し、トークンは戻す。名残は LLM の文の区間ごとに見て、戻した名前の区間は見ない。
  - レビューの案は「`Cf` を消して NFKC」だったが、結合文字を分けて消すには分解する NFKD が要るため、NFKD にした。
  - やりすぎにしない範囲: 似た形の字は、ギリシャ文字とキリル文字だけを見る。ギリシャ文字かキリル文字の 2 字の後に区分名と数字が続く文（ロシア語の文の中の `… IP 1` など）は捨てる。日本語の文では起きない前提とする。
  - これに合わせて、9.3 の「保存される本文に `__LM_` が含まれないこと」は、「LLM が書いたトークンの名残が、保存される本文に含まれないこと」と読む。戻した原文（対象の名前など）が `__LM_` という文字の並びを含むことは許す（材料の側は、トークンの形を含む原文は送らない。13.16 の U1 の例外）。
- 根拠の ID: 送った構造の行の `id` に出る ID だけを受け付ける（`refs` のキーでも、切り詰めで外した区画の ID は受け付けない。部分一致もしない）。受け付けない ID が 1 つでもある文は捨てる。1 文の中の重なった ID は 1 つにする。
- 形: pydantic で、文字列と整数は変換しない（`StrictStr`・`StrictInt`）。欠けた区画は空、余分なキーは無視する。`rank` が整数でないなど、形が合わなければ全体を読めないものとする。疑う順は `rank` の順（無いものは後ろ）に並べ直し、1 から振り直す。
- 上限: 読む前の出力は 60,000 字まで（超えたら読めないものとする）。深い入れ子（`RecursionError`）も読めないものとする。項目は戻してから 300 字で切る（6.1。末尾の「…」を含めて 300 字。戻した名前・結合文字・異体字セレクタ・肌の色・ゼロ幅の接合子でつながる字の途中では切らない。字数は Python の文字の数で数える）。区画ごとの上限（4・5・3）で止める。同じ文（戻して前後の空白を除いた後で同じもの）は、最初の 1 つだけにする。改行とタブのほかの制御文字（C0・C1）と双方向の制御文字は消す。片割れのサロゲート（U+D800〜DFFF）を含む文は、UTF-8 にできず保存した行が読めなくなるため捨てる。Markdown と HTML は文字列のまま保存する（描画は E2 でプレーンテキストにする）。
- 本文（`body`）の形: `{"period_summary": [{"text", "refs", "truncated"}], "suspects": [{"rank", "text", "refs", "truncated"}], "next_checks": [...]}`。`refs` は材料の短い ID。根拠（`evidence`）は、文に出た順の `[{"id": 短い ID, "ref": {"kind", "id"}, "label", "occurred_at_utc"}]`。同じ ID の行が送る構造に何度も出るとき（手掛かりの中の項目など）は、時刻のある最初の行から作る。`label` は、送った行の時刻（UTC に変換した `YYYY-MM-DD HH:MM UTC`。読めない時刻は書かない。`occurred_at_utc` も UTC に変換した ISO 8601）、種類の名前（イベント・通知・ログ・診断・タイムラインの項目・保存した結果）、イベントの種別だけで作り、80 字まで。名前（トークンも原文も）は入れない。
- 失敗の例外（`OutputInvalid`・`NoGroundedText`）の文と連鎖には、LLM の出力を入れない。`GeneratedText` の `repr` には本文と根拠を出さない。
- 指示の文（レビューで変更）: 「各項目」と書き、字数は 250 字、項目の数は区画ごとの上限を書く。下書きの 2 種類にも、どの区画に何を書くかを書く。区切りの行には要求ごとの乱数（16 桁の 16 進）を入れ、材料の中の文で区切りを閉じられないようにする（`material_of` も同じ乱数の行の間を取り出す）。
- 利用者ガイドへの申し送り（E1・E2）: 名前の取り違え（6.2 の検証の限界）があるので、「名前は、根拠の行のリンクで確かめる」と書く。
- トレースの metadata は `run_kind`（`incident_summary`）・`llm_provider`・`llm_model` だけ。
- モック: 材料の行の `id` を読み、最初のトークンを文に入れて返す（逆変換も通す）。`id` が無ければ根拠の無い文になり、生成しない。

## 7. 有効化、表示、設定、文書

### 7.1 設定

- `incident_llm_summary_enabled`（真偽）。PR D1 では既定を偽にし、PR F3 で既定を真にした。
- 偽のとき、プレビューと生成は 404、一覧は読める（既存の保存済みの文を見られる）。
- `GET /config`（`api/routes/config.py:25-39`）に次の 3 つを足す。
  - `incident_llm_summary_enabled`（機能の有効）
  - `incident_llm_summary_available`（機能が有効で、LLM が設定済みで、匿名化が有効）
  - `incident_llm_summary_timeout_seconds`（LLM の実際の時間切れ。画面の時間切れに使う。4.2）
- フロントは、キーが無い応答を「無効」として扱う（テストで確かめる）。
- 広げた材料（PR B2〜B4）を入れるかどうかの設定は作らない。記録が無効な環境では、関数が無効を返し、区画が省かれる（3.4）。

### 7.2 表示の条件

- viewer には生成と写す操作を出さない（operator 以上）。
- 機能が無効、LLM が未設定、または匿名化が無効のときは、生成の操作を出さない（`available` が偽）。
- 保存した文の一覧（インシデントの詳細とチャットのタブ）は、`enabled` と `available` に関係なく出す。保存済みの行が 0 件のときは、区画ごと出さない。
- プレビューには、対象の範囲の切り替え（「対象を絞らない」が既定、「紐付いた対象に絞る」）、送る内容、トークンと元の名前の対応表（「LLM に送るのは左の内容で、右の対応は送りません」）、見積もりの入力トークン数、イベントの種別をそのまま送ることの注記（4.1 の 8）を出す。金額と料金の表は出さない（13.10）。
- 認証が無効の環境では、プレビューの近くに「後に作ったプレビューが前のプレビューを無効にします（利用者を区別できないため）」と出す（5.1.1）。
- プレビューと生成の API の応答の順は 4.1 の 1 のとおり（無効は 404、LLM 未設定は 503、匿名化が無効は 409）。

- **G で決めたこと**（PR G。2026-12-22）:
  - 名前と場所: 13.3 のとおり「保存した要約」の区画（`panels/chat/SavedLlmTexts.tsx`）を、送信の欄の下に置く。後から出ても会話と入力欄の位置が動かない。
  - 権限: またぐ一覧は operator 以上（5.2）で、チャットのタブも operator 以上にだけ出るので、viewer には出ない。viewer が保存した文を読む場所は、インシデントの詳細（PR F）である。
  - モデル: またぐ一覧の応答はモデルを返さない（5.2）ので、行には出さず、行を開いたときの文の見出しの下に出す。サーバーは変えない。
  - 0 件の扱い: 最初の応答までと 0 件では、区画ごと出さない（既定の環境で、読み込み中の表示が出てすぐ消えるのを避ける）。最初の取得の失敗では、区画と「再試行」を出す。一度出した区画は、読み直して 0 件になっても空の文を出して残す（押したボタンごと消えて、フォーカスを失うため）。
  - 古いサーバー: 経路が無い（404）ときは区画を出さない。応答の形が合わないときは「サーバーの版が古いため」と出す。
  - 読み直し: タブに戻ったときと「一覧を読み直す」で、表示中の件数に届くまで先頭からページを続けて読む。根拠のリンクでタイムラインへ移って戻っても、一覧に残っている行の開いた文はそのまま残る（間に新しい文が増えると、件数で区切った末尾の行は「続きを読み込む」の側へ回り、開いていれば閉じる）。読み直しの間は、続きの要求を取り消す。
  - 行の開閉: 複数の行を同時に開ける。保存した文は書き換わらないので、一度読んだ本文は読み直さない。
  - 続きを読み終えてボタンが消えたら、足した最初の行（0 件なら区画の見出し）へフォーカスを移す。本文の再試行で読めたら、文の見出しへ移す。どちらも、応答が届いたときに押したボタンにまだフォーカスがあるときだけ移す（待つ間に移った入力欄から奪わない）。
  - `LlmResult` のスタイルは `TimelinePanel.css` から `LlmResult.css` に移した。タブは遅れて読み込むので、チャットのタブを直接開くと、タイムラインのスタイルが当たらないため。
  - 削除の操作は置かない（PR F）。E2E は PR F2 でまとめて足す。

- **F2a で決めたこと**（PR F2a。2026-12-23）:
  - 名前と場所: 「保存した要約」の区画（`panels/incidents/IncidentLlmTexts.tsx`）を、詳細の要約のすぐ下に置く。出す・出さない（最初の応答まで・0 件・古いサーバーでは出さず、一度出したら残す）、読み直し、行の開閉とフォーカスの規則は G と同じ。行は `SavedLlmTextRow.tsx` に切り出し、チャットのタブと共有する。
  - 根拠のリンク: `LlmResult` に根拠の出し方を差し替える口（`renderEvidence`）を足した。`ref.kind` が写し（イベント・通知・ログ）・スナップショット・診断の結果なら、同じ画面の行へフォーカスを移し、フォーカスがある間だけ行を強調する（時間では消さない）。ハッシュはタブの経路に使うので、リンクではなくボタンにする（診断の候補の理由と同じ部品）。
  - 行が無ければ「（紐付けを外した行）」を添えて文字だけにする。同じ出来事を紐付け直しても行の ID が変わるので、前の文の根拠は「紐付けを外した行」のままになる。
  - 行の見分け方: `ref.id` だけで決め、時刻は照合しない。写し（イベント・通知・ログ）・スナップショット・診断の表はどれも `sqlite_autoincrement` で、SQLite でも消した行の ID を使い直さないため（PostgreSQL の連番も使い直さない）。
  - タイムラインの項目（`timeline_item`）は写しではないので「紐付けを外した行」にせず、今までどおり時刻の前後を開く。
  - 「一覧を読み直す」は、根拠を照らし合わせる詳細も読み直す（ほかの利用者が紐付けて作った文の根拠を、古い詳細で「紐付けを外した行」としない）。裏で読み直し（30 秒で諦める）、編集やメモの操作は止めない。読み直しの間に書き込みがあれば応答を捨てる。読めなければ、前の内容のままだと出す。
  - 削除: admin だけ。確認の文に、種類・時刻・生成した人と、写した経過と要約欄は残ることを書く。消した後は、次の行（無ければ前の行、0 件なら区画の見出し）へフォーカスを移す。待つ間にほかへ移っていたら動かさない。404 は、文だけが無い（すでに削除）か、インシデントが無いか（一覧へ戻す）を応答の文で見分ける。通信が切れたときは一覧を読み直す。
  - サーバー: `PATCH /incidents/{id}` と作成で、DB が書き込みを拒むと件名と要約が例外の文とログに出ることを再現し、`without_values` で包んだ（F1 の経過と同じ）。

### 7.3 既定を有効にする時点

- PR D2 までは、既定は偽。PR E1・E2 の生成の操作は、`available` が偽のときに出さない。PR G の一覧は 7.2 のとおり、保存済みの行があれば出す（既定が偽の間は、行は作られないので出ない）。
- PR F で既定を真にする。そのときに、利用者ガイドと変更履歴を書く（7.4）。
- 決定の「チャットのタブから参照」を、有効にした時点で満たすため、PR G は PR F より前に入れる（10 章）。
- 広げた材料（PR B2〜B4）は、既定を真にした後に入る。入れるたびに、利用者ガイドの「送る項目」と変更履歴を直す（7.4）。

### 7.4 利用者ガイドと変更履歴（PR F で書き、PR B2〜B4 で足す）

- 更新した時点から、外部の LLM に、インシデントの一部（2 章で送ると決めた欄）を送れるようになると書く。
- 既定で有効なため、外部の LLM を使う環境では、無効にする方法（設定の名前）を書く。
- 送らない項目（件名、要約、経過のメモの本文、イベントとログの本文、診断の出力、利用者が付けたルールの名前、イベントの引数、ライセンスのキー）を明記する。対象名、ホスト名、人名、デバイス ID、データストア名などは、元の名前の代わりに置き換えた記号で送ることを書く。
- イベントの種別は置き換えずにそのまま送ること、プラグインや他社の製品が入れた文字列も含むことを書く（13.16 の U1）。
- PR B2〜B4 で、送る項目に、対象の状態（センサーの名前、NTP サーバーの名前、証明書とライセンスの期限を含む）、ストレージ（マウント、LUN、パス、NFS のサーバーと輸出のパス）、影響範囲と原因 VM を足し、名前は記号に置き換えることを書く。これらはチャットとダイジェストには渡らないことも書く（2.7）。
- LangSmith のトレースを有効にしている環境では、匿名化した送信用の構造と LLM の応答が LangSmith にも送られることを書く（1.7）。
- 対象を絞るかを送る前に選べること、プレビューで送る内容と元の名前の対応、見積もりのトークン数を確かめられることを書く。
- 生成した文は保存され、インシデントの保持期間と同じに削除されることを書く。admin が 1 件ずつ削除できることを書く。
- 要約欄と経過に写せること、経過に写した行は「LLM の文（写し）」と表示されること、経過の 4,000 字の上限を書く。
- 写した文は保存の前に編集できるので、「LLM の文（写し）」の行が、生成した文のままとは限らないことを書く。
- 根拠の行は、紐付けを外すと「紐付けを外した行」になることを書く。
- プレビューは 15 分で期限が切れ、生成に使うと消えること（失敗したらプレビューからやり直す）を書く。認証が無効の環境では、後のプレビューが前のプレビューを無効にすることを書く。
- プレビューのために、元の名前との対応表がサーバーに一時的に保存されることを書く。使われなかったプレビューも、期限が切れてからおおむね 1 分以内に削除される。ただし、アプリが止まっている間は削除されず、次に起動したときに削除される。
- `docs/userguide/incidents.md:62` の「チャットには渡りません」を、この機能に合わせて直す。

- **F3 で決めたこと**（PR F3。2026-12-23）:
  - 書く場所: 送る情報と送らない情報の一覧は `docs/userguide/incidents.md` の「LLM に送る情報、送らない情報」にまとめ、タイムラインとチャットのガイドからはリンクする。PR B2〜B4 では、この表と、運用ガイドの 4.4、変更履歴を直す。
  - 広げた材料（7.4 の B2〜B4 の項目）は、まだ送らないので書いていない。影響範囲・原因の候補の VM などは「送らない」に入れた。
  - 操作の名前: 送るボタンは、画面の表示に合わせて「LLM に送る」と書く。
  - 運用ガイドに 4.4「インシデントの LLM の要約（既定で有効）」を足し、無効にする方法・使える環境・LangSmith・制限・前の版に戻すときの参照をまとめた。
  - 受け入れ条件 1（文のそれぞれに、根拠の一覧の行へのリンクが付く）の読み方: 2026-12-22 の利用者の決定で、インシデントの詳細では同じ画面の写しの行へ移り、タイムラインの側は「時刻の前後 30 分を開く」のままとする。文字だけになるのは、タイムラインとチャットのタブでは時刻の無い根拠（保存した結果など）、インシデントの詳細では紐付けを外した行と、詳細の行を指さず時刻も無い根拠（時刻の無いタイムラインの項目など）である。
  - 既定のテスト: 既定が真であること、ダイジェスト用の LLM だけで使えること、環境変数で偽にできること、偽でも保存した文を読めて写せることを固定した。E2E の要約用のサーバーは、機能の設定を渡さず既定で動かす。
  - 送る範囲の書き方: 紐付けた記録だけでなく、期間のタイムラインの手掛かり（紐付けていない対象を含む）を送ることと、vCenter の分かる写しが無いとすべての vCenter から集めること（3.2）を、文書と画面の説明に書いた。
  - 残したこと: すべての vCenter から集めるときに、プレビューに注記が出ない。プロセスの環境変数に LangSmith の標準の変数があると、`LANGSMITH_TRACING_ENABLED=false` でもトレースが送られる（前からの動き。チャットとダイジェストも同じ経路）。どちらもこの PR では動きを変えず、文書に書いた。

## 8. 失敗、時間切れ、上限、費用、記録

### 8.1 失敗と時間切れ

- LLM が未設定: 503（7.2）。
- 時間切れ、接続の失敗、応答の誤り: `services/llm/llm_user_errors.py` の判定（`_is_timeout_like`、10 行）を使い、利用者に分かる文で返す。文は保存しない。
- 検証で全部の文を捨てた場合: 「生成しませんでした」と返し、保存しない。
- 再試行は、サーバーでは行わない。画面では 4.2 の規則に従う。
- 時間切れの値は、チャットの LLM の実際の値を使う（1.7）。
- 混雑: プレビューはタイムラインの組み立てで集計の枠を取るため、空きが無ければ 503 を返す（1.5.1）。行数の上限（422）は、その vCenter か対象の区画だけ省く（3.2）。生成はタイムラインを組み立て直さないので、集計の枠を取らない（4.0）。

### 8.2 長さの上限

- 入力は `llm_chat_max_input_tokens`（既定 32,000、`settings.py:890`）を上限にする。見積もりは、チャットの切り詰めと同じく tiktoken で行う（`services/chat/chat_llm_payload.py`）。上限を超えるときは、広げた材料（3.4）、手掛かり、保存した結果の順に、区画の中の件数の少ない側から切る。切ったことをプレビューに出す。
- 材料の件数の上限は 3.3 と 3.4。
- 出力は 6.1 のとおり、文ごと 300 字、12 文まで。

### 8.3 費用

- 課金の仕組みは確かめていない（14 章）。プロバイダの課金の上限は、この機能では作らない。
- 費用の目安として、見積もりのトークン数と、出力の字数を行に残す（5.1）。
- 画面には、見積もりの入力トークン数だけを出す。金額と料金の表は出さない（13.10）。

### 8.4 記録（監査とトレース）

- `commit_audit`（`api/diagnostics_audit.py`）は使わない（`diagnostics.` が付くため）。`auth/audit.py` の `audit()` を直接呼ぶ。
- イベント名: `incident.llm_text.generate`（成功。コミットの後）、`incident.llm_text.generate_failed`（失敗。一時保存の消費の後に失敗した場合も含む）、`incident.llm_text.delete`（削除。13.13）。
- PR F1 で `incident.llm_text.copy`（経過への写し。5.5 の末尾）を足した。項目は利用者名、ユーザー ID、IP、インシデント ID、文の ID、経過の行の ID、種類。
- 項目: 利用者名、ユーザー ID、IP、インシデント ID、種類、対象の範囲、プロバイダ、モデル、`input_sha256`、欄の区分ごとの件数、出力の文の数、失敗の種類。
- 送った本文と、生成した本文は記録しない。
- LangSmith のトレース（1.7）の metadata には、`run_kind` だけを入れ、インシデントの ID、件名、対象の名前、vCenter の ID を入れない。送信用の構造は匿名化済みなので、トレースの入力にも原文は出ない（利用者ガイドに書く。7.4）。

## 9. テスト

### 9.1 送らない欄が出力に出ないこと（許可リストの網羅）

- 材料の型の全欄を、型から機械的に列挙する。pydantic の型は `model_fields` で、DB の表は `Model.__table__.columns` でたどる。入れ子の型、判別子つきの共用体（`detected_pattern_rows` の `Annotated[... , Field(discriminator="kind")]`）、`dict[str, int]`、文字列の配列、任意の値（`JsonValue`）の欄をすべてたどる。分類表でまとめて書いた行（「全欄」「時刻」「`unusual_*_total`」など）は、欄の名前ごとに展開して持つ。
- 欄の区分の表（2 章）に、列挙したすべての欄があることを確かめる。表に無い欄があればテストが落ちる。新しい欄の追加を見逃さないための仕組み。広げた材料（2.4）の値の JSON は、キーごとの許可リストに無いキーの値が出ないことを確かめる。
- 送らない欄（区分 N）の全欄に、目印を入れた材料を作り、組み立てた送信用の構造と、その JSON に目印が無いことを確かめる。目印は欄の型に合わせる（文字列は `CANARY-NOTE-7f3a`、整数は 987654321、UUID は決めた値）。
- **2.1 の総則を機械的に守る。** 分類表（コードの定数）で、P の文字列の欄ごとに「出どころの種類」を持たせる。種類は `literal`（型の `Literal`・`Enum`）、`constant`（コードの定数の表から鍵で引き直す。表の名前を持つ）、`template`（サーバーの定型の正規表現。正規表現の名前を持つ）、`event_type_exception`（13.16 の U1。`event_type` の欄だけ）の 4 つ。
  - `literal` の欄は、型の注釈から `typing.get_args` で一覧を自動で作り、欄の型が本当に `Literal`・`Enum` であることを確かめる（型が `str` に変わったら落ちる）。
  - `constant` の欄は、送る値が表から引き直した値であること（応答の値に目印を入れても出ず、表の値が出ること）を確かめる。
  - 一覧の規則の欄は、一覧を型（`Literal`、`Enum`）かコードの定数から自動で作り、手で書いた一覧と食い違えば落ちる。
  - 型の注釈が `str`（か `str` を含む）で、分類表で P なのに出どころの種類を持たない欄があれば、テストが落ちる。`event_type_exception` を `event_type` 以外の欄に付けても落ちる。
- **P の文字列の欄に、一覧に無い目印を入れ、送信用の構造に出ないことを確かめる**（`event_type` は除く。13.16 の U1）。対象は、2.1.1 の一覧の規則の欄と、`link` の本文（定型の文に一致しない本文）、`change` の本文（件名の値に定型の文と目印を混ぜたもの。目印も件名の値も出ず、読めた列挙の値だけが出ること）、診断の引数（4 つの型に一致しない値）。
- `event_type` に任意の長い文字列を入れると、そのまま送られること（13.16 の U1 の決定のとおり）。
- I の欄の原文が、送信用の構造の JSON に現れないこと（トークンだけが現れること）を確かめる。広げた材料のデータストア名、センサー名、NTP サーバー名、ライセンスの名前、NFS のサーバーと輸出のパス、デバイス ID、パスの名前を含める。
- 同じホスト名が、ログの項目、写しのログ、種類がホストの対象の名前、診断の接続先で、同じトークンになること（2.6）。
- 共通の対象の鍵の通知の写しで、`entity_name` と `context_key` が出ず、`scope_kind` とトークン、台数が出ること。
- 名前を変えた vCenter の写しの古い名前が、トークンに置き換わること（2.6）。
- 組み込みの値の一覧が出どころと一致すること（`log_kind` の一覧と `PRESETS` の値、ログの重大度と `LEVEL` の語）。
- `tests/test_storage_nfs_not_exported.py`（1.8）に、本書のモジュールを載せる。PR ごとに次のとおり。
  - PR B: 材料の分類（`services/llm/incident_llm_material.py`）は `services.llm` の下に置くので、`GUARDED` に入る。応答の型だけを import し、`group_relations` には届かない（1.8）。分類表に `device_datastores` の欄の名前を書くため、`DEVICE_DATASTORES_ALLOWED` に理由（Issue #555 の生成でだけ匿名化して渡す。2026-12-10 の利用者の決定）を添えて足す。データストアの名前が送信用の構造に原文で出ないことを、このファイルか材料のテストで確かめる。型の説明（`api/schemas/incident_timeline_view.py:320-325`）と `group_relations.py:282` の「LLM には渡さない」を「Issue #555 の生成でだけ匿名化して渡す。通知・調査資料の出力・チャット・ダイジェストには渡さない」に直す。
  - PR D1: タイムラインを組み立てて送るモジュール（`services/incident_llm_preview.py`）は `GUARDED` のパッケージの外なので、`GUARDED` に足す。`build_incident_timeline_view` を呼ぶため `group_relations` に届く。`VETTED_READERS` の `group_relations` の入口に、理由を添えて足す。
  - PR D2: 生成のモジュール（`services/incident_llm_generate.py`）を `GUARDED` に足す。タイムラインを組み立て直さず、広げた材料も読まないので、`VETTED_READERS` には足さない。`group_relations` にも `READERS` にも届かないことを、このテストで固定する（4.0 の設計の確かめ）。
  - PR B2: 広げた材料を読むモジュール（新規 `services/incident_llm_inventory.py`）は、`READERS` の `services.entity_state_views` を読む。テストの仕組みを、`VETTED_READERS` に `READERS` のモジュールも載せられるように直し、`services.entity_state_views` の入口に `services.incident_llm_inventory` と `services.incident_llm_preview` だけを、理由を添えて足す。名前の照合（`ALLOWED`）にも、この 2 つと分類のモジュール（キーの名前を書くため）を足す。`services.chat`、`services.digest`、`services.llm` の既存のモジュール、通知、調査資料の出力から届かないことは変えない。テストの冒頭の説明（1〜19 行）を、「Issue #555 の生成の入口だけが、匿名化して渡すために読む」に直す。`api/schemas/inventory.py:405` の説明も同じく直す。
  - PR B3: 同じ仕組みで、`storage.nfs`・`storage.path`・`storage.lun` と、`services.storage_mapping`（`lookup_storage_device`）を入口に足す。storage-paths の計画書の 860 行目が求めていたテスト（接続先が渡らないこと）は、「接続先が原文で渡らず、トークンだけが渡ること」に変える。`services/storage_mapping.py:7`、`:615`、`:812` の説明を直す。
  - PR B4: `services.inventory_impact`（関係の表）と `services.top_vms` を入口に足す。LUN のグループは `services.storage_mapping` の `add_impact_luns` で足す（3.4。到達は PR B3 で足した入口で許す）。`test_impact_luns_are_added_only_by_route` は変えずに通り、名前と注記、`services/storage_mapping.py:812-813` と `api/routes/inventory.py:113-114` の説明を直す。
  - どの PR でも、足した後にこのテストが通ること。

### 9.2 既存のチャットの結果が変わらないこと

- `tests/services/llm/test_llm_anonymization.py`（22 件）と `tests/test_chat_preview_api.py` に加えて、固定の入力のゴールデンを作る。入力は、ホスト名、FQDN、IPv4、moid、vCenter 名、タイムラインのメトリクスの表題を含める。
- 変更の前に、既存のチャットの出力を記録する（PR B の最初のコミット）。PR B 以降も、同じ出力になることを確かめる。
- 許可リストの関数は、チャットの関数（`anonymize_chat_for_llm`、`_COLLECT_KEYS`）に手を入れない。
- チャットとダイジェストの送る内容に、広げた材料とデータストア名が入らないことは、1.8 のテストで固定したまま（2.7）。

### 9.3 生成の検証

- 根拠の検証の 4 つの経路（存在しない ID、空の `refs`、JSON の誤り、全文を捨てた場合）。
- 文の上限（戻した後の文で 300 字で切れて `truncated` が付くこと、12 文で止まること）。
- `__LM_` が残った文が捨てられること。
- 保存される本文に `__LM_` が含まれないこと。
- 対応表が、生成の関数の戻り値と、生成した文の表（5.1）に含まれないこと。
- トレースの metadata に、インシデントの ID と名前が入らないこと（8.4）。

### 9.4 プレビューの一時保存、トランザクションとロック

- プレビューの後に、期間の中の時刻を持つイベントを足しても（取り込みの遅れを模す）、生成で送る構造がプレビューの `payload` と同じであること。送った構造のハッシュが、プレビューの `input_sha256` と一致すること。
- 生成のときに、タイムラインの組み立て（`build_incident_timeline_view`）と広げた材料の関数を呼ばないこと。
- 一時保存の消費: 同じ `preview_id` で 2 回生成すると、2 回目は 409（`preview_expired`）になり、LLM は 1 回しか呼ばれないこと。並行に 2 つ送っても同じであること。
- 期限切れ、ほかの利用者の `preview_id`、ほかのインシデントの `preview_id`、ハッシュの不一致は、どれも 409 になり、LLM を呼ばないこと。
- 件数の上限に達しているとき、409 になり、一時保存が消費されずに残ること。
- LLM の呼び出しや検証が失敗した後、同じ `preview_id` は使えないこと。
- 同じ利用者・同じインシデントでプレビューを 2 回すると、一時保存の行が 1 つだけ残り、`preview_id` が新しいものになること。古い `preview_id` での生成は 409 になり、LLM を呼ばないこと。インシデントを削除すると、一時保存の行も消えること。
- 同じ利用者・同じインシデントのプレビューを並行に 2 つ送っても、一時保存の行が 1 つだけ残ること（SQLite と PostgreSQL の両方。PostgreSQL では、2 つのセッションを開き、先のセッションの upsert が終わってから後のセッションの upsert を始める。後の文は一意の索引で先のセッションの確定を待つので、待っている間に先のセッションをコミットし、そのあと後のセッションの完了とコミットを待つ）。残った行の `preview_id` は、どちらかの応答の値と一致し、もう一方の値での生成は 409 になること。
- 違う利用者、または違うインシデントのプレビューは、互いに置き換えないこと。
- 期限切れの行の削除（5.1.1）:
  - `purge_llm_previews` のジョブが、期限切れの行を消し、期限内の行を残すこと。
  - `setup_scheduler` が、このジョブを 60 秒の間隔で、`purge_retention` とは別に登録すること。
  - スケジューラを動かさない状態（`scheduler_enabled` が偽）で、ほかの利用者の期限切れの行が、プレビューの作成で消えること。生成でも、成功と 409（`preview_expired`、件数の上限）のどれでも消えること（削除を先にコミットしているため）。
  - 上のどれかの後に、期限切れの行（`reverse_map` の原文を含む）が表に残っていないこと（ファイルの空き領域とバックアップは対象外。5.1.1）。
  - 要求のたびの削除が失敗しても、プレビューと生成の要求は落ちないこと（PR D1・D2）。
- 一時保存の書き込み（upsert）と消費が失敗したときの記録: SQLAlchemy のエラーの文には、パラメータとして対応表の原文が出る。ログに出す前に `exc.hide_parameters = True` にする（前例 `db/secret_storage_migration.py`）。原文がログに出ないことをテストで確かめる（PR D1・D2）。
- 生成した文の保存（`save_llm_text`）が失敗したときも当てる（PR C2）: 送る値に本文・根拠・`input_sha256`・生成した人の名前が入る。`hide_parameters` だけでは足りない。PostgreSQL（asyncpg）は検査制約・NOT NULL の違反の文に `DETAIL: Failing row contains (...)` で行の値を入れ、SQLAlchemy の asyncpg の方言はその文を自分の例外の文に写して、元の例外を `__cause__` に残すため（手元の `.venv` の asyncpg と SQLAlchemy のソースで確かめた）。そこで `db/redacted_errors.py` の `without_values` で包み、同じ種類の例外を、元の DB の例外の型の名前と制約の名前だけの文で作り直して、`except` の外で送出する（連鎖を切る）。例外の `str`・`repr` と連鎖した例外（`__cause__`・`__context__`）に値が出ないことを、SQLite の実際の違反と、PostgreSQL の形を模した例外の 2 つで確かめる（`test_save_failure_message_hides_body_evidence_and_fingerprint`、`test_save_failure_hides_the_failing_row_postgres_puts_in_detail`）。PR D1・D2 の一時保存の upsert と消費も、この関数で包む（上の行の `hide_parameters` だけでは、対応表の原文が `DETAIL` に出る）。削除・一覧・1 件の取得の文が DB に渡す値は id と時刻だけで、本文・根拠は渡さない。
- DEBUG のログ（PR D1。2026-12-11）: `LOG_LEVEL=DEBUG` では、DB のドライバのロガーが実行した SQL をパラメータごと記録し、一時保存の対応表の原文や生成した文の本文がログに出る（SQLite の `aiosqlite` で確かめた）。アプリとコレクタのワーカーのログの構成（`logging_config.py` の `DB_DRIVER_LOGGERS`）で、`aiosqlite`・`asyncpg` を INFO、`sqlalchemy.engine` を WARNING に固定し、`LOG_LEVEL` にかかわらず SQL とパラメータを出さない。INFO と DEBUG の両方で、プレビューの要求のログに目印が出ないことをテストで確かめる（`tests/test_incident_llm_preview_canaries.py`）。
- LLM の呼び出しの間、データベースの書き込みを止めないこと。呼び出しの間に別の書き込み（インシデントの編集）を走らせ、成功することを確かめる。
- LLM の呼び出しの間、認証の依存関係のセッションを含め、トランザクションの途中の接続を持たないこと（PostgreSQL で、呼び出しの間に `pg_stat_activity` に `idle in transaction` の接続が無いことを確かめる）。
- 呼び出しの間にインシデントを削除すると、404 を返し、何も保存されないこと（SQLite と PostgreSQL の両方）。
- 生成は `updated_at` と `revision` を変えないこと。

### 9.4.1 期間、vCenter、対象の範囲、広げた材料

- 期間が 90 日を超えるインシデントで、プレビューが終わりから 90 日に切り、そのことと切る前の期間を応答に含めること。
- `target_scope` が `all` のとき、2 つの vCenter にまたがる写しで、vCenter ごとに組み立て、区画が分かれること。4 つ以上なら、写しの多い 3 つを選び、残りを応答に含めること。
- `target_scope` が `linked` のとき、写しの対象ごとに `entity_moid` を指定して組み立てること。対象が 6 つ以上なら写しの多い 5 つを選び、残りを応答に含めること。moid の無い写しとログの写しの数を応答に含めること。対象の組が無ければ 409 になること。
- ある vCenter（または対象）の組み立てが 422 になったとき、その区画だけ省かれ、応答に省いたことが入り、ほかの区画と写しで材料ができること。503 はプレビュー全体が 503 になること。
- `target_scope` を省くと `all` になること。`linked` のプレビューで作った一時保存から生成した行の `target_scope` が `linked` であること。
- イベントの行が保持期間を過ぎた期間で、写しと保存した結果だけで作ることを応答に含めること。
- 紐付けたスナップショットの結果のうち、新しい 3 件の `highlights` だけが材料に入ること。`detected_pattern_rows` が None の古い結果で、`detected_patterns` が単独の検知の行として入ること。読めない結果が省かれ、数が応答に入ること。
- `items[]` の 20 件が 3.3 の順で選ばれ、`first_signal` が必ず入ること。
- 広げた材料（PR B2〜B4）: 解決したインシデントでは、3.4 の「時点」の表の「今の値」の欄だけが入らず、期間の中の変化と `at` の時点の値（影響範囲の `groups` と `luns`、照会の `datastores` と `vms`）が入ること。件数の上限（3.4）で切れること。記録が無効な環境では区画が省かれ、応答に入ること。トークン数の上限を超えたとき、広げた材料から先に切られること。
- 対象の状態（PR B2）: 期間の中に変化の無い `host.hardware_status` の `red` の要素が、今の値に入ること。今の値の 30 件が 3.4 の順で埋まり、`green` の要素が送られず件数だけが付くこと。`host.hardware_status` の値と変化が `{category, name, status}` の許可リストで読まれ、`name` がトークンになり、一覧に無い `status` と `category` が出ないこと。`truncated` が真の変化の行の値が送られないこと。
- 対象の moid の外に保存される情報（PR B2、B3）:
  - `element_bases` が、基と一致する要素と `#2` の付いた要素を返し、基で始まるだけの別の moid（`host-1` に対する `host-10`）と、`LIKE` の特殊文字（`%`、`_`）を含む基で余計な行を返さないこと。
  - ホストの対象で、`ServiceInstance` の下のライセンスの今の値と変化が、要素の基で対象の区画に入ること（`#2` の割り当てを含む）。ほかのホストの割り当ての変化を 200 件より多く入れても、対象の行が入ること。
  - クラスタの対象で、ライセンスの今の値と変化が区画に入ること。
  - データストアの対象で、`storage.nfs` の変化が区画に入ること。
  - 解決したインシデントで、ライセンスと NFS の接続先と vCenter の証明書の変化が入り、それらの今の値と vCenter の今の値が入らないこと。
  - vCenter の変化の行に、`vcenter.certificate` の変化と、`target` が `vcenter` のライセンスの変化と、`kind="summary"` のライセンスの行が入り、ホストとクラスタの割り当ての変化が入らないこと。`truncated` の行が数だけになること。
  - 変化の 30 件のうち、外の変化が 5 件を超えないこと。外の変化が少ないとき、余りが対象の moid の変化に回ること。
- ストレージ（PR B3）: マウントの変化の値の `access_mode`・`mount_failed_reason` と、LUN の変化の値の `policy` に一覧に無い目印を入れ、出ないこと（今の値と同じ検査が履歴にも当たること）。`storage.nfs` の `type`・`security_type` に一覧に無い目印を入れ、出ないこと。
- 影響範囲（PR B4）: 材料に LUN のグループが入ること（`add_impact_luns` を呼ぶこと）。データストアが起点のとき、`datastore_lun` の変化の `other.name` が出ず、デバイス ID とホストの moid がトークンで出ること。件数の上限が LUN を足した後に当たること。

### 9.5 権限と設定

- viewer が生成とプレビューを呼ぶと 403、一覧は読めること。
- 機能が偽のとき、プレビューと生成が 404、`GET /config` の `available` が偽、画面に生成の操作が出ないこと。保存済みの行があれば、インシデントの詳細とチャットのタブに一覧が出ること（7.2）。
- LLM が未設定のとき、プレビューと生成が 503 になること。
- 匿名化が偽のとき、プレビューと生成が 409 になること。
- 削除は admin だけで、operator は 403 になること。削除が監査に記録されること。

### 9.5.1 経過への写し（5.5）

- `llm_text_id` を添えた経過の追加が `kind="llm"` で保存されること。添えなければ `note` であること。
- ほかのインシデントの `llm_text_id`、存在しない `llm_text_id` は 404 になること。
- `MAX_NOTES` が `note` と `llm` を合わせて数えること。
- 調査資料の出力で、`llm` の行が「LLM の文（写し）」と出て、概要でメモと写しが分けて数えられること。
- 生成した文を削除しても、写した経過の行が残ること。

### 9.6 画面

- 生成は `apiPost`、プレビューは `apiQuery` で呼ぶこと。
- 送信中の二重送信が止まること。
- 画面の時間切れが、`GET /config` の `incident_llm_summary_timeout_seconds` に 60 秒を足した値であること。
- 対象の範囲の既定が「絞らない」であること。切り替えるとプレビューを作り直し、古いプレビューで生成できないこと。
- プレビューで、期間を 90 日で切ったこと、選ばなかった vCenter と対象、省いた区画、写しだけで作ることが表示されること（3.2）。イベントの種別をそのまま送ることの注記が出ること（4.1 の 8）。
- 送る内容と、元の名前との対応表が分けて表示され、対応表が送信の要求に含まれないこと（13.12）。
- 見積もりのトークン数が表示され、金額が表示されないこと（13.10）。
- 生成が `preview_expired` の 409 になったとき、プレビューを捨て、やり直しの案内を出すこと。件数の上限の 409 では、古い文の削除を案内すること。
- 通信が切れたとき、同じ画面から再送させないこと。一覧を読み直す案内が出ること。
- 応答が Markdown のリンクや HTML を含んでも、そのまま描画されないこと。
- `GET /config` のキーが無いとき、操作が出ないこと。
- 「写す」は入力欄に入るだけで、保存の API を呼ばないこと。経過へ写した文を保存すると、要求に `llm_text_id` が入ること。経過の一覧で `llm` の行に「LLM の文（写し）」が出ること。4,000 字を超えると保存の操作が止まること。

### 9.7 PostgreSQL

- 新しい表、外部キーの連鎖の削除、ロック、`ON CONFLICT` のテストは、PostgreSQL でも流す。CI で流れることを確かめる（`docs/development/backend-internals.md:108`）。

## 10. PR の分け方

1 つの PR は、コードとテストで 1,000 行ほどまでにする。行数は文書を除いた目安で、コードを書く前の見積もりである（確かめられない）。

まず今の材料の元（タイムラインの応答と写し、保存した結果）だけで B〜F を通し、既定を有効にする。広げた材料（13.16 の U2）は、その後の B2〜B4 で足す。広げた材料は対象ごとに読む関数と許可リストが独立していて、後から足しても B〜F の設計（一時保存、生成、画面）を変えないため。

| PR | 内容 | 主に触るファイル | マイグレーション | 目安の行数 | 主なテスト |
|---|---|---|---|---|---|
| B | 許可リストの材料（2.2、2.3 の表を定数で持つ）、I の区分の追加、組み込みの値の一覧（2.1.1）、`link`・`change` の本文の読み取り、共通の対象の鍵の読み取り、ホスト名の区分のそろえ、vCenter の古い名前、既存のチャットのゴールデン、データストア名の型の説明 | 新規 `services/llm/incident_llm_material.py`（材料の分類と分類表）、新規 `services/llm/incident_llm_values.py`（組み込みの値の一覧）、`api/schemas/incident_timeline_view.py`（説明）、`services/event_patterns/group_relations.py`（説明）、`tests/services/llm/test_incident_llm_material.py`、`tests/services/llm/test_chat_anonymization_golden.py`、`tests/test_storage_nfs_not_exported.py`（9.1） | なし | 750〜900 | 9.1、9.2 |
| C1 | 2 つの表（5.1、5.1.1）とマイグレーション、モデル、期限切れの一時保存の削除（60 秒ごとのジョブ、要求のたびの削除の関数）、連鎖の削除 | `db/models.py`、新規 `alembic/versions/<rev>_add_incident_llm_texts.py`、新規 `services/incident_llm_previews.py`、`jobs/scheduler.py`、テスト（`tests/test_incident_llm_previews_purge.py`、ジョブの登録は既存の `tests/test_scheduler_*.py` にならう、マイグレーションと連鎖の削除） | **あり**（2 つの表。親は着手のときの先頭。5.4） | 450〜600 | 9.4 の期限切れの物理的な削除、連鎖の削除、PostgreSQL |
| C2 | 保存の関数・一覧・1 件・削除の API、権限、上限、チャットのタブ用のまたぐ一覧（ページ送り）、削除の監査（公開の保存の POST は D2。5.2 の注記） | 新規 `api/routes/incident_llm_texts.py`、新規 `api/schemas/incident_llm_texts.py`、新規 `services/incident_llm_texts.py`、新規 `services/page_cursor.py`（カーソルを移した）、`services/entity_state_views.py`、`main.py`（ルーターの登録）、テスト（`tests/test_incident_llm_texts_api.py`、`tests/test_route_policy.py`、`tests/test_storage_nfs_not_exported.py`） | なし | 550〜700 | 9.5 の権限と削除、一覧のページ送り、PostgreSQL |
| D1 | プレビュー: 期間・vCenter・対象の規則（3.2。`target_scope`、422 の区画の省略）、材料の組み立て（3.3。スナップショットの結果と古い結果の扱い、`items[]` の選び方）、トークン化、見積もり、一時保存の upsert、設定 `incident_llm_summary_enabled`（既定は偽）、`GET /config` の 3 つのキー | `settings.py`、`api/routes/config.py`、`api/schemas/config.py`、`api/routes/incident_llm_texts.py`、新規 `services/incident_llm_preview.py`、`services/llm/incident_llm_material.py`、`tests/test_storage_nfs_not_exported.py`（9.1）、テスト | なし | 850〜1,000 | 9.4 の一時保存と並行の upsert、9.4.1、9.5 の設定。upsert の失敗のログに対応表の原文が出ないこと（`exc.hide_parameters = True`。9.4）。削除の関数の時刻の比べ方を PostgreSQL でも流すこと（CI の PostgreSQL のジョブに載るテスト） |
| D2 | 生成（公開の `POST /incidents/{id}/llm-texts`。保存は C2 の `save_llm_text`。`tests/test_storage_nfs_not_exported.py` の `LLM_TEXT_ENTRIES` に生成のモジュールを足す）: 期限切れの削除の先のコミット、上限の確認と一時保存の消費、LLM の呼び出し（トランザクションの外）、検証、逆変換、保存、モック、監査、`RunKind`、トレースの metadata、copilot_cli の整形 | `api/routes/incident_llm_texts.py`、新規 `services/incident_llm_generate.py`、新規 `services/llm/incident_llm_prompt.py`、`services/llm/llm_tracing.py`、`mocks/mock_llm.py`、`tests/test_storage_nfs_not_exported.py`（9.1）、テスト | なし | 750〜900 | 9.3、9.4 の消費・トランザクション・ロック、8 章の失敗 |
| E1 | 画面（タイムライン）: インシデントの選択、対象の範囲の切り替え、プレビュー（送る内容・対応表・トークン数・省いた区画・種別の注記。プレビューの部品の汎用化） | `frontend/src/panels/timeline/TimelinePanel.tsx`、新規 `frontend/src/panels/timeline/TimelineLlmSummary.tsx`、新規 `frontend/src/panels/timeline/LlmPreview.tsx`、`frontend/src/panels/chat/ChatPromptPreviewModal.tsx`（汎用化）、新規 `frontend/src/api/incidentLlmTexts.ts` とスキーマ、`frontend/src/hooks/useAppConfig.ts`、テスト | なし | 550〜700 | 9.6 のプレビューの項目 |
| E2 | 画面（タイムライン）: 生成、二重送信の防止、応答が不確かなときの扱い（`frontend.md:183-192`）、409 の案内、結果と根拠のリンク | `frontend/src/panels/timeline/TimelineLlmSummary.tsx`、新規 `frontend/src/panels/timeline/LlmResult.tsx`、`frontend/src/api/incidentLlmTexts.ts`、テスト | なし | 550〜700 | 9.6 の生成の項目 |
| G | 画面（チャットのタブ）: 保存した文の一覧（`useListLoad` と `ListState`）。機能の有効に関係なく、保存済みの行があれば出す | `frontend/src/panels/chat/ChatPanel.tsx`、新規 `frontend/src/panels/chat/SavedLlmTexts.tsx`、テスト | なし | 350〜450 | 一覧の読み込み、機能が無効・LLM 未設定のときも一覧が出ること |
| F | 画面（インシデント）: 保存した文の表示と削除、要約欄と経過への写す操作（4,000 字の扱い）、経過の `kind="llm"`（5.5）、調査資料の出力の数え方、既定を真にする、利用者ガイド、変更履歴 | `frontend/src/panels/incidents/IncidentDetails.tsx`、`frontend/src/api/incidents.ts`、`frontend/src/api/schemas/incidents.ts`、`api/routes/incidents.py`、`api/schemas/incidents.py`、`services/incident_export.py`（名前の表と概要の数え方）、`settings.py`（既定）、`docs/userguide/incidents.md`・`timeline.md`・`chat.md`、`frontend/src/help/tabHelpContent.ts`、`CHANGELOG.md`、テスト | なし（`kind` に検査制約が無い。5.4） | 700〜850 | 9.5.1、9.6 の写す、既定の切り替え |
| B2 | 広げた材料: 対象の状態（今の値と変化）、センサー、時刻と NTP、証明書とライセンスの期限（2.4.1、3.4）。漏れ止めのテストの仕組みの直し。読み方と欄の分類は着手のときの main で読み直して確定する（下の注記） | 新規 `services/incident_llm_inventory.py`、`services/llm/incident_llm_material.py`（キーごとの許可リスト）、`services/incident_llm_preview.py`、`api/schemas/inventory.py`（説明）、`tests/test_storage_nfs_not_exported.py`（9.1）、`docs/userguide/incidents.md`、`CHANGELOG.md`、テスト | なし | 800〜950 | 9.1 の広げた材料、9.4.1 の広げた材料 |
| B3 | 広げた材料: ストレージ（マウント、LUN とパス、NFS の接続先、デバイスの照会）（2.4.2、3.4）。読み方と欄の分類は着手のときの main で読み直して確定する（下の注記） | `services/incident_llm_inventory.py`、`services/llm/incident_llm_material.py`、`services/storage_mapping.py`（説明）、`tests/test_storage_nfs_not_exported.py`、`docs/userguide/incidents.md`、`CHANGELOG.md`、テスト | なし | 700〜850 | 9.1（NFS の接続先、パスの名前、データストア名が原文で出ないこと） |
| B4 | 広げた材料: 影響範囲と原因 VM（2.4.3、3.4）。読み方と欄の分類は着手のときの main で読み直して確定する（下の注記） | `services/incident_llm_inventory.py`、`services/llm/incident_llm_material.py`、`tests/test_storage_nfs_not_exported.py`、`docs/userguide/incidents.md`、`CHANGELOG.md`、テスト | なし | 500〜650 | 9.1、9.4.1 |

- 順序は B → C1 → C2 → D1 → D2 → E1 → E2 → G → F → B2 → B3 → B4。
- F は、着手のときに F1（サーバー）・F2（画面）・F3（既定を有効にする、文書）に分けた。上の表の F の行の内容を、この順に入れる。分け方は進捗の表に書く。
- PR B2・B3・B4: 広げた材料の読み方と欄の分類（2.4・3.4）は、各 PR の着手のときに、その時点の main のコードで読み直して確定する。本書の 2.4・3.4 は着手の時点の出発点である。読み直しで変えた点は、その PR の説明と本書の改訂に書く。B〜F（今の材料）の設計はこの注記の対象外とする。
- G を F より前に入れる。F で既定を有効にした時点で、チャットのタブからの参照が使えるようにするため。
- 改訂 5 の D は、13.8 の切り替えとスナップショットの結果を足すと 1,000 行を超える見込みのため、D1（プレビュー）と D2（生成）に分けた。D1 だけでは生成できないが、プレビューの API は既定が偽の設定の下で単独で動き、テストが通る。
- C は、表 2 つとマイグレーション、API 5 本、またぐ一覧のページ送り、60 秒ごとのジョブ、監査、PostgreSQL のテストを含むため、C1（表とジョブ）と C2（API）に分けた。E は、プレビューの部品の汎用化と、応答が不確かなときの扱いを含むため、E1（プレビュー）と E2（生成と結果）に分けた。
- D1 は目安の上限が 1,000 行に近い。着手の前に見積もり直し、超えそうなら、スナップショットの結果の扱いを D2 の前の小さな PR に分ける。
- 各 PR は単独でマージでき、テストが通る状態にする。
- PR D2 までは、機能は画面に出ない（API のみ、既定は偽）。
- 行数が目安を大きく超えそうなら、その PR の着手の前に分け方を報告する。

## 11. 範囲外

- LLM がデータベースを検索する機能（Issue #557 と Issue #579 の「登録しなかったもの」）。
- 原因の自動の推定の断定。生成した文は、順位と根拠を示すだけ。
- 警報の手掛かりを材料に入れること（3.2）。
- イベントの引数と `fault_type` を材料に入れること（2.4.4）。
- チャットとダイジェストに、広げた材料やデータストア名を渡すこと（2.7。13.16 の U2 は Issue #555 の生成についてだけ）。
- 画像の匿名化（チャットと同じく対象外）。
- 報告書の書き出し（Markdown 以外の形式）。
- 生成の回数の上限、費用の上限を課金として管理する仕組み。
- プロバイダの規約と保存期間の確認（14 章）。

## 12. 設計の要約

- 保存する文は、匿名化を戻した後の文を保存する。対応表は生成した文の表に保存しない。対応表を DB に置くのは、プレビューの一時保存（5.1.1）の間だけ。有効期限は 15 分で、消費すると消える。使われなかった行も、専用のジョブと要求のたびの削除で、期限からおおむね 1 分で行を消す。限界: アプリが止まっている間は消えない。消した原文は SQLite のファイルの空き領域と移行の前のバックアップに残りうる（PostgreSQL では VACUUM まで）。同じ原文はほかの表にもともと平文で入っているため、`secure_delete` は入れない（5.1.1）。
- 送る欄は、許可リストで決める（2 章）。値の全体が名前か ID の欄は置き換えて送り、自由記述は送らない。外から任意の文字列が入る欄は、組み込みの一覧に有る値だけを送る。イベントの種別だけは、利用者の決定でそのまま送る。JSON 全体には匿名化をかけない。
- 材料の元は、タイムラインの応答と写し（B〜F）から、対象の状態・ストレージ・影響範囲・原因 VM（B2〜B4）へ広げる。読むのは対象の組（最大 5）について、件数の上限つきで読む。チャットとダイジェストには渡さない。
- 対象を絞るかは、送る前に利用者が選ぶ。既定は絞らない（3.2）。
- プレビューで組んだ送信用の構造を一時保存し、生成ではそれをそのまま送る（4.0）。材料は組み直さない。
- LLM の呼び出しは、短いセッションでの一時保存の消費と、書き込みの短いセッションの間で行う。認証の依存関係のセッションも先に確定させ、トランザクションとロックを持たない（4.2）。
- 生成は `updated_at` と `revision` を変えない（4.2）。
- 経過へ写した行は `kind="llm"` で保存し、サーバーが印を付ける（5.5）。

## 13. 利用者の決定

13.1〜13.13 は、2026-12-08 に利用者がすべて決めた（PR #597 で記録）。改訂 6 で、決定を本文に反映した。2026-12-10 に、レビューで挙がった 2 点を利用者が決めた（13.16）。下の表の「本文」の列が反映した先である。採らなかった選択肢は、短くまとめた。

### 13.14 決まったこと（2026-12-08、利用者の決定。決定済み）

| 項目 | 決定 | 本文 |
|---|---|---|
| 13.1 保持期間 | a。インシデントの保持期間に合わせ、インシデントの削除で一緒に消す | 5.1（`ON DELETE CASCADE`）、7.4 |
| 13.2 見られるロール | a。viewer 以上（生成と写す操作は operator 以上） | 5.2、7.2 |
| 13.3 見せ方 | インシデントの詳細（正本）と、チャットのタブの「保存した要約」の区画の両方 | 5.2、7.2、10 章の G と F |
| 13.4 例外 | a。例外は設けない | 2.1 |
| 13.5 イベントの本文 | a。本文は送らない。手掛かりの本文（`detail`）も送らない | 2.1（区分 B が無い）、2.2、2.3。ログの本文も同じ扱いにした |
| 13.6 件名と要約 | 送らない。報告書の下書きと要約の下書きは範囲に残し、構造の欄（期間、種別と件数、手掛かり）から作る。自由記述は利用者が後で補う | 2.2、6.1 |
| 13.7 紐付かない生成 | a。作らない | 3.1 |
| 13.8 期間と対象の絞り方 | 対象を絞るかどうかを、送信の前に利用者が選べるようにする（a と b を切り替える）。既定は「絞らない」（a）。切り替えたらプレビューを作り直す。期間が 90 日を超えたら終わりから 90 日に切り、vCenter は 3 台まで（写しの多い順）とし、どちらもプレビューに出す | 3.2、4.1、5.1、9.4.1、9.6 |
| 13.9 上限 | 材料はイベント 50 件・通知 20 件・手掛かりは種類ごとに 20 件、保存は 1 インシデント 200 件、応答は文ごと 300 字・全体 12 文 | 3.3、5.2、6.1 |
| 13.10 費用の目安 | 見積もりのトークン数だけを出す。金額と料金の表は出さない | 4.1、7.2、8.3 |
| 13.11 写す操作の対象 | b。要約欄に加えて、経過（メモ）にも写せる。経過に写した行が LLM の生成に由来すると分かる印の付け方は、改訂で決める | 5.2、5.5（改訂 6 で `kind="llm"` に決めた）、6.3 |
| 13.12 プレビューの対応表 | b。匿名化後の構造に加えて、トークンと元の名前の対応表を画面にだけ出す | 4.1、7.2、9.6 |
| 13.13 個別の削除 | b。admin だけが 1 件ずつ削除でき、監査に記録する。行ごと消す | 5.2、8.4、9.5 |

### 13.15 採らなかった選択肢（要約）

- 13.1: 生成した文だけ別の保持期間を持つ。
- 13.2: operator 以上に限る。
- 13.3: インシデントの詳細だけに出す、またはチャットのタブだけに出す。
- 13.4: 利用者が欄ごとに選んで、匿名化できない欄も送る。
- 13.5: 本文を送り、登録済みの名前だけを置換する。置換の辞書をインベントリ全体に広げる。
- 13.6: 2 種類の下書きを範囲から外す。件名と要約を送る。
- 13.7: 保存しない形の API を足す。
- 13.10: 料金の表を設定に書いて金額を出す。何も出さない。
- 13.11: 要約欄だけに写す。
- 13.12: 匿名化後の構造だけを出す。
- 13.13: 個別の削除を作らない。参考: 経過の削除は行を残して本文を空にする（1.4）。生成した文は行ごと消す。

### 13.16 決まったこと（2026-12-10、利用者の決定。決定済み）

| 項目 | 決定 | 本文 |
|---|---|---|
| U1 イベントの種別（`event_type`） | 形を見ずに、すべてそのまま送る（選択肢は「形が合うものだけ送る」「送らない」「すべて送る」）。プレビューと利用者ガイドに、種別はそのまま送ること、プラグインや他社の製品が入れた文字列も含むことを書く | 2.1、2.2、2.3、4.1 の 8、6.1、7.4、9.1 |
| U2 他の計画書で「LLM に渡さない」とした情報 | Issue #555 の生成に限り、匿名化して送る。対象は、ストレージのマウント・LUN・パス・NFS（storage-paths）、対象の状態（センサー・NTP・証明書とライセンスなど。entity-state）、検知のまとまりのデータストア名（detection-grouping）。材料の元を広げても渡す。値の全体が名前か ID のものは I、ライセンスのキーは送らない、自由記述と置換できない文は N。チャットとダイジェストには渡さない | 2.4、2.5、2.7、3.4、9.1、10 章の B2〜B4。他の計画書に注記を足した（15 章） |

- U1 の例外（2026-12-10、実装のレビューで決めた）: トークンと同じ形（`__LM_<区分>_<番号>__`）を含む値は、イベントの種別の欄でも送らない。LLM が本物のトークンと見分けられず、逆変換で別の値に戻るのを防ぐためで、U1 に対する唯一の例外とする。識別子の欄も、同じ形を含む原文はトークンにせず、送らず、対応表にも入れない。
- U3（経過のメモと診断の出力）: Issue #555 の 2 つ目のコメントは、匿名化できれば渡す対象に挙げているが、自由記述と機器の出力で、登録した名前だけの置換では固有名が残るため、N のままにする（2.2。13.5 a と同じ理由づけ。依頼者の設計の判断）。

## 14. 確かめたこと、確かめられなかったこと

### 確かめたこと（main 5106c544 のコードを読んだ範囲）

- 匿名化の仕組み（`llm_anonymization.py` の 17〜23、40〜43、57〜79、112〜120、156〜165、181〜252、289〜333 行）。`token_for` が任意の区分を受けること。
- 送る材料の型（`api/schemas/incident_timeline_view.py` の 132〜599 行）と、`IncidentTimelineConfigDiff`（`api/schemas/inventory.py:160-176`）。改訂 5 の後に増えた欄（Issue #573 のまとまりと共通の対象の鍵、`entity_match`、`member_count`、構成変更の行の件数、警報の手掛かりの配下の欄）。全欄を `model_fields` と `__table__.columns` で列挙し、分類表と突き合わせた。
- 手掛かりの `title` と `detail` の出どころ（`services/incident_timeline_view.py`）:

  | 種類 | `title` | `detail` |
  |---|---|---|
  | イベント | 種別（`:1948`） | 本文（`:1993-2010`） |
  | 通知 | ルール名と状態（`alert_title`、`:480-489`、`:2190`） | 対象名か moid、障害パターンの題と説明、共通の対象の表記、イベント種別を組み合わせた文（`:2142-2185`） |
  | メトリクス | 指標の名前（組み込みに無いキーはキーそのもの）としきい値（`:515-517`、`:2481`） | ピーク、サンプル数、続きの注記（`:520-532`、`:2482`） |
  | ログ | ホスト名とログの種類（`:2605`） | ログの本文を切ったもの（`:2617-2640`） |

- `highlights.omitted_patterns` は、行数の上限で省いた組み込みの障害パターンの `pattern.id`（`services/event_patterns/query.py:105-123`）。組み込みの障害パターンの題と説明は、8 件すべて文字列の定数（`definitions.py:50-`）。
- 影響範囲、照会、原因 VM の応答の形（`api/schemas/inventory.py:22-157`）と、読む関数の引数（`services/inventory_impact.py:445`、`services/storage_mapping.py:598`、`services/top_vms.py:189`）。
- 状態、マウント、パス、期限の応答の形（`api/schemas/inventory.py:304-599`）と、読む関数の引数（`services/entity_state_views.py:307`、`:379`、`:786`、`:962`、`:1228`）。パスの名前を `vmhbaN:CN:TN:LN` の形だけ返すこと（`:970-974`）。
- 状態の値の形: `collectors/entity_state.py` の正規化の関数（`_normalize_vm`、`_normalize_host`、`_normalize_datastore`、`normalize_health_runtime`、`health_patch`、`normalize_ntp`、`measure_skew`、`normalize_certificate_info`、`normalize_license_assignments`、`VCenterRead` の証明書とライセンスの要約）を全部読み、キーごとの欄を 2.4.1 の表と突き合わせた。`host.hardware_status` は `{category, name, status}`（`:567-581`）、`host.sensors` は件数と真偽だけの要約（`:505-517`、`:588-595`）、`vcenter.certificate` は `{not_after, source}`（`:2047-2050`）。要約した値（`services/entity_state.py:109-123`）と、消えた要素をまとめた変化の行（`:433-443`）の形。NFS（`collectors/storage_mapping.py:116-129`）。ライセンスのキー、証明書の `subject` と `issuer` を保存しないこと。`get_entity_states` が `key` を省くと要素の無いキーだけを返すこと（`services/entity_state_views.py:122`、`:307-338`）。
- ストレージ・影響範囲・原因 VM の応答の型の全欄（`api/schemas/inventory.py` を `model_fields` で列挙）と、値の形（`mount_value`、`collectors/storage_paths.py:266-276`。`nfs_value` と `_summarize_nfs`、`services/storage_mapping.py:86-97`。`_states`、`services/entity_state_views.py:931-940`）。マウントの変化の値は保存した値の全体を返し、パスと LUN の変化の値は状態の項目だけに絞って返すこと（`:873-874`、`:1082-1083`）。
- 状態の保存先と読み方（改訂 6 の Codex の 4 回目の指摘で確かめた）: `get_entity_state_changes` は moid とキーで絞り、要素の引数を持たないこと（`services/entity_state_views.py:379-411`）。`key` を省くと `ENTITY_STATE_RULES` のキーだけを返し、`storage.nfs` を含まないこと（`:115`、`:408`）。ライセンスの割り当ては `ServiceInstance` の下に、割り当て先の entityId（vCenter の `instanceUuid`、ホストかクラスタの moid）を要素にして保存され、重なりに `#N` が付くこと（`collectors/entity_state.py:1800-1865`）。20 件を超える割り当ての消えが、要素の空の `summary` の行 1 件になること（`services/entity_state.py:139`、`:428-444`）。履歴を残さないキー（`:148`、`:154-159`、`:215-217`）。`storage.mount` がデータストア側を要素で引くこと（`services/entity_state_views.py:811`、`:820`）。`storage.nfs` が履歴を残すこと（`services/storage_mapping.py:99-105`）。ホストの詳細画面がライセンスを要素の完全一致で読むこと（`frontend/src/panels/entity/EntityStateSection.tsx:93`）。
- API のルートが結果に後から足す処理: 影響範囲のルートだけが `add_impact_luns` で LUN のグループと `datastore_lun` の変化を足すこと（`api/routes/inventory.py:102-118`、`services/storage_mapping.py:801-905`、`tests/test_inventory_api.py:1553`）。ほかのルートは引数の検査だけであること。
- プラグインの入力の型と上限（`packages/plugin-api/src/vcenter_event_assistant_plugin_api/__init__.py:100-159`、`limits.py:33-44`）、イベントの種別と重大度の取り方（`collectors/events.py:109-115`、`:141-143`）、ログの種類と重大度（`packages/remote-log-collector/src/vea_remote_log_collector/config.py:8-13`、`parser.py:7`、`:50-56`）。
- 共通の対象の鍵の通知の写しの `entity_name` の形（`services/alerting/alert_eval_event_pattern.py:188`、`alert_entity_resolution.py:321-328`、`services/incidents.py:399-401`）と、鍵を読む関数（`alert_eval_common.py:47`、`:79`）。
- インシデントの写しの型（`db/models.py:1160-1373`）、ログの写し（`services/incidents.py:344-363`）、通知の写し（`:366-403`）、書き込みのロック（`services/incidents.py:260-270`、`routes/incidents.py:124-142`）。
- 経過の種類と自動の記録（`api/schemas/incidents.py:16`、`services/incidents.py:109-113`、`:277-316`、`:501-522`、`routes/incidents.py:362-365`、`services/diagnostics/runs.py:409-429`）、経過の追加と削除（`routes/incidents.py:281-314`）、`kind` の列に検査制約が無いこと（`alembic/versions/c2d3e4f5a6b7_add_incident_records.py:47-59`）、本文と要約の上限（`api/schemas/incidents.py:28`、`:101-102`）、調査資料の出力の数え方（`services/incident_export.py:92`）。
- 診断の引数の型（`services/diagnostics/catalog.py:14-19`、`:70-76`）。
- 紐付けたスナップショットの `result_payload` がタイムラインの応答であること（`db/models.py:1175-1178`）。古い結果で `detected_pattern_rows` が None であること（`api/schemas/incident_timeline_view.py:454-461`）。自動のスナップショットの `operator_note` と `trigger_evidence` の中身（`services/incident_timeline_snapshot.py:85-106`）。
- 画面のアンカー（`TimelineItemList.tsx:41-43`、`:120`、`TimelinePanel.tsx:841-850`、`IncidentDetails.tsx:279`、`:296`、`:315`）。
- 監査とトレースの関数（`auth/audit.py:22`、`api/diagnostics_audit.py:10-19`、`services/llm/llm_tracing.py:39-60`）。
- 設定（`settings.py:11`、`:54-55`、`:119-128`、`:162-166`、`:261-266`、`:522-527`、`:883`、`:889-890`、`:913`）と、`GET /config`（`api/routes/config.py:25-39`）。
- 認証の依存関係のセッション（`api/auth_deps.py:57-64`、`:89-95`、`api/deps.py:20-37`）、`session_scope` と rollback（`db/session.py:130-150`）、SQLite のエンジンの設定（`db/session.py:29-37`）。
- タイムラインの要求の制約（`api/schemas/incident_timeline_view.py:31-46`、`:49-105`、`:522-536`）、ログの対象の絞り込み（`services/incident_timeline_view.py:2516-2531`）、組み立ての関数と集計の枠（`:859-920`）。
- 時間切れの解決（`services/llm/llm_profile.py:103-107`）。
- 定期のジョブの登録（`jobs/scheduler.py:108-112`、`:411-`、保持期間の削除は `:521-528`）と、`scheduler_enabled` が偽ならスケジューラを起動しないこと（`main.py:216-217`）。
- 漏れ止めのテストの仕組み（`tests/test_storage_nfs_not_exported.py` の 1〜117 行）と、「LLM に渡さない」と書いた説明の場所（1.8）。
- フロントの規則（`docs/development/frontend.md:172`、`:183-200`）と、チャットのタブの表示（`App.tsx:127`）、経過の種類の読み方（`frontend/src/api/schemas/incidents.ts:81`、`IncidentDetails.tsx:26`）。
- 既存の匿名化のテスト（`tests/services/llm/test_llm_anonymization.py`、22 件）と、チャットのプレビューのテスト（`tests/test_chat_preview_api.py`）が存在すること。マイグレーションの先頭が `a573a1b2c3d4` であること。
- 検証の 4 つの経路、ロックの形、生成の流れ、経過の印、広げた材料の読み方は、コードの形から導いた設計であり、実装はしていない。

### 確かめられなかったこと

- 手掛かりと写し、広げた材料の実際の値（モックのデータで組み立ての関数の出力を書き出して確かめる）。PR B と PR B2〜B4 の最初に行う。
- `entity_type` の組み込みの一覧（コレクタと組み立ての関数が書く値の全部）。PR B で書く箇所から作る。
- 広げた材料の列挙の欄（`datastore_type`、`inaccessible_reason`、マルチパスの `policy`、センサーの単位など）の値の一覧。PR B2〜B4 で作る。
- 構成変更の `old_value`、`new_value` の実際の値の例（`diffs` は送らないので、設計は値に依らない）。
- SQLite の既定のジャーナルモードで、開いたままの認証のセッションが書き込みを止めるかの実測（4.2 では、先に確定させるので影響しない設計にしている）。
- 構造化出力（JSON モードなど）を、`openai_compatible` の各つなぐ先と Gemini が使えるかどうか。
- copilot_cli のセッションが、ツールの許可をどう扱うか。
- `target_scope` が `linked` で、対象を 5 つ順に組み立てたときの所要時間と、広げた材料を読む所要時間（実データでの計測）。
- 対象の範囲ごと、広げた材料ごとの、見積もりのトークン数の実際の大きさ。
- PR ごとの行数（10 章の目安は見積もり）。
- リバースプロキシの時間切れの値。
- 第三者が投稿したイベントの `eventTypeId` に入りうる値（vSphere の仕様からの推測で、確かめていない）。
- 外部の LLM の規約（送った内容の保存、学習への利用）と、課金の仕組み。
- 画面の確認（ブラウザでの表示）は行っていない。

## 15. 決定と両立しない点

改訂 6 の初版では、Issue #555 の方針「匿名化の仕組みで対応できるものは渡す。対応できないものは渡さない。例外なし」と、他の計画書の決定が両立しない点を 4 つ挙げ、送らない側で暫定にしていた。2026-12-10 の利用者の決定（13.16 の U2）で、4 つとも解消した。他の計画書の該当の節に、次の注記を足した。

| 点 | 他の計画書の決定 | 注記を足した場所 |
|---|---|---|
| 1. 検知のまとまりのデータストア名 | Issue #573 の PR G の調整役の決定（データストア名は画面にだけ出し、LLM への入力に入れない） | [detection-grouping](2026-12-09-detection-grouping.md) の 6 章の PR G の項の決定 1 と、9 章の後続の項 |
| 2. ストレージのマウント、LUN、パス、NFS の接続先、照会の結果 | storage-paths の各 PR の項と N3（LLM に渡さない） | [storage-paths](2026-12-08-storage-paths.md) の PR C・D・E2a・E2b の項、8.3 の N3 の決定の表、9 章の LLM への受け渡しの項、NFS の接続先の扱いの項 |
| 3. 対象の状態、センサー、時刻と NTP、証明書とライセンス | entity-state の「状態の値は LLM に渡さない」「NTP サーバーの名前は LLM に渡さない」 | [entity-state](2026-12-08-entity-state.md) の NTP のサーバーの名前の扱いの項、状態の値の項、範囲外の項 |
| 4. 材料の元をタイムラインの応答と写しに限ること | （本書の読み方） | 「元を広げても渡す」と読み、3.4 と 10 章の B2〜B4 に書いた |

- 残る両立しない点は無い。他の計画書の決定のうち、チャットとダイジェストに渡さない部分（storage-paths の N3 の「LLM（チャット、ダイジェスト）には渡さない」など）は、そのまま両立する（2.7）。
- 他の計画書の注記は、決定の本文を書き換えず、決定の後ろに足した。
