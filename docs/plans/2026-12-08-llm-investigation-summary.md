# LLM による調査の要約と、確かめる順の提案

最終更新: 2026-12-10 改訂 6（計画のみ。コードは変更していない。13.14 の決定を本文に反映し、欄の分類表と行番号を、第 3〜5 波の後の main（5106c544）のコードで作り直した）

## 進捗

| PR | 内容 | 状態 |
|---|---|---|
| A | 本書 | マージ済み（PR #585、決定は PR #597） |
| B | 匿名化の拡張: 送る欄の許可リスト、欄の分類表、識別子の区分の追加、既存のチャットのゴールデン | 未着手 |
| C | 表とマイグレーション（生成した文と、プレビューの一時保存）、保存・一覧・削除の API、権限、上限、インシデントの削除との連動、期限切れの一時保存の削除、チャットのタブ用の一覧 API | 未着手 |
| D1 | プレビュー: 期間・vCenter・対象の規則（対象を絞るかの切り替え）、材料の組み立て、一時保存、トークン数の見積もり、設定と `/config`（既定は偽） | 未着手 |
| D2 | 生成: 一時保存の消費、LLM の呼び出し（トランザクションの外）、検証、モック、監査、実行の種類 | 未着手 |
| E | 画面（タイムライン）: インシデントの選択、対象を絞るかの切り替え、プレビュー（対応表とトークン数）、生成、結果と根拠のリンク | 未着手 |
| G | 画面（チャットのタブ）: 保存した文の一覧 | 未着手 |
| F | 画面（インシデント）: 保存した文の表示、要約欄と経過への写す操作（経過の印）、既定を有効にする、利用者ガイド、変更履歴 | 未着手 |

対象は Issue #555（UXP-04）。障害調査の UX 改善レポート（[report.md](../reports/ux-troubleshooting/report.md) の UXP-04）の提案を、実装の前に計画にする。追跡は Issue #558、関連は Issue #557（UXP-06）と Issue #579（機能追加の提案の追跡）。Issue #579 は「登録しなかったもの」で、機能追加で増える情報を Issue #555 と Issue #557 の材料にすると定めている（2.5）。

本書では、インシデントの写しと、タイムラインの手掛かりを合わせて **材料** と呼ぶ。LLM が書く 3 つの区画（期間内に起きたこと、疑う順と根拠、次に確かめること）を **生成した文** と呼ぶ。コードの場所は `src/vcenter_event_assistant/`（バックエンド）と `frontend/src/`（画面）から書く。行番号は、改訂 6 の時点の main（5106c544）のものである。

## Context

現在のタイムラインは、障害パターン、最初の兆候、構成変更、平常との差を自動で抽出し、「原因は判定していません」と示している。LLM を使うには、「この範囲をチャットで分析」でチャットへ移り、質問を入力する必要がある（レポートの UXP-04）。

インシデントの内容は、現在 LLM に一切渡していない（[利用者ガイド](../userguide/incidents.md) の 62 行目「チャットには渡りません」）。

Issue #555 の決定（コメント、2026-12-08）と、本書の 13 章の決定（2026-12-08、PR #597 で記録）は次のとおりである。本書はこれらを変えない。

- 使えるのは operator 以上。viewer には操作を出さない。
- 既定で有効にする。
- 送る内容は、送信の前にプレビューで確認できる。プレビューには、トークンと元の名前の対応表を画面にだけ出す（13.12）。見積もりのトークン数だけを出し、金額は出さない（13.10）。
- 生成した文は、インシデントと一緒にサーバーに保存する。インシデントの保持期間に合わせて消える（13.1）。viewer 以上が見られる（13.2）。インシデントの詳細と、チャットのタブの区画の両方から参照できる（13.3）。
- 匿名化の仕組みを広げて対応できる項目は LLM に渡す。匿名化で対応できない情報は渡さない。例外は設けない（13.4）。イベントの本文と手掛かりの本文は送らない（13.5）。件名と要約は送らない（13.6）。
- 対象を絞るかどうかを、送信の前に利用者が選べる。既定は絞らない（13.8）。
- 生成した文は、要約欄と経過（メモ）に写せる（13.11）。admin が 1 件ずつ削除できる（13.13）。

改訂 6 で見つけた、他の計画書の決定と両立しない点は、本文を変えずに 15 章に挙げる。

## 1. 前提（コードで確かめたこと）

### 1.1 チャットの経路と、そのプレビュー

- `POST /chat` は operator 以上（`api/routes/chat.py:110`）。LLM が未設定なら 503（`chat.py:117-124`）。
- `POST /chat/preview` は `settings.effective_chat_preview_enabled` が偽なら 404（`chat.py:173-181`）。この設定の既定は None で、本番では無効（`settings.py:261-266`、`:522-527`）。
- 本番のプレビューは匿名化を強制するが（`chat.py:189-191`）、実際の送信は設定のとおりに動く（`services/chat/chat_llm_payload.py:395`）。つまり、チャットでは見た内容と送る内容がずれうる。
- 画面のプレビューは任意の操作で、押さなくても送れる（`frontend/src/hooks/useChatPanelController.ts:442-470`）。

本書の生成のプレビューは、この設定から切り離す（4 章）。

### 1.2 匿名化の仕組み（`services/llm/llm_anonymization.py`）

- 識別子として扱うキーは 5 つだけ（`_COLLECT_KEYS`、17〜23 行）。`entity_name`（entity）、`entity_moid`（moid）、`user_name` と `username`（user）、`vcenter_label`（vcenter）。値が文字列のときだけ集められ（`_collect_pairs`、156〜165 行）、同じ値は同じトークンになる。
- `LlmAnonymizer.token_for(category, value)`（57〜73 行）は、区分の名前を任意の文字列で受け、`__LM_{区分}_{連番}__` の形のトークンを返す。新しい区分（`device` など）は、このクラスを変えずに使える。
- 本文の置換（`anonymize_plain_text`、181〜236 行）は、キーが `message` の文字列にだけ働く（`_anonymize_node`、239〜252 行）。置換するのは、IPv4（25〜31 行）、登録済みの原文（2 文字以上）、既知の形式の moid（`_MOID_PATTERN`、40〜43 行。`naa.` などのデバイス ID には当たらない）。
- それ以外の文字列は、識別子キーでなければ **変換されずにコピーされる**（252 行）。
- vCenter 名は、キーとは別に登録する。`load_all_vcenter_anonymization_strings` は `vcenters` の今の名前と接続先だけを集める（`services/vcenter_labels.py:66-75`）。
- 逆変換は `deanonymize_text`（112〜120 行）。

チャットの `anonymize_chat_for_llm`（289〜333 行）は、JSON 全体を通すが、タイムラインは別に扱う。メトリクスの表題のホスト名だけをトークン化し、タイムラインの残りは変換せずに載せる。

### 1.3 今回送る材料は、チャットの材料とは別物である

チャットのタイムラインは、ダイジェストから作る別のモデルである（`services/chat/chat_incident_timeline.py:33-71`、`services/chat/chat_context_timeline_entries.py:105-173`）。本書の材料の根拠にはしない。

本書の材料は、次の 2 つから作る。

- タイムラインの応答 `IncidentTimelineViewResponse`（`api/schemas/incident_timeline_view.py:499-519`）と、その内部の型（132〜497 行）。組み立ては `services/incident_timeline_view.py`（2681 行）。
- インシデントの写しと状態（`db/models.py` の `Incident`（1185 行）、`IncidentEntry`（1210 行）、`IncidentDiagnosticRun`（1226 行）、`IncidentEvent`（1259 行）、`IncidentAlert`（1291 行）、`IncidentLog`（1320 行、Issue #548 で追加）、`IncidentSnapshot`（1358 行）と、紐付けたスナップショットの `IncidentTimelineManualSnapshot`（1160 行））。

タイムラインの要求（`IncidentTimelineViewRequest`、`api/schemas/incident_timeline_view.py:49-105`）には、インシデントの ID がない。期間（`from`、`to`）、vCenter、対象の絞り込み（`entity` と `entity_moid` を 1 つずつ）だけである。

### 1.4 インシデントの権限と書き込み

- 一覧・詳細・調査資料の出力は viewer（`api/routes/incidents.py:152`、`:223`、`:191`）。作成、編集、メモ、紐付けとその解除は operator（`:229`、`:265`、`:281`、`:324-383`）。インシデントの削除と経過の削除は admin（`:276`、`:301`）。
- 書き込みは `LockedIncident`（`routes/incidents.py:124-142`）を使う。`lock_incident` は `UPDATE ... RETURNING` で行をロックし、確定まで持ち続ける（`services/incidents.py:260-270`）。この関数は revision を変えず、値を据え置く。
- 書き込みの依存関係 `_incident_write_session`（`routes/incidents.py:85-87`、`WriteSession` は 91 行）は、リクエストの間ずっと 1 つのセッションを開く。LLM の呼び出しをこの形で行うと、トランザクションとロックを呼び出しの間ずっと持つ（4 章で避ける）。
- 認証の依存関係も、リクエストの間セッションを開いたままにする。`RequireOperator` が使う `get_current_principal` は `Depends(get_session)` でセッションを受け取り（`api/auth_deps.py:89-95`）、`get_session` はリクエストの終わりに確定する（`api/deps.py:20-37`）。診断のプレビューは、処理の前に `await session.commit()` で確定させている（`api/routes/diagnostics.py:371`）。調査資料の出力も、読み終えたら確定させてから生成する（`routes/incidents.py:211-213`）。明示的にセッションを開くには `session_scope`（`db/session.py:130-150`）を使う。
- SQLite のエンジンは WAL を設定していない（`db/session.py:29-37`）。
- 経過（`IncidentEntry`）の `kind` は `note`、`change`、`link`、`diagnostic` の 4 つ（`api/schemas/incidents.py:16`）。DB の列は `String(16)` で、検査制約は無い（`alembic/versions/c2d3e4f5a6b7_add_incident_records.py:47-59`。後のマイグレーションも制約を足していない）。画面は `z.enum` で 4 つに限って読む（`frontend/src/api/schemas/incidents.ts:81`）。表示の名前は `frontend/src/panels/incidents/IncidentDetails.tsx:26`、調査資料の出力の名前は `services/incident_export.py:41`。
  - `note`: 利用者のメモ。`POST /incidents/{id}/entries` の本文は `body` だけで（`api/schemas/incidents.py:101-109`）、`kind="note"` を固定で入れる（`routes/incidents.py:292-294`）。上限 `MAX_NOTES`（1,000）は `kind == "note"` の行だけを数える（`:283-291`）。
  - `change`: 件名、重大度、担当などの変更の前後の値をそのまま書く。要約の変更は「要約を更新しました。」とだけ書く（`services/incidents.py:277-306`）。
  - `link`: 紐付けの件数を、定型の文と数で書く（`services/incidents.py:501-522`）。
  - `diagnostic`: 「診断「コマンドの題」をホスト名で実行した（結果）」の形（`services/diagnostics/runs.py:420-429`）。
- 経過の削除（admin）は、行を残して `body` を空にし、`deleted_by`、`deleted_at` を入れる（`routes/incidents.py:301-314`）。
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

### 1.6 フロントの現状

- `GET /config` は、LLM の設定の有無も機能の有効・無効も返さない（`api/routes/config.py:25-39`）。フロントは `frontend/src/hooks/useAppConfig.ts` で読む。
- チャットのタブの表示は `hasRole('operator')` で出し分けている（`frontend/src/App.tsx:127`）。
- 送信前のプレビューの部品 `ChatPromptPreviewModal` は、引数が `ChatPreviewResponse` で、チャット専用である（`frontend/src/panels/chat/ChatPromptPreviewModal.tsx:30-35`）。
- 画面の書き込みの規則（`docs/development/frontend.md:183-200`）: 一度送ると取り消せない要求には、二重送信の防止と、応答が不確かなときの扱いを決める。何も変えない POST は `apiQuery`、変更の要求は `apiPost`（`:198-200`）。一覧は `useListLoad` と `ListState`（`frontend.md:172`）。
- 根拠のリンク先: タイムラインの一覧の行は `id="timeline-item-<項目の ID>"` と `data-item-id` を持ち（`frontend/src/panels/timeline/TimelineItemList.tsx:41-43`、`:120`）、`revealItem` でその行へ移れる（`TimelinePanel.tsx:841-850`）。インシデントの詳細の写しの行は `id="incident-<インシデント ID>-event-<写しの ID>"`（`alert`、`log` も同じ形）を持つ（`IncidentDetails.tsx:279`、`:296`、`:315`）。

### 1.7 LLM の呼び出し

- LLM の種類は `openai_compatible`、`gemini`、`copilot_cli`（`settings.py:11`）。
- 用途の種類は `digest` と `chat`。定義は `services/llm/llm_profile.py:10` と `services/llm/llm_factory.py:13` の 2 か所にある。実行の種類は `period_chat` と `digest`（`services/llm/llm_tracing.py:14`）。
- 時間切れ: `llm_chat_timeout_seconds` の既定は None で（`settings.py:889`）、未設定ならダイジェストの `llm_digest_timeout_seconds`（既定 60 秒、`settings.py:883`）に落ちる（`services/llm/llm_profile.py:103-107`）。実際の値は `resolve_llm_profile(settings, purpose="chat").timeout_seconds` で得る。
- `with_structured_output` を使う箇所はない。`bind_tools` は WEB 検索だけ（`services/chat/chat_web_search.py:165`）。
- copilot_cli は LangChain の ChatModel を使わず、1 本の文字列のプロンプトで呼ぶ（`services/llm/llm_factory.py:40-44`、`services/llm/copilot_cli_llm.py`）。
- モック（`mocks/mock_llm.py:75-77`）は固定の文を返す。モックのモードと E2E では、JSON を期待する検証で必ず捨てられる。

### 1.8 漏れを止めるテスト（`tests/test_storage_nfs_not_exported.py`）

- `GUARDED`（104〜117 行）に挙げたパッケージ（`services.llm`、`services.chat`、`services.digest`、`services.incident_timeline_view`、調査資料の出力、通知、監査など）から import を推移的にたどり、状態の表・対応の表を読むモジュール（`READERS`、83〜91 行）に届かないことを確かめる。
- `services.event_patterns.group_relations`（データストアの名前を読む）は、`VETTED_READERS`（65〜72 行）に挙げた入口からだけ届いてよい。新しい入口から届くとテストが落ちる。
- `device_datastores` の名前を書いてよいモジュールは `DEVICE_DATASTORES_ALLOWED`（76〜81 行）に限る。
- このテストが見るのは、`GUARDED` のパッケージの下のモジュールだけである。
- タイムラインの応答の型（`api/schemas/incident_timeline_view.py`）が import するのは、型の定義（`api.schemas.base`、`api.schemas.inventory`、`services.event_patterns.definitions`）だけである（7〜17 行）。`group_relations` には届かない。

本書のモジュールをこのテストにどう載せるかは、9.1 と 10 章に書いた（設計）。

## 2. 匿名化の調査（送る欄の許可リスト）

### 2.1 方式

JSON 全体に匿名化をかけて送る方式は採らない。1.2 のとおり、変換されるのは `message` と 5 つの識別子キーだけで、それ以外の文字列は素通りするためである。

代わりに、材料を組み立てる関数が、送る欄を **許可リスト** で選んで送信用の構造を作る。許可していない欄は、構造に入れない。欄ごとの区分は次の 3 つ。

| 区分 | 扱い | 例 |
|---|---|---|
| 識別子（I） | 値の全体を、区分ごとのトークンに置き換える（`token_for`）。同じ値は同じトークンになる | 対象名、moid、vCenter 名、ホスト名、デバイス ID、人名 |
| そのまま（P） | 列挙、数値、時刻、組み込みの定数だけ | 種別、重大度、件数、時刻、障害パターンの題と説明 |
| 送らない（N） | 欄ごと入れない | 件名、要約、本文、経過のメモ、機器の出力、内部の ID |

区分を決める規則:

- **値の全体が 1 つの名前か ID である欄は I にする。** 匿名化の仕組み（全体の置換）で対応できるため、決定のとおり渡す。人名も I にする（Issue #555 の 2 つ目のコメントは、担当とメモを書いた利用者の名前を、匿名化できるものとして渡す対象にしている）。
- **自由記述や、複数の値を含む文は N にする。** 登録した名前だけの置換では、登録していない固有名が残る。決定のとおり、渡さない（例外なし）。
- **内部の ID（行の ID、外部キー、ハッシュ）は N にする。** 材料の中では、リクエストごとに振る短い ID（`E1`、`A2` など）で指す（5.3）。
- **プラグインが任意の値を入れられる種類の名前**（`metric_key`、`log_kind`）は、組み込みの値の一覧に有るものだけ P にし、無いものは N にする。
- イベントの種別（`event_type`）は P にする。プラグインも値を入れられるが、種別は vSphere の型の名前か、プラグインが宣言する種別の名前で、障害パターンの判定や平常との比較が種別そのものを鍵にしている。組み込みの一覧を持てないため、`metric_key` と同じ規則は当てない（14 章の「確かめられなかったこと」に、プラグインの種別の実際の値を挙げた）。
- **どの欄にも当てはまらない値は N にする。** 診断の引数で 4 つの型のどれにも全体一致しない値、読めないスナップショットの結果などがこれにあたる。

I の区分（`token_for` に渡す名前）は、既存の `entity`、`moid`、`user`、`vcenter` に、`host`（ログのホスト名、診断の接続先）、`device`（ストレージのデバイス ID）、`ip`（診断の引数の IPv4）を足す。チャットの関数（`_COLLECT_KEYS`、`anonymize_chat_for_llm`）は変えない（9.2）。

区分 B（本文の中の名前だけを置換して送る）は、13.5 の決定（本文を送らない）により、v1 の材料には無い。このため置換の辞書は、識別子の欄のトークン化と、生成した文の逆変換にだけ使う。

### 2.2 インシデントの写しの欄ごと

| モデルと欄 | 区分 | 理由 |
|---|---|---|
| `Incident.status`、`level`、`started_at`、`resolved_at`、`created_at`、`updated_at` | P | 要約の骨組み |
| `Incident.title`（件名）、`summary`（要約） | N | 13.6 の決定。自由記述 |
| `Incident.assignee`、`created_by`、`updated_by` | I（user） | 人名。値の全体を置き換える |
| `Incident.id`、`revision` | N | 内部の値 |
| 写しと経過のすべての表の `id`、`incident_id`（`IncidentEntry`、`IncidentEvent`、`IncidentAlert`、`IncidentLog`、`IncidentDiagnosticRun`、`IncidentSnapshot`） | N | 内部の ID と外部キー。写しの `id` は根拠の参照（5.3）に使うが送らない |
| `IncidentEvent.event_type`、`severity`、`notable_score`、`occurred_at`、`entity_type`、`added_at` | P | 列挙、数値、時刻 |
| `IncidentEvent.entity_name`（entity）、`entity_moid`（moid）、`vcenter_name`（vcenter）、`user_name`、`added_by`（user） | I | 値の全体を置き換える。`vcenter_name` は写しの値そのものを登録する（2.6） |
| `IncidentEvent.message`、`user_comment` | N | 13.5 の決定（本文）。`user_comment` も自由記述 |
| `IncidentEvent.event_id`、`vcenter_id`、`collector_id`、`vmware_key` | N | 内部の ID |
| `IncidentAlert.alert_level`、`state`、`rule_type`、`occurred_at`、`added_at` | P | 列挙と時刻 |
| `IncidentAlert.rule_name` | N | 利用者が付けたルールの名前。自由記述 |
| `IncidentAlert.entity_moid`（moid）、`vcenter_name`（vcenter）、`added_by`（user） | I | 同上 |
| `IncidentAlert.entity_name` | I（entity） | 共通の対象の鍵（Issue #573）の通知では、moid の代わりに「クラスタ cl01」のような表記が入り、`entity_moid` は None（`services/incidents.py:366-403`）。値の全体を 1 つのトークンにする |
| `IncidentAlert.context_key` | N | 内部のキー（`services/alerting/alert_eval_common.py:92-94`）。共通の対象の鍵では `@device/<デバイス ID>` を含む |
| `IncidentAlert.alert_history_id`、`rule_id`、`vcenter_id` | N | 内部の ID |
| `IncidentLog.log_kind` | 組み込みの値（`vmkernel`、`hostd`、`vpxa`）は P、それ以外は N | 遠隔のログのコレクタの組み込みの種類（`packages/remote-log-collector/src/vea_remote_log_collector/config.py:10`）。プラグインが任意の値を宣言できる |
| `IncidentLog.severity`、`occurred_at`、`collected_at`、`effective_at`、`message_truncated`、`added_at` | P | 列挙、時刻、真偽 |
| `IncidentLog.host`（host）、`vcenter_name`（vcenter）、`added_by`（user） | I | 値の全体を置き換える。`host` が IPv4 でも同じ |
| `IncidentLog.message` | N | 13.5 の決定（ログの本文も本文として扱う） |
| `IncidentLog.log_id`、`vcenter_id`、`collector_id`、`source_id`、`file_generation`、`byte_offset` | N | 内部の ID と位置 |
| `IncidentEntry.kind`、`created_at`、`deleted_at` | P | 経過の種類と時刻 |
| `IncidentEntry.author`、`deleted_by` | I（user） | 人名 |
| `IncidentEntry.body`（`kind` が `note`、`change`、`diagnostic`、改訂 6 で足す `llm`） | N | 自由記述。`change` には件名と担当の前後の値、`diagnostic` にはコマンドの題とホスト名が文に入る（1.4）。状態の変化は、構造の欄から作る |
| `IncidentEntry.body`（`kind` が `link`） | P | 定型の文と件数だけ（`services/incidents.py:501-522`） |
| `IncidentDiagnosticRun.command_kind`、`product`、`executed`、`status`、`exit_status`、`error_code`、`elapsed_ms`、`started_at`、`finished_at`、`stdout_truncated`、`stderr_truncated`、`ssh_port` | P | 列挙、数値、時刻 |
| `IncidentDiagnosticRun.command_ref`、`command_title` | 組み込みのコマンド（`command_kind` が `builtin`）は P、カスタムは N | 組み込みは定数。カスタムは admin が付けた名前と ID |
| `IncidentDiagnosticRun.params` | 値は型ごと: `vmnic`・`vmk` は P、`ipv4` は I（ip）、`device` は I（device）。4 つの型のどれにも全体一致しない値は N。キーは組み込みのコマンドだけ P、カスタムは送らない（値だけを並べる） | 引数は 4 つの型のどれかに全体一致する値に限られる（`services/diagnostics/catalog.py:14-19`、`:70-76`）。保存した行には型が無いので、値の形で型を決める |
| `IncidentDiagnosticRun.host_name`、`ssh_host`（host）、`ssh_username`、`run_by`（user） | I | 値の全体を置き換える |
| `IncidentDiagnosticRun.command_line`、`stdout`、`stderr` | N | 機器の出力と、引数を埋め込んだ文。固有名の位置が決まらない |
| `IncidentDiagnosticRun.target_id` | N | 内部の ID |
| `IncidentSnapshot.added_at` | P | 紐付けた時刻 |
| `IncidentSnapshot.added_by` | I（user） | 人名 |
| `IncidentSnapshot.snapshot_id` | N | 内部の ID（紐付けたスナップショットの行を指す） |
| `IncidentTimelineManualSnapshot.from_time`、`to_time`、`timestamp_utc`、`snapshot_kind`、`created_at` | P | 期間、時刻、列挙 |
| `IncidentTimelineManualSnapshot.result_payload` | タイムラインの応答と同じ型（保存時の `POST /api/incident-timeline/view` の結果。`db/models.py:1175-1178`）なので、2.3 の表で欄を選ぶ。型として読めない結果は材料に入れず、プレビューに「読めなかった保存の結果 n 件」と出す | 材料に入れる範囲は 3.3 |
| `IncidentTimelineManualSnapshot.operator_note`、`trigger_evidence`、`graph_context`、`build_request_payload`、`view_request_payload` | N | 自由記述（自動のスナップショットでは、ルール名とキーが入る。`services/incident_timeline_snapshot.py:93-106`）、画面の状態、要求の写し |
| `IncidentTimelineManualSnapshot.id`、`trigger_id` | N | 内部の ID |

### 2.3 タイムラインの手掛かり（`IncidentTimelineViewResponse`）の欄ごと

`api/schemas/incident_timeline_view.py` の型による。欄は一つずつ分類し、分類表はテストで全欄を確かめる（9.1）。手掛かりの `title` と `detail` の出どころは、14 章の「確かめたこと」に書いた。

| 型と欄 | 区分 | 理由 |
|---|---|---|
| 応答の `from_utc`、`to_utc`、`anchor_utc`、`bucket_seconds`、`total_items`、`truncated`、`config_change_items_total`、`config_change_items_shown`、`config_change_items_truncated` | P | 期間と件数 |
| 応答の `omitted_sources[]`（`source`、`reason`） | P | 列挙 |
| `overview[]`（`IncidentTimelineOverviewBucket`）の全欄 | P | 件数と時刻 |
| `items[]`（`IncidentTimelineViewItem`）の `id` | N（材料の短い ID に置き換える） | 内部の値 |
| `items[].title` | N（種別と件数、`ref` の欄から作る） | 通知はルール名、ログはホスト名を含む文 |
| `items[].detail` | N | 13.5 の決定。メトリクスの `detail` は数値だけの文だが、同じ値を `ref` の欄（P）で送る |
| `items[].kind`、`timestamp_utc`、`end_utc`、`level`、`entity_type`、`score`、`count`、`config_change_kind`、`entity_match` | P | 列挙、時刻、数値 |
| `items[].entity_name`（entity）、`vcenter_name`（vcenter） | I | 値の全体を置き換える |
| `items[].vcenter_id` | N | 内部の ID |
| `items[].ref.event_type`、`alert_rule_type`、`alert_state`、`scope_kind`、`threshold_pct`、`peak_value`、`peak_at_utc`、`sample_count`、`continues_from_before`、`continues_after` | P | 種別、数値、時刻 |
| `items[].ref.metric_key` | 組み込みのキーは P、それ以外は N | コレクタのプラグインが足すキーは任意の文字列になりうる |
| `items[].ref.entity_moid` | I（moid） | 値の全体を置き換える |
| `items[].ref.scope_value` | I（`scope_kind` が `cluster` なら moid、`device` なら device） | 共通の対象の鍵の値（クラスタの moid かデバイス ID。`services/alerting/alert_eval_common.py:79-89`） |
| `items[].ref.alert_rule_name` | N | 利用者が付けた名前 |
| `items[].ref.event_id`、`alert_history_id`、`alert_rule_id`、`log_id` | N | 内部の ID |
| `highlights.first_signal` | `items[]` と同じ | 型が `IncidentTimelineViewItem` |
| `highlights.top_entities[]`（`IncidentTimelineTopEntity`） | `entity_name`（entity）、`entity_moid`（moid）、`vcenter_name`（vcenter）は I。`entity_type`、`item_count`、`first_seen_utc` は P。`vcenter_id` は N | 出来事の多い対象 |
| `highlights.new_event_types[]`（`IncidentTimelineNewEventType`） | 全欄 P（`event_type`、`count`、`first_seen_utc`、`max_score`、`member_count`） | 種別名と数値 |
| `highlights.new_log_patterns[]`（`IncidentTimelineNewLogPattern`） | `vcenter_name` は I（vcenter）、`hosts` は要素ごとに I（host）。`template`、`pattern_key` は N（ログの本文から作る）。`log_kind` は 2.2 と同じ規則。件数、`max_severity_rank`、時刻は P。`vcenter_id` は N | ログの型 |
| `highlights.log_patterns_warming_up[]` | `vcenter_name`（vcenter）、`host`（host）は I。`log_kind` は 2.2 と同じ規則。`warmup_ends_at` は P。`source_id`、`vcenter_id` は N | 準備中の一覧 |
| `highlights.detected_pattern_rows[]`（単独の検知とまとまり。Issue #573） | 下の 3 行 | 障害パターンは、この欄から送る（3.3） |
| 同上の `kind`、単独の検知の `detection`（`IncidentTimelineDetectedPattern`） | `kind` は P。`detection` は `pattern_id`、`title`、`description`、`level`、`first_utc`、`last_utc`、`event_count`、`subject`、`entity_type` が P（題と説明は組み込みの 8 件すべてで文字列の定数。`services/event_patterns/definitions.py:50-`）。`vcenter_name`（vcenter）、`entity_name`（entity）、`entity_moid`（moid）、`device_id`（device）は I。`event_ids`、`vcenter_id` は N | `device_id` は本文か引数から取り出したデバイス ID の形の値だけ（`services/event_patterns/detection.py:26-27`、`device_ids.storage_device_id`）。値の全体を置き換えられる |
| 同上の `group`（`IncidentTimelineDetectedPatternGroup`） | `pattern_id`、`title`、`description`、`level`、`host_count`、`first_utc`、`last_utc`、`event_count`、`members_total`、`relations_observed_at`、`relations_status`、`relations_unobserved_hosts` は P。`vcenter_name` は I（vcenter）。`scope.kind` は P、`scope.moid` は I（moid）、`scope.name` は I（entity）、`scope.device_id` は I（device）。`members[]` は `detection` と同じ。`group_id`、`vcenter_id` は N | `group_id` は応答の中だけの値 |
| 同上の `group.candidate_datastores`、`group.device_datastores` | `total`、`stale` は P。`items[]`（`moid`、`name`）は N（暫定。15 章の 1） | データストアの名前と moid は I で置き換えられるが、`device_datastores` は Issue #573 の PR G の決定で LLM に渡さないとしている（型の説明、`api/schemas/incident_timeline_view.py:320-325`） |
| `highlights.detected_patterns[]`、`detected_patterns_total` | 送らない（重複） | `detected_pattern_rows` と同じ検知を、まとめずに並べた欄。両方送ると数が重なる |
| `highlights.detected_pattern_rows_total`、`omitted_patterns` | P | `omitted_patterns` は省いた障害パターンの `pattern.id`（組み込みの定数。`services/event_patterns/query.py:105-123`） |
| `highlights.config_changes[]`（`IncidentTimelineConfigChange`） | `kind`、`label`（`CONFIG_CHANGE_LABELS[kind]` の定数。`services/incident_timeline_view.py:1549`）、`entity_type`、時刻、`event_types`、`event_count`、`diffs_total`、`diffs_first_success_at`、`diffs_multiple_targets` は P。`vcenter_name`（vcenter）、`entity_name`（entity）、`entity_moid`（moid）は I。`user_names` は要素ごとに I（user）。`event_ids`、`vcenter_id` は N。`diffs` は N | `diffs`（`IncidentTimelineConfigDiff`、`api/schemas/inventory.py:160-176`）の `old_value`、`new_value` は任意の値（ポートグループ名、MAC など）。`element` も要素の名前を含む |
| `highlights.unusual_event_types[]`（`IncidentTimelineUnusualEventType`） | `event_type`、`count`、`band`（`BaselineBand` の全欄）、`hour_start_utc` は P。`vcenter_name` は I（vcenter）。`vcenter_id` は N | 平常より多い種別 |
| `highlights.unusual_metrics[]`（`IncidentTimelineUnusualMetric`） | `entity_name`（entity）、`entity_moid`（moid）、`vcenter_name`（vcenter）は I。`value`、`direction`、`band`、`hour_start_utc` は P。`metric_key` は `items[].ref.metric_key` と同じ規則。`vcenter_id` は N | 平常との差 |
| `highlights.unusual_log_hosts[]`（`IncidentTimelineUnusualLogHost`） | `host`（host）、`vcenter_name`（vcenter）は I。`error_count`、`band`、`hour_start_utc` は P。`vcenter_id` は N | 平常より多いホスト |
| `highlights` の状態と件数（`baseline_status`、`baseline_weeks`、`unusual_metrics_omitted`、`config_changes_total`、`config_change_counts`（キーは構成変更の種類の定数）、`config_changes_truncated`、`new_log_patterns_total`、`new_log_patterns_out_of_retention`、`log_patterns_backfill_pending`、`log_patterns_warming_up_total`、`unusual_*_total`） | P | 状態、件数、真偽 |
| 警報の手掛かり（`IncidentTimelineAlarmClues`、539〜599 行） | v1 の材料に含めない（3.2）。含めるときの区分: `alarm_name` は N（vCenter の利用者が付けた名前）。`entity_moid`、`entity_name` は I。`from_utc`、`to_utc`、`anchor_utc`、`entity_type`、件数、真偽、`member_scope`、`member_entity_types`、`member_omitted_reason` は P。`alarm_interval_id`、`vcenter_id` は N。`first_signal`、`member_first_signal`、`new_event_types`、`config_changes`、`omitted_sources` は上の区分に従う | 要求に `alarm_interval_id` が要り、インシデントからどの区間を選ぶかの規則が無い |

### 2.4 タイムラインと写しの外にある情報（影響範囲・原因 VM）

- 影響範囲（`GET /inventory/impact`、`api/routes/inventory.py:81-`）の応答は `InventoryImpactResponse`（`api/schemas/inventory.py:78-89`）。対象と、関係ごとの対象の一覧（moid、種類、名前）、関係の変化、LUN のグループ（`luns`。デバイス ID とホスト）を持つ。
- 原因 VM（`GET /inventory/top-vms`、`inventory.py:121`）の応答は `InventoryTopVmsResponse`（`api/schemas/inventory.py:153-157`）。ホストの moid、ホストの峰の値、指標ごとの VM（moid、名前、峰の値と時刻、点の数）を持つ。
- どちらも、要求に対象（vCenter と moid）と時刻が要る。インシデントの材料にするには、どの対象と時刻で呼ぶかの規則が要る。v1 の材料には入れない。区分を決めるなら、名前と moid は I、数値と時刻は P、`luns` は 2.5 の LUN と同じ扱いになる。影響範囲の本体は `services.inventory_impact` が関係の表を読み、`luns` は対応の表を読むので、1.8 のテストの入口に足す判断も要る。Issue #578（調査資料への影響範囲・原因 VM の追加）の後に決める（11 章）。

### 2.5 機能追加で増えた情報（Issue #579）を材料にするか

Issue #579 は、機能追加で増える情報を、Issue #555 と Issue #557 の材料にすると定めている。改訂 6 の時点で増えた情報ごとに、v1 で材料にするかを決める。区分は、材料にするとしたときのものである。

| 増えた情報（Issue） | 今の置き場所 | 区分（材料にするなら） | v1 で材料にするか |
|---|---|---|---|
| 検知のまとまり（Issue #573）: 共通の対象、ホストの数、メンバー、関係の観測の時刻 | タイムラインの応答 `detected_pattern_rows` | 2.3 の表のとおり。クラスタの名前と moid、デバイス ID は I | **する**（2.3） |
| 検知のまとまりのデータストア（Issue #573 の B2 の候補、PR G の載っていたデータストア） | タイムラインの応答（同上） | 名前と moid は I（値の全体） | **しない**（暫定。15 章の 1） |
| 共通の対象の鍵の通知（Issue #573 の PR F） | タイムラインの `items[].ref.scope_*`、写しの `IncidentAlert.entity_name` | I（2.2、2.3） | **する** |
| ログの紐付け（Issue #548） | 写し `IncidentLog` | 2.2 の表のとおり。ホストは I、本文は N | **する**（本文を除く） |
| 障害パターンのデバイス ID（PDL。Issue #398、引数からの取り出しは Issue #570） | タイムラインの検知の `device_id` | I（device） | **する**。ストレージの計画書は扱いを Issue #555 に委ねている（[storage-paths](2026-12-08-storage-paths.md) の 838 行目） |
| イベントの引数と fault の型（Issue #570、[event-arguments](2026-12-08-event-arguments.md)） | `events.arguments`、`arguments_truncated`、`fault_type`（`db/models.py:503-505`）。`GET /api/events/{id}` だけが返し、タイムラインの応答と写しには入らない | 引数は N（キーと値が任意で、本文と同じく固有名の位置が決まらない）。`fault_type` は P（vSphere の型の名前） | **しない**（材料の元に無い。引数は N で、13.5 の決定とそろう） |
| VM とホストの状態（Issue #564）、ハードウェアのヘルスとセンサー（Issue #561）、時刻ずれと NTP（Issue #565） | 状態の表 `inventory_entity_states` と変化の表。`GET /api/inventory/entity-states`、`attention/vms`、`attention/hosts` などが返す（`api/schemas/inventory.py:304-427`） | 状態の値（電源、Tools、ハートビート、時刻の差、NTP の動作）は P。センサーの名前（要素 `{sensorType}/{name}`）、NTP サーバーの名前（`ntp_servers`）は I（値の全体） | **しない**（暫定。材料の元に無い。15 章の 3） |
| 証明書とライセンスの期限（Issue #565） | 状態の表。`GET /api/inventory/attention/expirations`（`ExpirationItem`、`api/schemas/inventory.py:548-575`） | 種類、状態、期限、日数は P。`license_name`、`edition_key`、`assignee_name` は I | **しない**（暫定。15 章の 3） |
| ストレージのマウント（Issue #562） | 状態の表 `storage.mount`。`StorageMountItem` など（`:430-470`） | ホスト名、データストア名は I。`mounted`、`accessible`、`datastore_type` は P。`inaccessible_reason` は vSphere の列挙なら P | **しない**（暫定。15 章の 2） |
| NFS の接続先（Issue #562） | 状態の表 `storage.nfs` | サーバーの名前（`remoteHost`）は I にできるが、輸出のパス（`remotePath`）はパスの中に名前を含みうる | **しない**。ストレージの計画書の N3 の決定（LLM に渡さない）に従う（15 章の 2） |
| LUN とパス（Issue #562） | 状態の表 `storage.lun`、`storage.path`。`StoragePathLun`、`StoragePathChangeItem`（`:473-540`） | デバイス ID は I（device）。LUN とパスの状態、本数は P。パスの名前は、`vmhbaN:CN:TN:LN` の形だけは P にできるが、それ以外の形は IQN・WWN・アドレスを 1 つの文に含み、N | **しない**（暫定。15 章の 2） |

- 「しない」としたものは、どれも今の材料の元（タイムラインの応答と写し）に入っていない。読むには、状態の表・対応の表を読むモジュールを材料の組み立てから呼ぶことになり、1.8 のテストの `READERS` に届く。足すときは、そのテストの一覧と理由を同じ PR で直す。
- 「暫定」としたものは、他の計画書で「LLM に渡さない」と決めているか、扱いが決まっていない。Issue #555 の方針（匿名化で対応できるものは渡す）と両立しないので、15 章に挙げて利用者の判断を待つ。

### 2.6 登録の範囲と、vCenter 名の変更

- 置換の辞書には、送る構造の I の欄の値を登録する。区分 B の欄が無いため（2.1）、送らない欄の値を登録する必要は無い。
- 写しの `vcenter_name` は、紐付けた時点の名前のまま残る。`load_all_vcenter_anonymization_strings` は今の名前だけを集める（`services/vcenter_labels.py:66-75`）。送る構造では写しの値をそのまま I にするので、名前を変えた vCenter の古い名前もトークンになる。テストで、名前を変えた後の写しが置き換わることを確かめる（9.1）。
- 同じ値が、区分の違う欄に現れることがある（ホスト名が `entity_name` とログの `host` の両方に入るなど）。トークンは区分ごとに振るので、別のトークンになる。LLM の文を戻すときは、どちらも同じ原文に戻る。
- 2 文字未満の名前も、I の欄では全体を置き換える（本文の置換ではないため、既存の 2 文字の下限は関係しない）。

### 2.7 チャットの経路から分かること

- チャットは、ダイジェストの `message` を送っている（`services/digest/digest_context.py:54-63`）。本書の材料は 13.5 の決定で本文を送らないので、チャットより厳しい。

## 3. 生成とインシデントの結び付き

### 3.1 生成はインシデントに紐付けて行う

- 生成の API は `/incidents/{id}/llm-texts` の下に置く。保存先がインシデントであるため。
- タイムラインの画面から生成する場合、画面は先にインシデントを選ぶ（一覧から選ぶ）。インシデントを選ばないと、生成の操作は無効になり、「インシデントを選ぶと生成できます」と出す。
- 紐付かない生成は作らない（13.7）。

### 3.2 期間と対象の規則

- 期間の始まり: `started_at`。無ければ、紐付けたイベント、通知、ログの最も早い時刻（ログは `effective_at`）。どれも無ければ、生成を拒否する（409、「期間を決められません」）。
- 期間の終わり: `resolved_at`。解決していなければ、プレビューの時刻（`now`）。期間はプレビューの時点で決まり、プレビューの一時保存（5.1.1）に入る。生成の要求は期間を送らない。
- 期間の幅: タイムラインの API は 90 日までしか受け付けない（1.5.1）。幅が 90 日を超えるときは、終わりから 90 日に切る。切ったことと、切る前と後の期間をプレビューに出す（13.8）。
- **対象の範囲は、プレビューの要求の `target_scope` で利用者が選ぶ（13.8）。** 値は `all`（絞らない。既定）と `linked`（紐付いた対象に絞る）。画面で切り替えたら、プレビューを作り直す。生成は、プレビューで決めた範囲で送る（生成の要求では選べない）。
- **`all`（絞らない）**: 紐付けた写し（イベント、通知、ログ）の vCenter ごとに、`vcenter_id` を指定し、対象を指定せずにタイムラインを組み立てる（1 回の要求で複数の vCenter を指定できないため）。vCenter は 3 台までとし、超えたら写しの件数の多い順に 3 台を選ぶ。選ばなかった vCenter をプレビューに出す（13.8）。紐付けた写しが無ければ、vCenter を指定せずに 1 回組み立てる。
- **`linked`（紐付いた対象に絞る）**: 対象ごとに、`vcenter_id` と `entity_moid`、名前があれば `entity` を指定して組み立てる（`entity` を渡すと、そのホストのログも入る。1.5.1）。
  - 対象は、写しの `(vcenter_id, entity_moid)` の組。写しの件数の多い順に 5 つまでとし（5 は改訂 6 で決めた値。13.8 の決定に数は無い）、超えた分をプレビューに出す。vCenter の 3 台の上限も同じく当てる（選んだ対象の vCenter が 3 台を超えたら、写しの多い vCenter の対象を残す）。
  - moid の無い写し（古い行、共通の対象の鍵の通知）と、ログの写し（ホスト名だけ）は、対象の組にならない。プレビューに「対象を特定できない写し n 件」と出す。写しそのものは材料に入る（2.2）。
  - 対象ごとの組み立ては、順に呼ぶ（枠は呼び出しごとに取って返す。1.5.1）。結果は対象ごとの区画にする。まとめない。
  - 絞ったときの手掛かりの範囲は、タイムラインの画面で同じ対象に絞ったときと同じである（同じ関数を呼ぶ）。関連する対象として一致したイベント（`entity_match` が `related`）も入る。
  - 紐付けた写しに対象の組が 1 つも無いときは、プレビューを 409（「絞る対象がありません」）にし、画面は「絞らない」に戻すよう案内する。
- 古いインシデント: イベントとログの行の保持は既定 7 日である（1.5）。それより古い期間では、タイムラインの手掛かりはほぼ空になり、材料はインシデントの写しと、紐付けたスナップショットの結果（3.3）が中心になる。この場合も生成はするが、プレビューに「イベントの行が保持期間を過ぎているため、写しと保存した結果だけで作ります」と出す。
- 警報の手掛かり（`IncidentTimelineAlarmClues`）は、v1 の材料に含めない。要求に `alarm_interval_id` が要り（1.5.1）、インシデントからどの区間を選ぶかの規則が無いため。
- タイムラインの画面の今の絞り込みは、生成には使わない。画面は、期間、vCenter、対象の範囲を表示して、利用者が確かめられるようにする。
- タイムラインの組み立てが 503（混雑）か 422（行数の上限）になったら、プレビューも同じ状態を返す（8.1）。

### 3.3 材料の組み立て

送る構造は、次の区画で作る。各区画は 2 章の許可リストで欄を選び、件数の上限（13.9）で切る。

| 区画 | 元 | 件数の上限 |
|---|---|---|
| インシデント | `Incident` の P と I の欄、経過の行（`kind`、時刻、書いた人。`link` だけは本文も） | 経過は新しい順に 50 行 |
| 写し: イベント | `IncidentEvent` | 50 件（13.9） |
| 写し: 通知 | `IncidentAlert` | 20 件（13.9） |
| 写し: ログ | `IncidentLog`（本文を除く） | 20 件（改訂 6 で決めた値。13.9 の決定の後に増えた写しのため、通知と同じ数にした） |
| 写し: 診断 | `IncidentDiagnosticRun`（2.2 の欄） | 新しい順に 10 件（同上） |
| 手掛かり | タイムラインの応答（vCenter ごと、または対象ごとの区画）。`highlights` と `items[]` | 手掛かりは種類ごとに 20 件（13.9）。`items[]` は手掛かりの 1 種類として 20 件 |
| 保存した結果 | 紐付けたスナップショットのうち `result_payload` のあるもの。`highlights` だけ | 新しい順に 3 件。中の手掛かりは種類ごとに 20 件（同上） |

- 障害パターンは `detected_pattern_rows` から送り、`detected_patterns` は送らない（2.3）。
- 経過、ログ、診断、保存した結果の上限は、13.9 の決定に無い値で、改訂 6 で決めた。利用者の決定と違うものではないが、PR D1 のレビューで確かめる。

## 4. 生成の流れ（プレビューの一時保存、トランザクションとロック）

### 4.0 プレビューと送信を一致させる方法

決定の「送る前にプレビューで確認できる」を満たすには、プレビューで見た内容と、実際に送る内容が一致しなければならない。

- **プレビューで組んだ送信用の構造を、サーバーに一時保存し、生成ではそれをそのまま送る。** 生成の要求は、一時保存の ID とハッシュだけを送る。サーバーは材料を組み直さない。
  - 一致が構造で保証される。取り込みの遅れ、保持期間の削除、インシデントの編集の影響を受けない。
  - 生成のときにタイムラインを組み立て直さないため、集計の枠を二度取らず、混雑の 503 を生成の段階で起こさない。
  - 一時保存は 1 回だけ使える（消費する）。同じプレビューでの二重送信を、サーバーの側でも止められる（`docs/development/frontend.md:188`）。
  - 複数のワーカーで動かすため、一時保存はプロセスのメモリではなく DB の行にする（5.1.1）。
- 採らなかった案: 生成のときに材料を組み直してハッシュを照合する。取り込みの遅れに上限が無く（1.5）、未解決のインシデントで食い違いの 409 が繰り返されうるため。

### 4.1 プレビュー

`POST /incidents/{id}/llm-texts/preview`（operator）。本文は `kind` と `target_scope`（`all` か `linked`。省くと `all`）。

1. 確かめる順: 機能が無効なら 404。LLM が未設定なら 503（`chat.py:117-124` と同じ形）。匿名化が無効なら 409（強制して送ることはしない）。
2. 認証の依存関係のセッションを、処理の前に確定させる（1.4。`api/routes/diagnostics.py:371` と同じ）。
3. 読み取りの短いセッション（`session_scope`）で、インシデントの写しを読む。期間、vCenter、対象を決め（3.2）、`build_incident_timeline_view`（`services/incident_timeline_view.py:883`）を順に呼ぶ。ルートの処理は使わない。
4. 2 章の許可リストで送る構造を組み（3.3）、I の欄をトークンに置き換え、件数の上限で切り、トークン数を見積もる。切り詰めはプレビューの中で行う。
5. 送信用の構造を正規化した JSON（キーを並べ、行の並びは時刻と ID で決める）の SHA-256 を `input_sha256` とする。
6. 書き込みの短いセッションで、一時保存の行（5.1.1）を作る。送信用の構造、対応表（トークン → 原文）、`kind`、`target_scope`、期間、`input_sha256`、作った利用者、有効期限を入れる。同じ利用者・同じインシデントの古い一時保存は、一意の制約での `ON CONFLICT DO UPDATE` で置き換える（新しい `preview_id` になる）。あわせて、全利用者の期限切れの一時保存を消す（5.1.1）。
7. 応答: `preview_id`、送る構造（匿名化後）、トークンと元の名前の対応表（画面に出すだけ。13.12）、送らなかった欄の一覧（区分 N、欄の名前だけ）、`input_sha256`、期間（90 日で切ったかどうかと、切る前の期間を含む）、`target_scope`、選んだ vCenter と選ばなかった vCenter、選んだ対象と選ばなかった対象（`linked` のとき）、対象を特定できない写しの数（`linked` のとき）、写しと保存した結果だけで作るかどうか（3.2）、見積もりの入力トークン数（13.10）、有効期限。

プレビューは `chat_preview_enabled` から切り離す。本書の機能の有効（7 章）だけで決まる。本番で匿名化を強制する（`chat.py:189-191`）ことは真似しない。

プレビューは外部へ送らない。一時保存の行を作るが、利用者には見えず、送り直しても同じ利用者・同じインシデントの古い行を置き換えるだけで、二重の登録にならない。このため、フロントは問い合わせとして `apiQuery` で呼ぶ（`frontend.md:198`）。

### 4.2 生成

`POST /incidents/{id}/llm-texts`（operator）。本文は `preview_id` と `input_sha256`。

1. **確かめる**: 4.1 の 1 と同じ順で、404、503、409 を返す。認証の依存関係のセッションを確定させる（4.1 の 2）。
2. **消費（書き込みの短いセッション）**: 一時保存の行を、`id`、インシデント、作った利用者、有効期限内であること、`input_sha256` の一致を条件に、`DELETE ... RETURNING` で取り出す。取り出せなければ 409（`preview_expired`。「プレビューをやり直してください」）。同じセッションで、全利用者の期限切れの一時保存を消す（5.1.1。409 のときも消す）。件数の上限（5.2）を確かめる。このセッションはここで閉じる。
3. **LLM の呼び出し（トランザクションもロックも持たない）**: 取り出した送信用の構造をそのまま送る。タイムアウトは 8 章。応答は 6 章の検証を通し、取り出した対応表で戻す。戻した後の文は、この段階では保存しない。
4. **書き込み（短いセッション）**: `lock_incident` で存在の確認とロックを取る（`services/incidents.py:260-270`）。revision は変えない。行が無ければ（生成の間に削除された）404 を返し、何も保存しない。件数の上限を再度確かめる。`incident_llm_texts` の行を 1 つ追加し、コミットする。
5. **監査**: コミットの後に `audit()` で記録する（8.4）。

注意点:

- 生成の route には、書き込みの依存関係（`WriteSession`、`routes/incidents.py:91`）を付けない。付けると、LLM の呼び出しの間ずっとトランザクションとロックを持つ。読み取りと書き込みは `session_scope`（`db/session.py:130-150`）で明示的に開き、すぐ閉じる。
- 一時保存は 2 で消費するため、LLM の呼び出しや検証が失敗したら、プレビューからやり直す。送った後の失敗ではプレビューを消して取り直させる規則（`frontend.md:189`）と一致する。
- 3 の間にインシデントが編集されても、生成は失敗しない。送るのはプレビューで確かめた構造である。
- 生成は `updated_at` と `revision` を更新しない。更新すると、編集中の利用者が 409 になり（`routes/incidents.py:124-135`）、一覧の並び（最終更新の新しい順）も変わるため。
- 生成の要求は外部へ送るため、フロントは `apiPost` で送る。送信中は二重送信を止める。応答が不確かなとき（通信の切断、時間切れ）は、同じ画面から再送させず、一覧を読み直して、送った時刻より後の同じ種類の行を探す（時計のずれを見込む。`frontend.md:190`）。
- 画面の時間切れは、LLM の実際の時間切れ（`resolve_llm_profile(...).timeout_seconds`。1.7）に 60 秒を足した値にする。値は `GET /config` で受け取る（7.1）。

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
| `input_summary` | JSON | 欄の区分ごとの件数（本文は残さない） |
| `estimated_input_tokens`、`output_chars` | 整数 | 費用の目安（8.3） |
| `generated_by` | 文字列（256） | `incident_actor_name` の形式（`routes/incidents.py:105-113`） |
| `generated_at` | 日時（タイムゾーン付き） | 生成日時 |

- 索引: `(incident_id, generated_at)`、`generated_at`（チャットのタブの一覧）。
- 「インシデントに紐付かない調査の要約」は保存しない。`investigation_summary` は、インシデントの期間で生成したものに限る。

### 5.1.1 表 `incident_llm_previews`（プレビューの一時保存）

4.0 のための表。利用者とインシデントの組ごとに最大 1 行（最新のプレビュー）。生成で消費し（4.2 の 2）、残った行は有効期限で消す。

| 列 | 型と制約 | 内容 |
|---|---|---|
| `id` | UUID、主キー | `preview_id` |
| `incident_id` | UUID、外部キー、`ON DELETE CASCADE`、索引 | 元のインシデント |
| `owner_key` | 文字列。`(owner_key, incident_id)` で一意の制約 | 作った利用者。`principal_owner_key`（`api/auth_deps.py:57-63`）の値。認証が無効のときは `user_id` が None なので（`:68`）、この値を使う。消費できるのは同じ値の利用者だけ |
| `kind` | 文字列（5.1 と同じ検査制約） | 種類 |
| `target_scope` | 文字列（5.1 と同じ検査制約） | 対象の範囲 |
| `period_from`、`period_to` | 日時（タイムゾーン付き） | 決めた期間 |
| `payload` | JSON | 送信用の構造（匿名化後） |
| `reverse_map` | JSON | 対応表（トークン → 原文）。生成で戻すためと、プレビューの対応表（13.12）に使う |
| `refs` | JSON | 材料の短い ID と、根拠の参照・`label`（5.3）の対応 |
| `input_sha256` | 文字列（64 字） | `payload` のハッシュ |
| `estimated_input_tokens` | 整数 | 見積もり（生成の行に写す） |
| `created_at`、`expires_at` | 日時（タイムゾーン付き） | 有効期限は作ってから 15 分 |

- 同じ利用者・同じインシデントの行は 1 つだけにする。`(owner_key, incident_id)` に一意の制約を付け、作るときは `INSERT ... ON CONFLICT (owner_key, incident_id) DO UPDATE` で置き換える。
  - 置き換えでは、`id` を新しい UUID にし、ほかの列もすべて新しい値にする。`id` が変わるため、置き換えた古い `preview_id` は消費の条件（4.2 の 2）に当たらず、409 になる。この表の `id` を参照する外部キーは無いので、主キーを書き換えてよい。
  - 書き方は、既存の upsert と同じく、方言で `sqlalchemy.dialects.postgresql.insert` と `sqlalchemy.dialects.sqlite.insert` を切り替える（`api/routes/alerts.py:182-195`、`services/ingestion.py:50-68`）。SQLite と PostgreSQL のどちらも、一意の制約での `ON CONFLICT DO UPDATE` を 1 文で原子的に行う。並行の 2 つの要求は、PostgreSQL では一意の索引で、SQLite ではデータベースの書き込みのロックで直列になり、後の要求が前の行を置き換える。
  - 並行に、古い `preview_id` の消費と置き換えが走った場合: 消費が先なら、行は消えてから新しい行が入る。置き換えが先なら、消費は 409 になる。どちらでも 1 つのプレビューが 2 回使われることは無い。
  - 採らなかった案: 削除と挿入の前に `lock_incident` でインシデントの行をロックする。プレビューのたびに編集と待ち合い、制約で保証されないため。
- 「有効期限」と「物理的な削除」は分けて扱う。
  - 有効期限: `expires_at`（作ってから 15 分）。期限を過ぎた行は、生成で消費できない。
  - 物理的な削除: 次の 2 つを併用し、上限を「有効期限から 1 分、ただしアプリが動いている間」とする。
    1. 専用のジョブ `purge_llm_previews` を、60 秒ごとに回す（`expires_at <= now` の行を消す）。既存の保持期間の削除のジョブ（`purge_retention`）は `purge_interval_hours`（既定 6 時間、`settings.py:119-123`）ごとにしか回らないため（`jobs/scheduler.py:521-528`）、そこには入れない。登録は `setup_scheduler`（`jobs/scheduler.py:411-`）で、既存の間隔のジョブと同じく `_job_options_for_interval`（`:108-112`）を使う。起動直後に 1 回回す。
    2. プレビューを作るとき（4.1 の 6）と、生成で消費するとき（4.2 の 2）に、同じ短いセッションで、全利用者の期限切れの行を消す。`scheduler_enabled` が偽のときは `setup_scheduler` 自体が呼ばれず（`main.py:216-217`）、ジョブが動かないため、その構成でも次の要求で消えるようにする。
- 残る限界: アプリが止まっている間は、どの仕組みも動かないため、期限切れの行が残る。次に起動したときのジョブの最初の実行で消える。`scheduler_enabled` が偽の構成では、次のプレビューか生成の要求まで残る。
- `reverse_map` には原文が入る。原文はインシデントとタイムラインの内容と同じで、行は上の上限で消える。対応表を残さない方針（12 章）の例外は、この一時保存の間だけである。生成した文の表（5.1）には対応表を入れない。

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

- 1 インシデントあたりの上限は 200 件（13.9）。超えると 409 を返す。
- 個別の一覧は viewer が見られる（13.2）。チャットのタブの一覧は operator 以上（タブの権限）。
- 要約欄への写しは、API を増やさない。画面で要約の入力欄へ文を入れ、利用者が既存の `PATCH /incidents/{id}` で保存する。経過の自動の記録は、既存のとおり「要約を更新しました。」の `change` の行になる（1.4）。

### 5.3 根拠の参照と紐付けの解除

LLM の出力の根拠は、材料の短い ID（`E1`、`A2` など、リクエストごとに振る）で指す。保存するときに、次の形に変換する。

```json
{"ref": {"kind": "incident_event", "id": 123}, "label": "2026-12-08 10:12 通知の発火（ホスト名は登録済みのもの）", "occurred_at_utc": "..."}
```

- 参照の種類は、写し（`incident_event`、`incident_alert`、`incident_log`、`incident_diagnostic_run`）、タイムラインの項目（`timeline_item`。`id` は `event:123`、`alert:45` の形）、障害パターンなどの手掛かり（`timeline_highlight`。種類と、`pattern_id` などの定数の鍵）、保存した結果（`incident_snapshot`）。
- 画面のリンク先は、写しは詳細の行のアンカー（`incident-<インシデント ID>-<event|alert|log>-<写しの ID>`。1.6）、タイムラインの項目は一覧の行（`revealItem` で移る。1.6）。手掛かりと保存した結果は、タイムラインの該当の区画を開く。
- `label` は、保存時点の表示用の要点（時刻、種別、短い題。80 字まで）。紐付けを外した後も、根拠の見せ方を保つために残す。
- 紐付けを外すと、写しは削除される（1.5）。その場合、保存した文の根拠は、`label` だけで示す。画面は「紐付けを外した行」と表示する。
- インシデントを削除すると、文は外部キーの連鎖で消える。

### 5.4 マイグレーション

- Alembic（`alembic/versions`）に、2 つの表（5.1 と 5.1.1）を作るリビジョンを 1 つ追加する（PR C）。5.1.1 の表には、`(owner_key, incident_id)` の一意の制約（名前を付ける）と、`expires_at` の索引を作る。既存の表は変えない。
- 親（`down_revision`）は、改訂 6 の時点の先頭 `a573a1b2c3d4`。並行して Issue #574 が別のマイグレーションを足す予定なので、親は PR C の着手のときに、その時点の先頭に付け替える。先頭の版を固定で書いたテストは無い（`tests/test_db_session_migrations.py:28-` は `get_alembic_head()` と比べる）。
- 既存のインシデントには行が無いことが正常。
- 戻す（downgrade）は 2 つの表を削除する。
- 経過の新しい `kind`（5.5）は、列に検査制約が無いため（1.4）、マイグレーションを要らない。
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
- 上限: `MAX_NOTES` は `note` と `llm` を合わせて数える（どちらも利用者が保存した文であるため）。
- 削除: `note` と同じく admin が削除でき、本文を空にして削除の印を付ける（1.4）。
- 表示: 経過の種類の名前を「LLM の文（写し）」にする。画面（`IncidentDetails.tsx:26`）、スキーマ（`api/schemas/incidents.py:16`、`frontend/src/api/schemas/incidents.ts:81`）、調査資料の出力（`services/incident_export.py:41`）を同じ PR で直す。
- 生成した文を後で削除しても（13.13）、写した経過の行は残る。行は外部キーを持たないため。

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
- 文は全体で 12 個まで（13.9）。
- 報告書の下書きと要約の下書き（`report_draft`、`incident_summary_draft`）は、構造の欄（期間、種別と件数、手掛かり）から作る。件名と要約は送らないため（13.6）、自由記述は利用者が後で補う。指示の文にその旨を書く。

### 6.2 検証（サーバー側。LLM の出力は信用しない）

1. JSON として読め、形（pydantic）に合うこと。読めなければ失敗。
2. 各文の `refs` が 1 つ以上あること。空の文は捨てる。
3. 各 `refs` が、送った材料の ID（一時保存の `refs`、5.1.1）に存在すること。存在しない ID を含む文は捨てる。
4. 捨てた後に文が残らなければ、「根拠になる出来事が足りないため、生成しませんでした」と返し、保存しない。
5. 戻した後の本文に `__LM_` が残っていれば、その文を捨てる。
6. 保存するときに、5.3 の形に変換する。

「根拠の行へのリンクがない文は出さない」は、検証 2〜4 で守る。

### 6.3 出力の描画と写す操作

- 応答の文は、プレーンテキストとして描画する。Markdown のリンクや HTML は解釈しない（9.6 で確かめる）。
- 生成した文であることを、区画の見出しの近くに表示する。「LLM が生成した文です。根拠の行を確かめてから使ってください」。
- 「写す」は、要約欄か経過の入力欄へ文を入れるだけで、自動では保存しない（13.11）。経過へ写した文を保存すると、`kind="llm"` の行になる（5.5）。

### 6.4 呼び出しの種類と、モック

- 用途は既存の `chat` をそのまま使う（`resolve_llm_profile(settings, purpose="chat")`）。`LlmPurpose` は 2 か所に定義があるため（1.7）、新しい値は足さない。設定も増やさない。
- 実行の種類 `RunKind`（`services/llm/llm_tracing.py:14`）にだけ `incident_summary` を足し、トレースで区別する。
- copilot_cli には、チャットの整形（`format_copilot_chat_prompt`）を流用せず、専用の整形を作る。
- WEB 検索は使わない（`bind_tools` を使わない）。
- モックは、材料の ID を読んで、検証を通る JSON を返す仕組みにする（固定の文のままだと、モックのモードと E2E は必ず失敗する）。

## 7. 有効化、表示、設定、文書

### 7.1 設定

- `incident_llm_summary_enabled`（真偽）。PR D1 では既定を偽にする。PR F で既定を真にする。
- 偽のとき、プレビューと生成は 404、一覧は読める（既存の保存済みの文を見られる）。
- `GET /config`（`api/routes/config.py:25-39`）に次の 3 つを足す。
  - `incident_llm_summary_enabled`（機能の有効）
  - `incident_llm_summary_available`（機能が有効で、LLM が設定済みで、匿名化が有効）
  - `incident_llm_summary_timeout_seconds`（LLM の実際の時間切れ。画面の時間切れに使う。4.2）
- フロントは、キーが無い応答を「無効」として扱う（テストで確かめる）。

### 7.2 表示の条件

- viewer には生成と写す操作を出さない（operator 以上）。
- 機能が無効、LLM が未設定、または匿名化が無効のときは、生成の操作を出さない（`available` が偽）。
- 保存した文の一覧（インシデントの詳細とチャットのタブ）は、`enabled` と `available` に関係なく出す。保存済みの行が 0 件のときは、区画ごと出さない。
- プレビューには、対象の範囲の切り替え（「対象を絞らない」が既定、「紐付いた対象に絞る」）、送る内容、トークンと元の名前の対応表（「LLM に送るのは左の内容で、右の対応は送りません」）、見積もりの入力トークン数を出す。金額と料金の表は出さない（13.10）。
- プレビューと生成の API の応答の順は 4.1 の 1 のとおり（無効は 404、LLM 未設定は 503、匿名化が無効は 409）。

### 7.3 既定を有効にする時点

- PR D2 までは、既定は偽。PR E の生成の操作は、`available` が偽のときに出さない。PR G の一覧は 7.2 のとおり、保存済みの行があれば出す（既定が偽の間は、行は作られないので出ない）。
- PR F で既定を真にする。そのときに、利用者ガイドと変更履歴を書く（7.4）。
- 決定の「チャットのタブから参照」を、有効にした時点で満たすため、PR G は PR F より前に入れる（10 章）。

### 7.4 利用者ガイドと変更履歴（PR F で書く）

- 更新した時点から、外部の LLM に、インシデントの一部（2 章で送ると決めた欄）を送れるようになると書く。
- 既定で有効なため、外部の LLM を使う環境では、無効にする方法（設定の名前）を書く。
- 送らない項目（件名、要約、経過のメモの本文、イベントとログの本文、診断の出力、利用者が付けたルールの名前）を明記する。対象名、ホスト名、人名などは、元の名前の代わりに置き換えた記号で送ることを書く。
- 対象を絞るかを送る前に選べること、プレビューで送る内容と元の名前の対応、見積もりのトークン数を確かめられることを書く。
- 生成した文は保存され、インシデントの保持期間と同じに削除されることを書く。admin が 1 件ずつ削除できることを書く。
- 要約欄と経過に写せること、経過に写した行は「LLM の文（写し）」と表示されることを書く。
- 根拠の行は、紐付けを外すと「紐付けを外した行」になることを書く。
- プレビューは 15 分で期限が切れ、生成に使うと消えること（失敗したらプレビューからやり直す）を書く。
- プレビューのために、元の名前との対応表がサーバーに一時的に保存されることを書く。使われなかったプレビューも、期限が切れてからおおむね 1 分以内に削除される。ただし、アプリが止まっている間は削除されず、次に起動したときに削除される。
- `docs/userguide/incidents.md:62` の「チャットには渡りません」を、この機能に合わせて直す。

## 8. 失敗、時間切れ、上限、費用、記録

### 8.1 失敗と時間切れ

- LLM が未設定: 503（7.2）。
- 時間切れ、接続の失敗、応答の誤り: `services/llm/llm_user_errors.py` の判定（`_is_timeout_like`、10 行）を使い、利用者に分かる文で返す。文は保存しない。
- 検証で全部の文を捨てた場合: 「生成しませんでした」と返し、保存しない。
- 再試行は、サーバーでは行わない。画面では 4.2 の規則に従う。
- 時間切れの値は、チャットの LLM の実際の値を使う（1.7）。
- 混雑: プレビューはタイムラインの組み立てで集計の枠を取るため、空きが無ければ 503 を返す（1.5.1）。行数の上限を超えたら 422 を返す。生成はタイムラインを組み立て直さないので、集計の枠を取らない（4.0）。

### 8.2 長さの上限

- 入力は `llm_chat_max_input_tokens`（既定 32,000、`settings.py:890`）を上限にする。見積もりは、チャットの切り詰めと同じく tiktoken で行う（`services/chat/chat_llm_payload.py`）。上限を超えるときは、3.3 の区画のうち手掛かりと保存した結果を、件数の少ない側から切る。切ったことをプレビューに出す。
- 材料の件数の上限は 3.3。
- 出力は 6.1 のとおり、文ごと 300 字、12 文まで。

### 8.3 費用

- 課金の仕組みは確かめていない（14 章）。プロバイダの課金の上限は、この機能では作らない。
- 費用の目安として、見積もりのトークン数と、出力の字数を行に残す（5.1）。
- 画面には、見積もりの入力トークン数だけを出す。金額と料金の表は出さない（13.10）。

### 8.4 記録（監査）

- `commit_audit`（`api/diagnostics_audit.py`）は使わない（`diagnostics.` が付くため）。`auth/audit.py` の `audit()` を直接呼ぶ。
- イベント名: `incident.llm_text.generate`（成功。コミットの後）、`incident.llm_text.generate_failed`（失敗。一時保存の消費の後に失敗した場合も含む）、`incident.llm_text.delete`（削除。13.13）。
- 項目: 利用者名、ユーザー ID、IP、インシデント ID、種類、対象の範囲、プロバイダ、モデル、`input_sha256`、欄の区分ごとの件数、出力の文の数、失敗の種類。
- 送った本文と、生成した本文は記録しない。

## 9. テスト

### 9.1 送らない欄が出力に出ないこと（許可リストの網羅）

- 材料の型（2.2、2.3 の型）の全欄を、型から機械的に列挙する。入れ子の型、判別子つきの共用体（`detected_pattern_rows` の `Annotated[... , Field(discriminator="kind")]`）、`dict[str, int]`、文字列の配列、任意の値（`JsonValue`）の欄をすべてたどる。
- 欄の区分の表（2 章）に、列挙したすべての欄があることを確かめる。表に無い欄があればテストが落ちる。新しい欄の追加を見逃さないための仕組み。
- 送らない欄（区分 N）の全欄に、目印（例: `CANARY-NOTE-7f3a`）を入れた材料を作り、組み立てた送信用の構造と、その JSON に目印が無いことを確かめる。
- I の欄の原文が、送信用の構造の JSON に現れないこと（トークンだけが現れること）を確かめる。
- 名前を変えた vCenter の写しの古い名前が、トークンに置き換わること（2.6）。
- データストアの名前（`candidate_datastores`、`device_datastores`）と、NFS の接続先が送信用の構造に入らないこと（[storage-paths](2026-12-08-storage-paths.md) の 860 行目が、この PR でのテストを求めている）。
- `tests/test_storage_nfs_not_exported.py`（1.8）に、本書のモジュールを載せる。
  - PR B: 材料の組み立て（`services/llm/incident_llm_material.py`）は `services.llm` の下に置くので、`GUARDED` に入る。応答の型だけを import し、`group_relations` には届かない（1.8）。分類表に `device_datastores` の欄の名前を書く（N として挙げる）ため、`DEVICE_DATASTORES_ALLOWED` に理由を添えて足す。
  - PR D1・D2: タイムラインを組み立てて送るモジュール（`services/incident_llm_preview.py`、`services/incident_llm_generate.py`）は `GUARDED` のパッケージの外なので、`GUARDED` に足す。`build_incident_timeline_view` を呼ぶため `group_relations` に届く。`VETTED_READERS` の `group_relations` の入口に、理由（データストアの欄は許可リストで N にして送らない）を添えて足す。
  - どの PR でも、足した後にこのテストが通ること。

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
- LLM の呼び出しや検証が失敗した後、同じ `preview_id` は使えないこと。
- 同じ利用者・同じインシデントでプレビューを 2 回すると、一時保存の行が 1 つだけ残り、`preview_id` が新しいものになること。古い `preview_id` での生成は 409 になり、LLM を呼ばないこと。インシデントを削除すると、一時保存の行も消えること。
- 同じ利用者・同じインシデントのプレビューを並行に 2 つ送っても、一時保存の行が 1 つだけ残ること（SQLite と PostgreSQL の両方。PostgreSQL では、2 つのセッションを開き、先のセッションの upsert が終わってから後のセッションの upsert を始める。後の文は一意の索引で先のセッションの確定を待つので、待っている間に先のセッションをコミットし、そのあと後のセッションの完了とコミットを待つ）。残った行の `preview_id` は、どちらかの応答の値と一致し、もう一方の値での生成は 409 になること。
- 違う利用者、または違うインシデントのプレビューは、互いに置き換えないこと。
- 期限切れの行の物理的な削除（5.1.1）:
  - `purge_llm_previews` のジョブが、期限切れの行を消し、期限内の行を残すこと。
  - `setup_scheduler` が、このジョブを 60 秒の間隔で、`purge_retention` とは別に登録すること。
  - スケジューラを動かさない状態（`scheduler_enabled` が偽）で、ほかの利用者の期限切れの行が、プレビューの作成で消えること。生成（成功と 409 の両方）でも消えること。
  - 上のどれかの後に、期限切れの行の `reverse_map` の原文が DB に残っていないこと。
- LLM の呼び出しの間、データベースの書き込みを止めないこと。呼び出しの間に別の書き込み（インシデントの編集）を走らせ、成功することを確かめる。
- LLM の呼び出しの間、認証の依存関係のセッションを含め、トランザクションの途中の接続を持たないこと（PostgreSQL で、呼び出しの間に `pg_stat_activity` に `idle in transaction` の接続が無いことを確かめる）。
- 呼び出しの間にインシデントを削除すると、404 を返し、何も保存されないこと（SQLite と PostgreSQL の両方）。
- 生成は `updated_at` と `revision` を変えないこと。

### 9.4.1 期間、vCenter、対象の範囲

- 期間が 90 日を超えるインシデントで、プレビューが終わりから 90 日に切り、そのことと切る前の期間を応答に含めること。
- `target_scope` が `all` のとき、2 つの vCenter にまたがる写しで、vCenter ごとに組み立て、区画が分かれること。4 つ以上なら、写しの多い 3 つを選び、残りを応答に含めること。
- `target_scope` が `linked` のとき、写しの対象ごとに `entity_moid` を指定して組み立てること。対象が 6 つ以上なら写しの多い 5 つを選び、残りを応答に含めること。moid の無い写しとログの写しの数を応答に含めること。対象の組が無ければ 409 になること。
- `target_scope` を省くと `all` になること。`linked` のプレビューで作った一時保存から生成した行の `target_scope` が `linked` であること。
- イベントの行が保持期間を過ぎた期間で、写しと保存した結果だけで作ることを応答に含めること。
- 紐付けたスナップショットの結果のうち、新しい 3 件の `highlights` だけが材料に入ること。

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
- 調査資料の出力で、`llm` の行が「LLM の文（写し）」と出ること。
- 生成した文を削除しても、写した経過の行が残ること。

### 9.6 画面

- 生成は `apiPost`、プレビューは `apiQuery` で呼ぶこと。
- 送信中の二重送信が止まること。
- 画面の時間切れが、`GET /config` の `incident_llm_summary_timeout_seconds` に 60 秒を足した値であること。
- 対象の範囲の既定が「絞らない」であること。切り替えるとプレビューを作り直し、古いプレビューで生成できないこと。
- プレビューで、期間を 90 日で切ったこと、選ばなかった vCenter と対象、写しだけで作ることが表示されること（3.2）。
- 送る内容と、元の名前との対応表が分けて表示され、対応表が送信の要求に含まれないこと（13.12）。
- 見積もりのトークン数が表示され、金額が表示されないこと（13.10）。
- 生成が `preview_expired` の 409 になったとき、プレビューを捨て、やり直しの案内を出すこと。
- 通信が切れたとき、同じ画面から再送させないこと。一覧を読み直す案内が出ること。
- 応答が Markdown のリンクや HTML を含んでも、そのまま描画されないこと。
- `GET /config` のキーが無いとき、操作が出ないこと。
- 「写す」は入力欄に入るだけで、保存の API を呼ばないこと。経過へ写した文を保存すると、要求に `llm_text_id` が入ること。経過の一覧で `llm` の行に「LLM の文（写し）」が出ること。

### 9.7 PostgreSQL

- 新しい表、外部キーの連鎖の削除、ロック、`ON CONFLICT` のテストは、PostgreSQL でも流す。CI で流れることを確かめる（`docs/development/backend-internals.md:108`）。

## 10. PR の分け方

1 つの PR は、コードとテストで 1,000 行ほどまでにする。行数は文書を除いた目安である。

| PR | 内容 | 主に触るファイル | マイグレーション | 目安の行数 | 主なテスト |
|---|---|---|---|---|---|
| B | 許可リストの材料（2.2、2.3 の表を定数で持つ）、I の区分の追加、vCenter の古い名前、既存のチャットのゴールデン | 新規 `services/llm/incident_llm_material.py`（材料の組み立てと分類表）、`tests/services/llm/test_incident_llm_material.py`、`tests/services/llm/test_chat_anonymization_golden.py`、`tests/test_storage_nfs_not_exported.py`（`DEVICE_DATASTORES_ALLOWED` に足す。9.1） | なし | 650〜800 | 9.1、9.2 |
| C | 2 つの表（5.1、5.1.1）、保存・一覧・削除の API、権限、上限、インシデントの削除との連動、期限切れの一時保存の削除（60 秒ごとのジョブ）、チャットのタブ用の一覧 API、削除の監査 | `db/models.py`、新規 `alembic/versions/<rev>_add_incident_llm_texts.py`、新規 `api/routes/incident_llm_texts.py`、新規 `api/schemas/incident_llm_texts.py`、新規 `services/incident_llm_texts.py`、`jobs/scheduler.py`、`main.py`（ルーターの登録）、テスト（`tests/test_incident_llm_texts_api.py`、`tests/test_incident_llm_previews_purge.py`。ジョブの登録は既存の `tests/test_scheduler_*.py` にならう） | **あり**（2 つの表。親は着手のときの先頭。5.4） | 650〜800 | 9.5 の権限と削除、連鎖の削除、9.4 の期限切れの物理的な削除、PostgreSQL |
| D1 | プレビュー: 期間・vCenter・対象の規則（3.2。`target_scope`）、材料の組み立て（3.3。スナップショットの結果を含む）、トークン化、見積もり、一時保存の upsert、設定 `incident_llm_summary_enabled`（既定は偽）、`GET /config` の 3 つのキー | `settings.py`、`api/routes/config.py`、`api/schemas/config.py`、`api/routes/incident_llm_texts.py`、新規 `services/incident_llm_preview.py`、`services/llm/incident_llm_material.py`、`tests/test_storage_nfs_not_exported.py`（`GUARDED` と `VETTED_READERS` に足す。9.1）、テスト | なし | 800〜950 | 9.4 の一時保存と並行の upsert、9.4.1、9.5 の設定 |
| D2 | 生成: 一時保存の消費、LLM の呼び出し（トランザクションの外）、検証、逆変換、保存、モック、監査、`RunKind`、copilot_cli の整形 | `api/routes/incident_llm_texts.py`、新規 `services/incident_llm_generate.py`、新規 `services/llm/incident_llm_prompt.py`、`services/llm/llm_tracing.py`、`mocks/mock_llm.py`、`tests/test_storage_nfs_not_exported.py`（`GUARDED` に足す。9.1）、テスト | なし | 750〜900 | 9.3、9.4 の消費・トランザクション・ロック、8 章の失敗 |
| E | 画面（タイムライン）: インシデントの選択、対象の範囲の切り替え、プレビュー（送る内容・対応表・トークン数。プレビューの部品の汎用化）、生成、結果と根拠のリンク | `frontend/src/panels/timeline/TimelinePanel.tsx`、新規 `frontend/src/panels/timeline/TimelineLlmSummary.tsx`、`frontend/src/panels/chat/ChatPromptPreviewModal.tsx`（汎用化）、新規 `frontend/src/api/incidentLlmTexts.ts` とスキーマ、`frontend/src/hooks/useAppConfig.ts`、テスト | なし | 800〜950 | 9.6 |
| G | 画面（チャットのタブ）: 保存した文の一覧（`useListLoad` と `ListState`）。機能の有効に関係なく、保存済みの行があれば出す | `frontend/src/panels/chat/ChatPanel.tsx`、新規 `frontend/src/panels/chat/SavedLlmTexts.tsx`、テスト | なし | 350〜450 | 一覧の読み込み、機能が無効・LLM 未設定のときも一覧が出ること |
| F | 画面（インシデント）: 保存した文の表示と削除、要約欄と経過への写す操作、経過の `kind="llm"`（5.5）、既定を真にする、利用者ガイド、変更履歴 | `frontend/src/panels/incidents/IncidentDetails.tsx`、`frontend/src/api/incidents.ts`、`frontend/src/api/schemas/incidents.ts`、`api/routes/incidents.py`、`api/schemas/incidents.py`、`services/incident_export.py`、`settings.py`（既定）、`docs/userguide/incidents.md`・`timeline.md`・`chat.md`、`frontend/src/help/tabHelpContent.ts`、`CHANGELOG.md`、テスト | なし（`kind` に検査制約が無い。5.4） | 650〜800 | 9.5.1、9.6 の写す、既定の切り替え |

- 順序は B → C → D1 → D2 → E → G → F。G を F より前に入れる。F で既定を有効にした時点で、チャットのタブからの参照が使えるようにするため。
- 改訂 5 の D は、13.8 の切り替えとスナップショットの結果を足すと 1,000 行を超える見込みのため、D1（プレビュー）と D2（生成）に分けた。D1 だけでは生成できないが、プレビューの API は既定が偽の設定の下で単独で動き、テストが通る。
- 各 PR は単独でマージでき、テストが通る状態にする。
- PR D2 までは、機能は画面に出ない（API のみ、既定は偽）。
- 行数が目安を大きく超えそうなら、その PR の着手の前に分け方を報告する。

## 11. 範囲外

- LLM がデータベースを検索する機能（Issue #557 と Issue #579 の「登録しなかったもの」）。
- 原因の自動の推定の断定。生成した文は、順位と根拠を示すだけ。
- 影響範囲と原因 VM の応答を材料に入れること（2.4。Issue #578 の後に決める）。
- 状態の表、対応の表、イベントの引数を材料に入れること（2.5。15 章の判断の後）。
- 警報の手掛かりを材料に入れること（3.2）。
- 画像の匿名化（チャットと同じく対象外）。
- 報告書の書き出し（Markdown 以外の形式）。
- 生成の回数の上限、費用の上限を課金として管理する仕組み。
- プロバイダの規約と保存期間の確認（14 章）。

## 12. 設計の要約

- 保存する文は、匿名化を戻した後の文を保存する。対応表は生成した文の表に保存しない。対応表を DB に置くのは、プレビューの一時保存（5.1.1）の間だけ。有効期限は 15 分で、消費すると消える。使われなかった行も、専用のジョブと要求のたびの削除で、期限から 1 分以内に物理的に消す。
- 送る欄は、許可リストで決める（2 章）。値の全体が名前か ID の欄は置き換えて送り、自由記述は送らない。JSON 全体には匿名化をかけない。
- 対象を絞るかは、送る前に利用者が選ぶ。既定は絞らない（3.2）。
- プレビューで組んだ送信用の構造を一時保存し、生成ではそれをそのまま送る（4.0）。材料は組み直さない。
- LLM の呼び出しは、短いセッションでの一時保存の消費と、書き込みの短いセッションの間で行う。認証の依存関係のセッションも先に確定させ、トランザクションとロックを持たない（4.2）。
- 生成は `updated_at` と `revision` を変えない（4.2）。
- 経過へ写した行は `kind="llm"` で保存し、サーバーが印を付ける（5.5）。

## 13. 利用者の決定

13.1〜13.13 は、2026-12-08 に利用者がすべて決めた（PR #597 で記録）。改訂 6 で、決定を本文に反映した。下の表の「本文」の列が反映した先である。採らなかった選択肢は、短くまとめた。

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

## 14. 確かめたこと、確かめられなかったこと

### 確かめたこと（main 5106c544 のコードを読んだ範囲）

- 匿名化の仕組み（`llm_anonymization.py` の 17〜23、40〜43、57〜73、112〜120、156〜165、181〜252、289〜333 行）。`token_for` が任意の区分を受けること。
- 送る材料の型（`api/schemas/incident_timeline_view.py` の 132〜599 行）と、`IncidentTimelineConfigDiff`（`api/schemas/inventory.py:160-176`）。改訂 5 の後に増えた欄（Issue #573 のまとまりと共通の対象の鍵、`entity_match`、`member_count`、構成変更の行の件数、警報の手掛かりの配下の欄）。
- 手掛かりの `title` と `detail` の出どころ（`services/incident_timeline_view.py`）:

  | 種類 | `title` | `detail` |
  |---|---|---|
  | イベント | 種別（`:1948`） | 本文（`:1993-2010`） |
  | 通知 | ルール名と状態（`alert_title`、`:480-489`、`:2190`） | 対象名か moid、障害パターンの題と説明、共通の対象の表記、イベント種別を組み合わせた文（`:2142-2185`） |
  | メトリクス | 指標の名前（組み込みに無いキーはキーそのもの）としきい値（`:515-517`、`:2481`） | ピーク、サンプル数、続きの注記（`:520-532`、`:2482`） |
  | ログ | ホスト名とログの種類（`:2605`） | ログの本文を切ったもの（`:2617-2640`） |

- `highlights.omitted_patterns` は、行数の上限で省いた組み込みの障害パターンの `pattern.id`（`services/event_patterns/query.py:105-123`）。組み込みの障害パターンの題と説明は、8 件すべて文字列の定数（`definitions.py:50-`）。
- 影響範囲と原因 VM の応答の形（`api/schemas/inventory.py:22-89`、`:134-157`）。
- 状態、マウント、パス、期限の応答の形（`api/schemas/inventory.py:304-599`）と、それらを LLM の経路が読まないことを確かめるテスト（`tests/test_storage_nfs_not_exported.py`）。
- インシデントの写しの型（`db/models.py:1160-1373`）、ログの写し（`services/incidents.py:344-363`）、共通の対象の鍵の通知の写し（`:366-403`）、書き込みのロック（`services/incidents.py:260-270`、`routes/incidents.py:124-142`）。
- 経過の種類と自動の記録（`api/schemas/incidents.py:16`、`services/incidents.py:277-306`、`:501-522`、`services/diagnostics/runs.py:420-429`）、経過の追加と削除（`routes/incidents.py:281-314`）、`kind` の列に検査制約が無いこと（`alembic/versions/c2d3e4f5a6b7_add_incident_records.py:47-59`）。
- 診断の引数の型（`services/diagnostics/catalog.py:14-19`、`:70-76`）。
- 紐付けたスナップショットの `result_payload` がタイムラインの応答であること（`db/models.py:1175-1178`）。自動のスナップショットの `operator_note` と `trigger_evidence` の中身（`services/incident_timeline_snapshot.py:85-106`）。
- 画面のアンカー（`TimelineItemList.tsx:41-43`、`:120`、`TimelinePanel.tsx:841-850`、`IncidentDetails.tsx:279`、`:296`、`:315`）。
- 監査の関数（`auth/audit.py:22`、`api/diagnostics_audit.py:10-19`）。
- 設定（`settings.py:11`、`:54-55`、`:119-128`、`:162-166`、`:261-266`、`:522-527`、`:883`、`:889-890`、`:913`）と、`GET /config`（`api/routes/config.py:25-39`）。
- 認証の依存関係のセッション（`api/auth_deps.py:89-95`、`api/deps.py:20-37`）、`session_scope`（`db/session.py:130-150`）、SQLite のエンジンの設定（`db/session.py:29-37`）。
- タイムラインの要求の制約（`api/schemas/incident_timeline_view.py:31-46`、`:49-105`、`:522-536`）、ログの対象の絞り込み（`services/incident_timeline_view.py:2516-2531`）、組み立ての関数と集計の枠（`:859-920`）。
- 時間切れの解決（`services/llm/llm_profile.py:103-107`）。
- 定期のジョブの登録（`jobs/scheduler.py:108-112`、`:411-`、保持期間の削除は `:521-528`）と、`scheduler_enabled` が偽ならスケジューラを起動しないこと（`main.py:216-217`）。
- フロントの規則（`docs/development/frontend.md:172`、`:183-200`）と、チャットのタブの表示（`App.tsx:127`）、経過の種類の読み方（`frontend/src/api/schemas/incidents.ts:81`、`IncidentDetails.tsx:26`）。
- 既存の匿名化のテスト（`tests/services/llm/test_llm_anonymization.py`、22 件）と、チャットのプレビューのテスト（`tests/test_chat_preview_api.py`）が存在すること。マイグレーションの先頭が `a573a1b2c3d4` であること。
- 検証の 4 つの経路、ロックの形、生成の流れ、経過の印は、コードの形から導いた設計であり、実装はしていない。

### 確かめられなかったこと

- 手掛かりと写しの実際の値（モックのデータで組み立ての関数の出力を書き出して確かめる）。PR B の最初に行う。
- 構成変更の `old_value`、`new_value` の実際の値の例（`diffs` は送らないので、設計は値に依らない）。
- SQLite の既定のジャーナルモードで、開いたままの認証のセッションが書き込みを止めるかの実測（4.2 では、先に確定させるので影響しない設計にしている）。
- 構造化出力（JSON モードなど）を、`openai_compatible` の各つなぐ先と Gemini が使えるかどうか。
- copilot_cli のセッションが、ツールの許可をどう扱うか。
- `target_scope` が `linked` で、対象を 5 つ順に組み立てたときの所要時間（実データでの計測）。
- 対象の範囲ごとの、見積もりのトークン数の実際の大きさ。
- リバースプロキシの時間切れの値。
- プラグインが宣言するイベントの種別（`event_type`）の実際の値（2.1 で P にした）。
- 外部の LLM の規約（送った内容の保存、学習への利用）と、課金の仕組み。
- 画面の確認（ブラウザでの表示）は行っていない。

## 15. 決定と両立しない点

Issue #555 の方針「匿名化の仕組みで対応できるものは渡す。対応できないものは渡さない。例外なし」と、他の計画書の決定が両立しない点がある。本書は、どれも **送らない側で暫定に決め**、本文に「暫定」と書いた。利用者が決めたら、本書と該当の計画書を直す。

1. **検知のまとまりのデータストア（`candidate_datastores`、`device_datastores`）。** データストアの名前と moid は、値の全体を置き換えられる（I）。一方、Issue #573 の PR G の調整役の決定（2026-12-10、[detection-grouping](2026-12-09-detection-grouping.md) の 6 章の PR G の項の 1）は、データストア名を画面にだけ出し、LLM への入力に入れないとしている。型の説明にも「LLM には渡さない」とある（`api/schemas/incident_timeline_view.py:320-325`）。この決定は PR G で足した `device_datastores` について書かれており、B2 の `candidate_datastores` に及ぶかは書かれていない（調査資料の出力では、`candidate_datastores` は残すと利用者が 2026-12-10 に決めた）。本書は両方を送らない。
2. **ストレージのマウント、LUN、パス、NFS の接続先（Issue #562）。** [storage-paths](2026-12-08-storage-paths.md) は、マウントの状態と変化、LUN のグループと変化、照会の結果を LLM に渡さないとし（455、465、517 行目）、NFS の接続先は N3 の決定で渡さないとしている（805 行目）。データストア名とホスト名、デバイス ID、状態の値は匿名化で対応できる。パスの名前（IQN・WWN を含む形）と NFS の輸出のパスは対応できない。本書の v1 は、どれも材料に入れない（材料の元に無い）。
3. **VM とホストの状態、センサー、時刻と NTP、証明書とライセンス（Issue #564・#561・#565）。** [entity-state](2026-12-08-entity-state.md) は、状態の値を LLM に渡さないとし（640 行目）、NTP サーバーの名前も渡さないとしている（463 行目）。状態の値は P、名前は I で対応できる。本書の v1 は材料に入れない（材料の元に無い）。
4. **材料の元を、タイムラインの応答とインシデントの写しに限ること。** 影響範囲、原因 VM、状態の表、対応の表、イベントの引数（引数そのものは N）は、匿名化で対応できる欄を持つが、v1 では読まない（2.4、2.5）。Issue #555 の方針を「材料の元に有る情報に当てる」と読むか、「元を広げても渡す」と読むかで、v1 の範囲が変わる。本書は前者で書いた。
