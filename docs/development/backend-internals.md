# バックエンド内部実装ガイド（API層中心）

本書は [`docs/development/backend.md`](backend.md) の補完として、**開発者がAPI改修に入るための内部地図**を提供する。第1版は **API層**（`api/routes` / `api/deps` / `api/schemas`）を中心に、責務・依存方向・典型フロー・変更時の注意点を整理する。

## 1. アプリ起動とHTTPレイヤの骨格（最小）

実装の起点は [`src/vcenter_event_assistant/main.py`](../../src/vcenter_event_assistant/main.py) の `create_app()` である。

- **lifespan**: DB初期化（`init_db()`）→（設定により）スケジューラ起動
- **CORS**: `CORS_ORIGINS`（カンマ区切り）
- **APIキャッシュ抑止**: `/api` 配下のレスポンスに `Cache-Control: no-store` を付与するミドルウェア
- **ルーティング**:
  - `GET /health` は `health_router` として直下登録
  - 業務APIは `APIRouter(prefix="/api")` に束ね、各ドメインルーターを `include_router` する
- **静的配信**: `frontend/dist` が存在する場合のみ（本番相当の単一オリジン配信）

## 2. API層（中心）

### 2.1 ルーティングの見方（ファイルとURLの対応）

ルート実体は `src/vcenter_event_assistant/api/routes/` に置かれ、`main.py` で `prefix="/api"` の配下に取り込まれる。

現状のルーターモジュール（ファイル名）:

- `config.py` → `/api/config`
- `event_score_rules.py` → `/api/event-score-rules`
- `event_type_guides.py` → `/api/event-type-guides`
- `vcenters.py` → `/api/vcenters`
- `events.py` → `/api/events`
- `metrics.py` → `/api/metrics`
- `dashboard.py` → `/api/dashboard`
- `digests.py` → `/api/digests`
- `chat.py` → `/api/chat`
- `alerts.py` → `/api/alerts`
- `ingest.py` → `/api/ingest`
- `health.py` → `/health`（`/api` 外）

各ルーターは通常 `APIRouter(prefix="/<domain>")` を持ち、メソッド関数がエンドポイントとなる。

### 2.2 典型リクエストフロー（同期I/Oを含む場合あり）

多くのAPIは次の流れになる。

1. FastAPI がルート関数を呼ぶ
2. `Depends(get_session)` で DB セッションが注入される
3. ルートは `services/*` の関数を呼び、DB操作や外部処理を行う
4. レスポンスは `api/schemas` の Pydantic モデルで返す

vCenter 取得など **ブロッキング処理**は `services/ingestion.py` のように `asyncio.to_thread(...)` でスレッドへ逃がす実装が典型である。

### 2.3 DBセッション境界（最重要）

[`src/vcenter_event_assistant/api/deps.py`](../../src/vcenter_event_assistant/api/deps.py) の `get_session()` は次の契約を持つ。

- ルート処理が正常終了したら **`commit()` する**
- 例外時は **`rollback()` して再送出**する

運用上の含意:

- ルート内で明示 `commit()` を多用しない方が安全（二重commitや意図しない分割トランザクションを避ける）
- 「検証より前に `commit()` が必要」など例外がある（例: `digests.py` の手動生成）。その場合は **理由がコードコメントで説明**されているため、変更時は必ず読む

### 2.4 `api/schemas`（公開契約）

`src/vcenter_event_assistant/api/schemas/` は **APIの入出力契約（Pydantic）**の置き場である。

- `__init__.py` は再exportを担い、既存import互換を維持する（例: `from .legacy import *`、`from .chat import *`）
- `base.py` は共通の基底設定（エイリアス等）を置く場所として使う
- 大きな変更は `legacy.py` と分割モジュールのバランスに影響するため、**フィールド追加は後方互換**を意識する

### 2.5 代表的な責務分割（読み始めの最短経路）

次は「ルートが薄く、サービスに集約される」読み方がしやすい。

- **イベント一覧/集計**: `api/routes/events.py` → `services/event_repository.py` / `services/event_type_guide_attach.py`
- **チャット**: `api/routes/chat.py` → `services/digest_context.py` / `services/chat_llm.py`（LLM実行）
- **ダイジェスト実行**: `api/routes/digests.py` → `services/digest_run.py`（生成と `DigestRecord` 永続化）

## 3. 変更時チェックリスト（API層）

- **URL/クエリ互換性**: 既存クライアントが依存しているクエリ名（例: `from` / `to` の alias）を壊さない
- **レスポンス互換性**: `api/schemas` のフィールド追加/削除はフロントとテストへ波及する
- **トランザクション境界**: `get_session()` の前提と矛盾する `commit()` を増やしていないか
- **テスト**: `tests/test_*_api.py` を起点に、最低限の回帰を追加する

### 実装とレビューで確かめること

案 2b（PR #395・#396・#401・#402）、案 1 の収集を直した PR #399、収集の失敗の案内の PR #400 で、レビューを通り抜けたり何度も指摘されたりした点をまとめる。実装の依頼とレビューの依頼では、この節を指す。画面の側は [`frontend.md`](frontend.md) の同じ名前の節を見る。

- **vCenter への要求:**
  - 偽の PropertyCollector を使うテストは、pyVmomi が要求を XML に組み立てる処理を通らない。新しい要求を足したら、`pyVmomi.SoapAdapter.Serialize` で直列化するテストを書く。PropertySpec は `collectors/property_specs.py` の `property_spec()` だけで作る（`tests/collectors/test_property_specs.py` が確かめる）。偽の collector に渡した要求は、`tests/collectors/conftest.py` の `serialize_retrieve_call` で FilterSpec ごと直列化する（`propSet` などほかの配列も、タプルだと同じく失敗する）。
  - vcsim で読めるプロパティのパスが、実機では `InvalidProperty` で拒まれることがある（案 2b の `configurationEx.dasConfig`）。新しいパスは、読み取り専用の確認の道具で実機を確かめてからマージする。
  - 合成した `EventEx` を収集から API まで通すときは、[vcsim へのイベント投稿](#vcsim-へのイベント投稿)を参照する。
  - 性能カウンタを足したら、[性能カウンタの落とし穴](collector-plugin-authoring.md#性能カウンタの落とし穴)の表と照らす。メモリ使用率は逼迫を表さず、`disk.*` は NFS を含まない（案 4 で実機の確認まで気づかなかった）。
- **上限と切れ目:**
  - 件数の上限で切るとき、まとめた単位（カード、chain）が複数の対象や vCenter を持つ場合を確かめる。対で出す行（装置の入れ替わりの「減った」と「増えた」）は、並びに対象を含め、対ごとに隣り合わせる。
  - 文字列の並びは、DB の照合順序に頼らない（PostgreSQL は `COLLATE "C"`、SQLite は `BINARY`）。NULL の位置（`nulls_first`・`nulls_last`）も明示する。SQLite と PostgreSQL で、上限に入る行が変わらないようにする。
- **時間帯で区切った集計:** 案 6（PR #438）では、レビューの後に Codex が時間帯の端の指摘を続けて出した。
  - 時間帯の始まりは `DIGEST_DISPLAY_TIMEZONE` の正時で、UTC の正時とは限らない（30 分・45 分ずれる地域がある）。`services/baseline/hours.py` の `hour_starts` を使い、UTC で丸めない。
  - 夏時間で 2 回ある時刻と存在しない時刻を、すべての経路で同じに扱う。1 行ずつ Python で対応を付ける経路と、SQL の範囲の条件でまとめて足す経路の両方を見る（範囲には、対応しない時間帯が入ることがある）。
  - 上限（系列の数など）は、値を読む前に件数だけを数えて確かめる。読んだ後に確かめても、読む量は減らない。
  - 期間が長いとき、比べる過去が今の期間と重ならないかを見る。
- **記録を始める時点と時計:** Issue #443（PR #446・#447）では、計画のレビューを通り抜け、実装後のレビューで次の 3 つが見つかった。
  - 新しい記録が展開の時刻から始まるとき、すでに動いている環境が展開から数週の間どう判定されるかを確かめる。「記録の始まりが遅いもの」を「後から足したもの」とみなすと、前から動いていて記録だけを今始めたもの（カーソルのある組み込みのコレクタ）まで外れる。PR C では、組み込みの種別が数週間判定されなくなるところだった。
  - vCenter の時刻（イベントの時刻）とアプリの時刻（取得の時刻、`now`）を混ぜて比べるときは、vCenter の時計が進んでいる場合と遅れている場合の両方を考える。PR B では、進んでいると範囲が取り込みのたびに途切れた。
  - 生データ（既定 7 日）に頼る判定は、生データより古い期間を見ると効かなくなる。集計の保持（既定 58 日）の中で過去の期間を開いた場合を確かめる。
  - 検知のクラスタのまとまり（Issue #573 の PR B2）は、検知の時刻（vCenter の時計）と、観測・`valid_from`（アプリの時計）を混ぜて比べている。数分のずれで `stale` と `ok` が入れ替わりうる（影響範囲も同じ）。
- **PostgreSQL での確認:** ロック、`ON CONFLICT`、相関サブクエリ、移行を足したら、PostgreSQL でも流し、そのテストが CI で流れることを確かめる。手元での流し方と CI への載せ方は [development.md の「PostgreSQL のテスト」](development.md) を見る（`scripts/ci_postgres_local.py` が CI の手順をそのまま流す）。
- **保存済みの結果の互換:** 応答の項目を足したら、保存済みのスナップショットの JSON（足した項目のキー自体が無い形）を、バックエンドの `model_validate` と画面の zod の両方で読めることをテストする。明示した `null` だけでは、キーが無い形を確かめたことにならない。
- **画面が前提にする記録の文字列:** 収集の失敗の型や、ワーカーの文言を足したら、`tests/test_collection_error_records.py` の一覧を書き直し、画面の案内（`frontend/src/utils/collectionErrorMessage.ts`）も足す。一覧に無い型（代表の例外は同じテストの `_REPRESENTATIVE_ERRORS`）は、照合されない。
- **文書の Issue 番号:** CHANGELOG や計画書に書く Issue・PR の番号が、その変更に実際に関係するかを確かめる。作業ディレクトリやブランチの名前にある番号は、関係が無いことがある。

#### vcsim へのイベント投稿

1. ローカルで `TZ=UTC vcsim -l 127.0.0.1:0` を起動し、表示された `GOVC_URL` のポートとテスト用資格情報で pyVmomi のセッションを開く。このシミュレーターと一時 DB を使う。UTC で起動すると、SQLite に保存した時刻と API の検索範囲を合わせやすい。
2. インベントリから `vim.HostSystem` を 1 台取り、`EventEx` に `eventTypeId`、タイムゾーン付きの `createdTime`、`userName`、`objectId=host._moId`、`objectType=vim.HostSystem`、`host=vim.event.HostEventArgument(host=host)` を指定する。vcsim のアラーム処理は `objectId` と `objectType` の組で対象を探す。vcsim 0.52.0 では `objectType` を省くとアラーム処理がパニックを起こすため、型の無い `objectId` は合成データで確かめる。[イベントパターンの API テスト](../../tests/test_event_patterns_api.py)
3. PDL の例では、同じホストに対し、5 分以内に 2 種別を各形式で 1 件ずつ `PostEvent(event, None)` で投稿する。一方の形式では `fullFormattedMessage` に `Device naa.123 has been removed or is permanently inaccessible` を設定する。もう一方では本文を空にして `arguments` に `vmodl.KeyAnyValue(key="device", value="eui.456")` を入れる。収集では前者の本文と後者の pyVmomi の `str(e)` が保存される。4 件がデバイス別に 2 件ずつまとまることを確かめる。引数は `events.arguments` にも保存されるが、検知が優先して読むのはカタログの書式に合わせたキー `1` だけである（`device_ids.STORAGE_DEVICE_ARGUMENT_KEYS`）。キー `device` の例は本文（`str(e)`）からの取り出しを確かめる。引数からの取り出しを確かめるときは、キー `1` に入れる。[PDL の検証計画](../plans/2026-11-27-pdl-pattern.md#5-pr-の分け方)
4. 接続済みのセッションを [`fetch_events_from_connection_blocking(si, since=...)`](../../src/vcenter_event_assistant/collectors/events.py) に渡す。pytest では、テストモジュール内で [共通の `_mock_vcenter_host_dns`](../../tests/conftest.py) を何もしない fixture で上書きすれば、シミュレーターへの接続に通常のリゾルバーを使える。
5. 一時 DB に `VCenter` を作り、収集した辞書を `EventInput` に変換して [`persist_events`](../../src/vcenter_event_assistant/services/ingestion.py) で保存する。保存された時刻を基に `POST /api/incident-timeline/view` の期間を指定する。タイムラインの終了時刻は秒単位に切り捨てられるので、最後の保存時刻より後の秒を指定する。

### VM とホストの状態の表と保存の規則

Issue #564 の状態の記録は、構成の記録（`inventory_config_states`・`inventory_config_diffs`）とは別の表に書く。理由と規則の正本は [計画書](../plans/2026-12-08-entity-state.md) の 2.1・3 章・4 章である。

- **表:** 今の値は `inventory_entity_states`（`(vcenter_id, moid, key, element)` で一意。要素の無いキーは `element` が空文字で、NULL にしない）。変化は `inventory_entity_state_changes`（`kind` は `change`・`reboot`・`removed`・`summary`。`occurred_at` はホストの時計の時刻で、`changed_after`・`observed_at` はアプリの時計）。収集の状態は `inventory_sync_states` の `state_*` の列で、VM とホストのジョブ専用である。ほかの状態のジョブ（Issue #562 など）は自分の収集の状態の表を持つ。
- **保存の関数:** `services/entity_state.py` の `apply_entity_states` が、渡された規則（`StateKeyRule`）のキーの集合だけを対象にする。再設定、要素の消去、対象の消去のどれも、集合の外のキーの行には触れない。`persist_entity_states` は VM とホストのジョブのキー（`ENTITY_STATE_RULES`。Issue #561 で 12 キー）で呼び、成功を `state_*` に記録する。失敗は `services/inventory.py` の `record_entity_state_failure` が `state_last_failure_at`・`state_last_error` だけに書く（`state_last_started_at` は成功のときだけ書く）。
- **観測の渡し方:** 要素を持たないキー（`StateKeyRule.elements` が偽）は、対象の種類（`entity_types`）に当てはまるものをすべて、値（`values`）・持ち越し（`carry_over`）・消去（`cleared`）のちょうど 1 つで渡す。どれにも無い、2 つに入っている、規則に無いキーがある、のどれかなら `ValueError` にして、行を黙って消さない。意図して行を消すとき（`host.connection` を読めなかったなど）は `cleared` に入れる。
- **呼び出し元（PR D）への条件:**
  - 切断中の対象も `entities` に入れ、`host.connection` 以外の全キーを `carry_over` にする。`entities` から外した対象は、見えなくなったものとして行がすべて消える（構成の記録と同じ）。
  - 読み取りが 0 件の観測や途中で失敗した観測を、成功として渡さない。
  - 関係の保存とは別の `session_scope` で、vCenter ごとのロックの内側で呼ぶ。同じセッションで呼ぶと、状態の保存の失敗が関係の保存まで巻き戻す。
- **変化の規則:** 新しく作られた行は変化を作らない。持ち越しのキーは値も `verified_at` も動かさない。対象が見えていて要素が消えたら行を消し、履歴に残すキーでは `removed` を作る。対象そのものが消えたら行だけを消す。`host.boot` は 60 秒未満の差を変化にせず、60 秒以上進んだら `reboot`、戻ったら値だけを入れ替えて警告する。許容差の内側では値を更新しないため、小さなずれが積もって、保存済みの値との差が 60 秒に達した回に `reboot` になる。
- **値の大きさ:** キーごとの上限（既定 1,024 バイト）を超えた今の値は、切り詰めずに要約へ置き換え、`truncated` を真にする。既定の要約は大きさ・元の値のハッシュの先頭 16 文字・値が持っていた `element` を残す。`value_hash` は要約の前の値から作る（`collectors/config_values.py` の `value_hash`）。変化の行の `old_value`・`new_value` だけを 1,024 文字で切る。要素が 512 文字を超えたら SHA-256 の先頭 32 文字にし、元の要素は値の `element` に入れる。
- **保持期間:** 変化の行は `INVENTORY_STATE_RETENTION_DAYS` で `purge_old_inventory` が消す。今の値は時刻では消さない。再設定（`state_instance_uuid` の変化）も今の値だけを消し、変化の行は残す。
- **読み取りと正規化（PR D）:** `collectors/entity_state.py` の `read_entity_states` が、`ENTITY_STATE_PATHS` を `read_overview`（`collectors/inventory_config.py`）で 1 回の要求として読み、純粋な関数 `normalize_entity_states` で `EntityStateObservation` にする。締め切りは 2 つ受け取る。取り分（`share_deadline`）は `read_overview` がページの前に確かめ、過ぎていたら `EntityStateReadTimeout` を送出する（途中までの観測は成功にしない。`read_overview` の `timeout_error` で型を替える。失敗の文言は型で選ぶため）。読み終えた後は全体の締め切り（`deadline`、構成と同じ）だけを確かめ、過ぎていたら同じく送出する。取り分を超えて全体の締め切りの内に読み終えた結果は返し、`warnings` に「状態の読み取りに N 秒かかりました（取り分は M 秒）。」を足す。正規化は `row.missing` を先に見て、propSet に無い・missingSet・None を計画書 3.3 の表のとおりに分ける。
  - 接続していない VM は 4 キーとも、接続していないホストは `host.boot`・`host.maintenance` を `carry_over` にする。`host.connection` は読めた値を記録し、読めなければ `cleared` に入れて `warnings` に警告を足す。
  - `vm.heartbeat` は `{"status": <str|null>, "reason": <null|"not_reported"|"powered_off">}`、`vm.tools` は `{"running": <str|null>, "version": <str|null>, "reason": …}` で、`reason` のキーは常に入れる。電源が入っていて（`suspended` を含む）値が propSet に無いか None の欄は null にし、`reason = "not_reported"` にする（Tools は 2 つの欄のどちらかが null なら）。値の欄に `"not_reported"` の文字列は入れない。
  - 電源が切れた VM は、ハートビートを `{"status": null, "reason": "powered_off"}`、Tools を `{"running": null, "version": <読んだ版 または null>, "reason": "powered_off"}` にする。vCenter が `gray` を返しても、値を返さなくても、ハートビートや Tools の動作が missingSet に入っても同じ値にし（値は読まなくても決まるので持ち越さない）、返り方の違いで変化の行を作らない。Tools の版が missingSet なら、キーごとにしか持ち越せないので null にする。電源が入っている VM で Tools かハートビートが missingSet なら、そのキーを持ち越す。電源の状態を読めない VM は、電源・Tools・ハートビートを持ち越す。`suspended` は電源が切れたとはみなさない。
  - スナップショットは `rootSnapshotList` を 64 段までたどって数え、最も古い `createTime` を残す。propSet に無い・None は 0 件。64 段を超えた VM は警告に数える。時刻は UTC・秒の単位・末尾 `Z` の文字列（`utc_text`）にし、保存の側の `_boot_time` で読み戻せる形にする。
  - テンプレートと、VM とホスト以外の型は対象にしない。
- **同期の流れの中の位置（PR D）:** `services/inventory.py` の順序は次のとおり。
  1. `_read_with_timeout` が専用スレッドを 1 本起こす。スレッドの中で `read_vcenter_inventory` が接続し、`read_inventory`（関係）を読んだ直後に `publish` を呼ぶ。`publish` は関係の `Future` に結果を入れ、`INVENTORY_STATE_ENABLED` なら `read_entity_states` を読んで状態の `Future` に入れ、`INVENTORY_CONFIG_ENABLED` なら `read_inventory_config` を読んで構成の `Future`（`_ConfigFuture`）に入れる。状態の例外は状態の `Future` に入れ、構成の読み取りは続ける。スレッドの終わり（切断の後）に、結果の入っていない `Future` へ None を入れる。
  2. 非同期の側（`_sync_enabled_vcenters`、vCenter ごとのロックの内側）は、関係の結果を待って `persist_inventory` で保存する。
  3. `_save_entity_states` が `_wait_for_state` で状態を待ち（期限は全体の `expires` までの残り）、別の `session_scope` で `persist_entity_states` を呼ぶ。None なら `EntityStateReadMissing`、同じ回の関係で VM かホストが見えたのに 0 件なら同じく `EntityStateReadMissing` にする。関係では見えたのに状態の応答に無い VM・ホストは、`carry_over_unreported` が持ち越しで補う（VM は 4 キー、ホストは `host.boot`・`host.maintenance` を持ち越し、`host.connection` は `cleared`）。`entities` から外すと行が消えるためで、件数は `warnings` に 1 行で残す。どの失敗も `record_entity_state_failure` で `state_*` の列だけに残す。
  4. `_save_config` が従来どおり構成を待って保存する。
  - スレッドは `_ConfigFuture` だけが持ち、`_reads` の枠はスレッドが生きている間は空けない（状態の `Future` はスレッドを持たない）。状態が時間切れになってもスレッドは状態を読み続け、その後に構成も読む（結果は誰も待たない）。
  - 関係の読み取り自体が失敗した回は、`_record_failure` が状態の列にも同じ失敗を書く（`INVENTORY_STATE_ENABLED` のときだけ。構成の列の扱いと同じ）。無効のときは読まず、保存せず、`state_*` の列にも書かない。
  - モックモードでは `mocks/mock_inventory.py` の `mock_entity_states` を使う（30 分ごとに 1 台の VM の電源とスナップショットの数が入れ替わる。3 台目の VM は時刻によらず Tools が動いていない状態で、要注意の VM の API に必ず 1 台出る）。
  - スレッドの中の `_log_state_read` が、読み取りのたびにかかった秒数・取り分・VM とホストの件数を INFO で残す（`inventory state read vcenter_id=… elapsed_seconds=… share_seconds=… vms=… hosts=… datastores=…`。失敗は `inventory state read failed … error=<型>`）。
- **締め切りの配り方（PR D）:** `T = INVENTORY_SYNC_TIMEOUT_SECONDS`、スレッドの開始の時刻を `t0`、状態の読み始めの時刻を `ts` とすると、構成の締め切りは `deadline = t0 + 0.8T`（従来どおり、状態が使った時間を含む絶対時刻）、状態の取り分は `share_deadline = min(ts + 0.2T, deadline)` である（`_STATE_DEADLINE_FRACTION`）。非同期の側の待ち合わせは、関係・状態・構成のどれも `expires = 開始 + T` までの残りで打ち切る。状態を構成より前に読むので、構成の段 2 が締め切りを使い切る夜（初回の同期や毎晩のスナップショット）でも、状態は先に読める。
  - 取り分が効くのはページの間（`_retrieve` がページを要求する前）だけである。1 ページの応答を待つ間は打ち切れない。読み終えた結果は、取り分を超えても `deadline` の内なら保存して警告を残す（取り分を超えた結果を捨てても構成の時間は戻らず、状態が毎回失敗し続けるだけなので。PR D のレビューで変更）。
  - 状態の失敗は関係と構成の保存を変えないが、時間は共有している。構成に使える時間は、状態の読み取りにかかった時間だけ減る。状態の要求が応答しないまま止まると、同じスレッドの構成の読み取りが始まらず、その回の構成も `ConfigReadTimeout` になる（`test_stalled_state_read_times_out_states_and_config_but_keeps_relations` が書き留める）。
- **API と画面（PR E）:** `services/entity_state_views.py` が 3 つの API（`GET /api/inventory/entity-states`・`entity-state-changes`・`attention/vms`）の応答を作る（Issue #565 で `attention/hosts` を足した）。仕様は [バックエンド開発ガイド](backend.md#27-インベントリ) の 2.7。PR D が残した条件は次のように満たした。
  - 要注意の VM の Tools とハートビートの理由は、`reason` の有無ではなく `vm.power` が `poweredOn` の VM に絞る（`attention_reasons`）。`suspended` の VM（ハートビートが `gray` のまま `reason` が null）と、電源の行が無い VM は入らない。`tests/test_entity_state_api.py` が確かめる。
  - 応答には `status`（`disabled` は今の設定）と `last_success_at`・`last_started_at`・`last_failure_at` を必ず入れる。持ち越し（`carried_over`）は `verified_at < state_last_started_at` で判定するが、無効にしていた間はどちらも止まるので、利用する側は `status` と `last_success_at` も見る（バックエンド開発ガイドに書いた）。比べる前に両辺を `as_utc` にそろえる（SQLite は naive の日時を返す）。
  - JSON の中の値では絞らない。要注意の VM は、vCenter の VM の 4 キー（`element = ''`）の行を `uq_inventory_entity_states_entity`（`vcenter_id`・`moid`・`key`・`element`）で引き、条件はアプリの側で判定する。PostgreSQL の実行計画では、索引の `vcenter_id` と `element` で絞る Bitmap Index Scan になり、`storage.lun`（Issue #562。要素が空でない）の行は索引の段で外れる。5 vCenter・各 VM 4,000 台・各 LUN 20,000 行で、1 vCenter の 16,000 行を約 7 ms で読んだ。索引の移行は足していない。
    - 例外は要注意のホストの `mount_inaccessible`（Issue #562 の PR F1a）で、`storage.mount` の値の `mounted` と `accessible` を SQL の JSON の式で絞る。マウントの行はデータストア 2,000 × ホスト 64 で約 13 万行になり、届かないのはそのごく一部なので、全行を読んでアプリで判定すると遅い。SQLite の 12.8 万行で、JSON で絞ると 188 ms、全行を Python で判定すると 897 ms だった。キーの無い値（`{"datastore_type": "NFS"}` だけなど）の行は、JSON の式が NULL になって数えない（SQLite と PostgreSQL の両方でテストする）。マウントの記録の状態が `disabled`（ジョブか接続が無効）のときは、古い値から出さないよう問い合わせない。
  - 変化の一覧は `ix_inventory_entity_state_changes_entity`（`vcenter_id`・`moid`・`observed_at`）を使う。カーソルは `alarms.py` と同じ形（URL に使える base64 の JSON の配列）で、変化は `[observed_at, id]`、要注意の VM は `[名前, moid]`。
  - ほかのジョブのキー（`storage.lun` など）は、収集の状態が別なので返さない（`ENTITY_STATE_RULES` のキーだけ）。後続の Issue で返すときは、ジョブごとの収集の状態と持ち越しの判定を合わせて足す。`storage.mount`（Issue #562 の PR E1）は `key` を明示したときだけ、マウントのジョブの収集の状態で返す。`storage.nfs`（PR C）も `key` を明示したときだけ、対応のジョブの収集の状態（`mapping_*`）で返す。
  - 画面は設定の vCenter の一覧の収集の状態に「状態の読み取り」を足しただけで、対象ごとの表示は Issue #553 で行う。構成と状態の読み取りの表示は `VCentersPanel.tsx` の `ReadStatus` を共有する。`state_enabled` の無い古い応答では、状態の読み取りの欄を出さない。
- **ハードウェアの状態とセンサー（Issue #561）:** 正本は計画書の 3.7 節。表は同じで、移行は無い。
  - キーは `host.overall_status`・`datastore.overall_status`（履歴を残す）、`host.sensors`（取得の要約。今の値だけ）、`host.sensor`・`host.hardware_status`（要素ごとの行。状態の変化だけ履歴を残す）。データストアは `overallStatus` のためだけに対象に入り、`state_object_count`（`COUNTED_ENTITY_TYPES`）と、応答に無い対象の警告には数えない。
  - `StateKeyRule` に 3 つの項目を足した。`hash_fields` はハッシュに使う項目（センサーは `health`、ハードウェアは `status`）。`refresh_value` が真のキーは、ハッシュが同じでも、`verified_at` だけを進める UPDATE の代わりに値も書く UPDATE に入れて書き直す（読み値を新しくする。変化の行は作らない。大量の変化の警告にも数えない）。`removal_summary_over`（20）を超える要素が 1 回で消えたら、`removed` の行の代わりに `kind = summary` の行 1 つにする。
  - `overallStatus` は基本の観測（`read_entity_states`）の要求に入る（`ENTITY_STATE_PATHS` に `vim.Datastore` を足した）。データストアだけの応答は 0 件と同じく失敗にする（0 件の判定は VM とホストだけで数える）。
  - センサーは「追加の読み取り」（`HostStateRead` の Protocol。`name`・`label`・`keys`・`read(content, hosts, *, deadline) -> HostReadOutcome`）の 1 つ、`HostSensorRead` で読む。`_read_with_timeout` の読み取りのスレッドは、基本の観測を読み終えたら `_StateFutures.base` に渡し、構成を読んでから、追加の読み取りを 1 つずつ読んで読み取りごとの `Future`（`_StateFutures.extras`）に渡す。上限は、それぞれの読み始めから `_HOST_READ_FRACTION`（0.2）× T、かつ `_HOST_READ_END_FRACTION`（0.95）× T まで（Issue #565 で、残りを読み取りの数で等分した時間も上限に加えた。下の「ホストの時刻の差と NTP の設定」）。保存の側（`_merge_host_reads`）は基本の観測の後に全体の期限（`expires`）までの残りだけ待ち、間に合わない・例外・合わせる処理の例外は、そのキーを持ち越して警告にする（観測は成功のまま）。
  - `HostSensorRead` は、接続中のホストの moid を明示した `ObjectSpec` で `SENSOR_PAGE_SIZE`（20）台ずつ読み（`read_host_pages`）、要求ごとに正規化する（`SensorPages`）。`ManagedObjectNotFound` はそのホストを外してやり直す。読む順は `last_read`（`sensor_read_times` が返す `host.sensors` の `verified_at`）の古い順で、読んでいないホストが先。結果は `HostReadOutcome`（ホストごとの `HostPatch` と警告）で、`apply_host_read` がすべて確かめてから観測を書き換える。Issue #565 の読み取りは同じ Protocol のクラスを足し、キーを `HOST_EXTRA_KEYS` に加え、`_host_reads` に並べる。
  - 正規化は `normalize_health_runtime`（純粋な関数）。接続中のホストは、基本の観測の時点でセンサーの 3 キーを `carry_over` にしておき、追加の読み取りの値が来たホストだけ置き換える。数値のセンサーが 0 件・`hardwareStatusInfo` が無いホスト（物理マシンでも起こる）は、`host.sensors` に `available: false` を記録し、要素のキーは持ち越す（警告は出さない）。missingSet は 3 キーとも持ち越す。
  - 要素は `id:{id}` か `{sensorType}/{name}`（各 200 文字で切る）、ハードウェアは `{memory|cpu|storage}/{name}`。番号を付ける前と上限で切る前に並べる（応答の順に依らない）。重複には `#2`・`#3` を付け（件数は INFO のログだけ）、キーごとに 1 ホスト 1,000 要素まで（`MAX_ELEMENTS_PER_KEY`。件数を警告に出す）。文字列は C0 の制御文字と DEL を除いてから 200 文字で切る（`_cut`。PostgreSQL は NUL を持てない）。`sensorType` が除外リスト（`NON_HARDWARE_SENSOR_TYPES`。前後の空白を除き小文字で比べる。今は `software components`）に当たるセンサーだけを要素にせず、`non_hardware_sensors` に数える。列挙値に無いほかの種類は、文字列をそのまま記録する（判定は `is_non_hardware_sensor_type`。道具と共有）。`fru`・`timeStamp`・`operationalInfo`・`ElementDescription` のラベルは保存しない。
  - テストは pyVmomi の本物の型を作り、SOAP の 8.0.3 の版で直列化し直してから正規化する（既定の版 2.5 では `NumericSensorInfo.id` が落ちる）。`tests/collectors/test_entity_state_sensors.py`。
  - `_log_state_read` の行に `datastores=…` を足した。追加の読み取りは `_log_host_read` が `inventory host read vcenter_id=… read=sensors elapsed_seconds=… limit_seconds=… hosts=… read_hosts=… elements=…` を残す。
  - `read_host_pages` は、`ManagedObjectNotFound` 以外の例外になった要求を 1 台ずつ読み直し、失敗したホストを `HostPagesResult.failed` に入れて次の要求へ進む。1 台ずつの読み直しが `HOST_READ_MAX_CONSECUTIVE_FAILURES`（3）台続けて失敗したら `error` で打ち切る。失敗したホストは `HostReadOutcome.failed` に載り、読み取りのスレッドが `_remember_host_read_failures` でプロセスの中の `_host_read_failures` に時刻を覚える。`_host_reads` は、その時刻を `last_read` に混ぜ、覚えているホストを `suspect` に渡す。`HostSensorRead.read` は健全なホストを 20 台ずつ読んだ後に、`suspect` を `page_size=1` で失敗の古い順に 1 台ずつ読む（再起動で忘れる）。`suspect` がいるときは、健全なホストの読み取りの締め切りを、上限までの残りの時間の `1 - HOST_READ_SUSPECT_SHARE`（0.75）にし、健全なホストを読み切れなくても `suspect` を読む（`error` で打ち切ったときだけ読まない）。`_host_reads` は、最後に失敗してから `HOST_READ_SUSPECT_TTL`（1 時間）が過ぎたホストを `_host_read_failures` から消す。要求の失敗の時点で上限を過ぎて読み直せなかったホストも `failed` に入る。
  - 合わせる前に `_check_host_read` が、追加の読み取りの値をホストのキーの規則で確かめる（規則に無い・ホストに当てはまらないキー、要素を持つキーの空の要素、持たないキーの要素）。合わなければその読み取りだけを飛ばして警告にする。
  - 追加の読み取りを待つ間に取り消されたら、`_save_states_on_cancel` が受け取り済みの基本の観測を `asyncio.shield` で `_CANCEL_SAVE_SECONDS`（4 秒）まで保存してから、取り消しを投げ直す。間に合わなければ保存も取り消す。接続中のホストが無い回は、読み取りのスレッドが構成の前に追加の読み取りの結果を空で埋める。
  - `host.sensors` は `hash_fields=("available", "runtime")`・`refresh_value=True`。`held` と件数は比べない（大量の変化の警告に数えない）。
  - 状態の保存（`_save_entity_states`）は、追加の読み取りを期限（`expires`）まで待ってから保存する。追加の読み取りは構成の後に読むので、状態の保存は構成とセンサーの読み取りが終わるか期限になるまで待ち、構成が止まった回は状態の反映が最大で同期の締め切りまで遅れる。期限を過ぎても保存は打ち切らない（外側に時間の上限は無い）ので、基本の観測は保存される。
  - 保存の前の `hold_sudden_drops`（`services/entity_state.py`）は、`host.sensor`・`host.hardware_status` の要素が前回（10 件以上）の半分未満に減ったら、1 回目はそのキーを持ち越して `host.sensors` の値に `held` を付け、2 回続いたら記録する。vCenter の作り直しの回は比べない。`ZERO_GUARDED_KEYS`（`vcenter.license` → 印は `vcenter.licenses`）は、半分未満ではなく 0 件になったとき（前回 1 件以上）に同じ扱いをする（Issue #565 の 2 つ目のレビュー E）。
  - 値が上限を超えたときの要約は `summarize`（`_keep_fields`）で、状態（`health`・`status`）と名前の先頭 64 文字を残す。
- **ホストの時刻の差と NTP の設定（Issue #565 の 1 つ目の PR）:** 正本は計画書の 3.8 節。表は同じで、移行は無い。
  - キーは `host.time`（`hash_fields=("exceeds",)`・`refresh_value=True`。差の数値は毎回書き直し、変化の行は超えた・戻ったときだけ）と `host.ntp`（値の全体を比べる。`summarize` はサーバーの一覧を null にした要約）。どちらも要素を持たない。`HOST_TIME_KEYS` を `HOST_EXTRA_KEYS` の先頭に足した。
  - 読み取りは `HostTimeRead`（`collectors/entity_state.py`）。`_host_reads` はセンサー → 時刻の順に並べる（止められない `QueryDateTime` を最後に置き、止まったときの巻き添えを時刻だけにする。`INVENTORY_STATE_TIME_ENABLED`・`INVENTORY_STATE_SENSORS_ENABLED` で個別に外す）。前段は `read_host_pages` で `HOST_TIME_PATHS`（`configManager.dateTimeSystem`・`config.dateTimeInfo`・`config.service`）を 20 台ずつ読み、`_TimePages.add`（`on_page`）がページごとに NTP を正規化（`normalize_ntp`）してから、`CurrentTime` を 1 回とホストごとの `QueryDateTime` を呼ぶ（`vcenter_clock`・`host_clock`。テストでは差し替える）。差は `measure_skew`（純粋な関数）。基準の時刻とホストの往復をそれぞれ `time.monotonic` で挟み、ホストの往復の中点の vCenter の時刻を推定する。差がしきい値から `max(不確かさ, 0.005)` の内の回は `None` で、そのホストの `host.time` を `HostPatch.keys` に入れない（持ち越し）。往復の長さだけでは捨てない。数値は `_round2`（`round(x, 2) + 0.0`。`-0.0` を出さない）。基準は 10 秒（`REFERENCE_MAX_AGE_SECONDS`）たったらページの中でも読み直す。
  - `HostReadOutcome` に `deferred`（1 台の問い合わせが `SLOW_HOST_SECONDS` = 5 秒を超えたホスト。値は使う）を足した。`_remember_host_read_failures` は `failed` と `deferred` の両方を覚え、次の回は `suspect` として 1 台ずつ最後に読む。`HostTimeRead.read` もセンサーと同じく、suspect があるときは健全なホストの段の期限を残りの `1 - HOST_READ_SUSPECT_SHARE` にし（`_TimePages.deadline` にも入れるので、ホストごとの問い合わせの前の確かめにも効く）、suspect の段の前に `_TimePages` の期限・`timed_out`・`consecutive` を戻す。`result.error`・`_TimePages.time_error`・`server_error` のどれかがあれば suspect の段は読まない（vCenter の時刻の失敗のときは suspect を `server_skipped` に入れる）。失敗の記憶を消すのは、`HostStateRead.forget_key`（時刻は `host.time`、センサーは None = patch のあるホスト）が patch の `keys` にあるホストだけ（NTP だけ読めた回に忘れると、次の回に健全な段の先頭に来るため）。`_read_order` は読み取りの名前ごとの記憶に `HOST_READ_SUSPECT_TTL`（1 時間）を当てる。
  - 読む順は `read_times(session, vcenter_id, "host.time")`（`sensor_read_times` はこれを `host.sensors` で呼ぶ）と `_read_order`（読み取りの名前ごとの失敗の記憶を混ぜる）。
  - 上限は `_merge_host_reads` ではなく読み取りのスレッドで決める。各読み取りの上限は `min(読み始め + 0.2T, 読み始め + (0.95T の時刻 − 読み始め) ÷ まだ読んでいない読み取りの数, 0.95T の時刻)`。対象のホストは `connected_hosts(base, read.keys)` で読み取りごとに選ぶ。テストは `tests/services/test_entity_state_sync.py` の `test_host_read_limits_split_the_rest_so_sensors_cannot_starve_time`。
  - `QueryDateTime` は途中で止められない。応答が無いと読み取りのスレッドが止まり、保存の側は期限で時刻の 2 キーを持ち越す（センサーはその前に読み終えている）。ソケットの時間切れで例外が返れば `failed` として覚える。スレッドが同期の間隔より長く生き残ると、次の回は `InventoryReadStillRunning` になる（残る危険。計画書 3.8）。
  - 要注意のホストは `get_attention_hosts`・`host_attention_reasons`（`services/entity_state_views.py`）。理由は `HostAttentionReason`（`api/schemas/inventory.py` の `Literal`）で、足せば `counts` のキーが増える。判定は記録した `exceeds` を使う（API の要求のたびにしきい値で判定し直さない）。時刻と NTP の判定は `services/entity_state_judgement.py`（Issue #576 の PR C1a。該当・非該当・不明の 3 つの値を返す純粋な関数で、状態のアラートと共通にする）で、一覧は「該当」だけを理由にする。持ち越しは判定では見ない。マウントは一覧が SQL で絞り、同じ条件の `judge_mount_row` と食い違わないことを `tests/test_entity_state_api.py` の `test_attention_hosts_mounts_agree_with_the_judgement` で確かめる。どちらかの条件を変えるときは両方を変える。
  - テストは `tests/collectors/test_entity_state_time.py`（正規化・差の計算・失敗・遅いホスト・上限。pyVmomi の型を直列化し直す）、`tests/test_entity_state_api.py`（SQLite と PostgreSQL）、`tests/services/test_entity_state_vcsim.py`（vcsim は `QueryDateTime` が `ManagedObjectNotFound` になり、`config.dateTimeInfo` を返さない）。
- **証明書とライセンスの期限（Issue #565 の 2 つ目の PR）:** 正本は計画書の 3.9 節。表は同じで、移行は無い。
  - vCenter 単位の対象は moid と `entity_type` が `ServiceInstance`（`VCENTER_MOID`・`VCENTER_ENTITY_TYPE`・`VCENTER_KEYS`、`services/entity_state.py`。収集の側は再輸出する）。`normalize_entity_states` が応答の有無に依らず全キーの持ち越しで足し、`persist_entity_states` も無ければ足す（`ensure_vcenter_entity`）。`_save_entity_states` は名前を登録した vCenter の名前にする。`COUNTED_ENTITY_TYPES` には入れない。
  - キーは `host.certificate`（ホスト。`HOST_CERTIFICATE_KEYS` を `HOST_EXTRA_KEYS` の最後に足した）、`vcenter.license`（要素 = 割り当て先の `entityId`、`hash_fields` に `entity_name` を入れない、`refresh_value`、上限を超えたら期限を残した要約）、`vcenter.licenses`（要約。履歴なし）、`vcenter.certificate`。
  - 読み取りは 2 つ。`HostCertificateRead`（`HostStateRead`。前段 `configManager.certificateManager` を `read_host_pages`、後段は `_read_host_chunk(kind=vim.host.CertificateManager)` で `certificateInfo`。`_host_spec` と `_read_host_chunk` に `kind` を足した）と、`VCenterRead`（`VCenterStateRead` の Protocol。`scope = "vcenter"`、`read(content, entities: Mapping[moid, entity_type], *, deadline)`）。`StateRead = HostStateRead | VCenterStateRead` で、`is_vcenter_read` で分ける。
  - `_read_with_timeout` の読み取りのスレッドは、vCenter の読み取りの対象を、基本の観測の `ServiceInstance` がそのキーを持ち越しているかで決め（接続中のホストの数に依らない）、関係の観測の `{moid: entity_type}` を渡す。`_merge_host_reads` は vCenter の読み取りを `_check_host_read(outcome, "ServiceInstance")` と `apply_vcenter_read` で合わせる（合わなければその読み取りだけを外す）。`_host_reads` の順はセンサー → 証明書 → vCenter → 時刻で、`INVENTORY_STATE_EXPIRY_ENABLED` が偽なら証明書と vCenter を並べない。
  - `VCenterRead` の既定の呼び出しは `query_assigned_licenses`（`licenseAssignmentManager` の読み取りと `QueryAssignedLicenses()` を 1 回）・`tls_not_after`（`propertyCollector._stub.pool` の接続のソケットから `getpeercert(binary_form=True)`、`stub.lock` の中で一覧を写す。新しい接続は張らない）・`owned_licenses`（`LicenseManager.licenses`。未割り当ての数を数えるためだけ）。ライセンスの 3 つの呼び出しはどれも途中で止められず、締め切りは呼ぶ前にだけ確かめる。TLS を終端する装置を通すと、`tls_not_after` が読むのはその装置の証明書になる。テストでは引数で差し替える。
  - 割り当てが 0 件で返った回、`VCenterRead` は `vcenter.license` を要素の無いまま `HostPatch.keys` に入れる（持ち越さない）。1 回目に持ち越すかは保存の側の `hold_sudden_drops` が前回の行数と印で決める。ライセンスの読み取りの失敗のログは `_fault_name` だけ（fault の本文にキーが入り得る）。
  - 道具用に `license_property_profile`（`LicensePropertyProfile`。`editionKey` の分布・`properties` のキーごとの型の名前と側・`Evaluation` の真偽の件数。値は持たない）を足し、`ExpirationSample.profile` で道具に渡す。
  - 正規化は `normalize_certificate_info`・`license_expiration`（`expirationDate` が無く `expirationHours`・`expirationMinutes` だけなら `unreadable`）・`normalize_license_assignments`（純粋な関数）。`licenseKey`・`labels`・`subject`・`issuer` は値に入れない。
  - 期限の一覧は `get_expirations`（`services/entity_state_views.py`）。判定は `judge_expiry`・`expiry_state`（`services/entity_state_judgement.py`。状態のアラートと共通）。判定は要求の時刻（`utcnow`、テストで差し替える）で行い、保存した値に日数は無い。一覧に入れるかに vCenter の `status` は使わず、例外は `not_after` の無いホストの証明書で `status` が `expired`・`expiring` のもの（`expires_at`・`days_left` は null、並びは `_UNKNOWN_EXPIRY` で先頭、カーソルは `0001-01-01T00:00:00Z`）。`counts` と `state_counts` はどちらも `kind` で絞る前。vCenter ごとに `vcenter_id` と 3 キーで引く（索引の `vcenter_id` が効く）。
  - テストは `tests/collectors/test_entity_state_expirations.py`、`tests/test_entity_state_api.py`（SQLite と PostgreSQL）、`tests/services/test_entity_state_sync.py`（読む順・4 つの上限の等分・ホスト 0 台・名前・無効の持ち越し）、`tests/services/test_entity_state_vcsim.py`、`tests/test_probe_entity_state.py`。
  - モック（`mock_vcenter_entity`）の評価版の期限は、読んだ時刻ではなく `MOCK_LICENSE_ANCHOR`（プロセスの起動の日の UTC の 0 時）か `license_anchor` の引数から決める。読んだ日から決めると、UTC の 0 時をまたぐ回で期限が 1 日ずれて変化の行ができ、シードのテストが落ちていた（`test_screenshot_e2e_seed_states_do_not_change_across_utc_midnight`）。
- **同期の一番最後に、切り離して読む仕組み（Issue #567 の PR C1a）:** 正本は [計画書](../plans/2026-12-31-dvs-config-and-nic-link-speed.md) の 2.4。実機で確かめていない読み取りなど、失敗をほかの記録に及ぼしたくないものを載せる。載せているのは物理 NIC のリンクと分散スイッチの構成（下の 2 つの項。どちらも既定で無効）で、無効なら動きは変わらない。
  - `services/inventory.py` の `_TAIL_SOURCES` に、成否の列の接頭辞と、用意の関数 `(settings, vcenter_id) -> TailRead | None` を足す。用意は同期の始めに vCenter ごとに呼び、無効なら None を返す。DB を読んでよく、例外はその読み取りだけの失敗になる。
  - `TailRead` は `read`・`persist`・`mock` と 2 つの例外の型を持つ。`read(content, observation, hosts, deadline)` は読み取りのスレッドで、時刻の後に呼ばれる。`hosts` は基本の状態で接続中だったホスト。基本の状態を読まなかった・読めなかった回と、関係では VM かホストが見えたのに 0 件だった回は None（空の並びは「接続中のホストが 0 台」）。`persist` は、基本の状態と構成の保存が終わった後に、別の `session_scope` で呼ばれる。
  - `TailRead` の `wanted(observation)` は、この回に読むかを関係の観測で決める（既定は読む）。偽の回は、要求も、接続の開き直しも、切断の待ちも無く、時間を分け合わず、成否の列にも触れない。`record_relation_failure` が偽なら、関係の読み取りの失敗を自分の列に残さない。
  - `persist` が例外を投げると保存を巻き戻す。書いたものを残したまま失敗にするときは、例外を返す（分散スイッチの `config_dvs_empty_held`）。
  - 上限は、読み始めから 0.1T（`_TAIL_READ_FRACTION`）と、0.95T までの残りをまだ読んでいない数で割った時間の短い方。残りが無ければ要求を送らず `timeout_error` にする。センサーなどの等分の数（`pending`）には数えない。
  - `read` は `RequestDeadline`（`collectors/connection.py`）の中で呼ぶ。上限の時刻に、開いている接続を別のスレッドから切り、その後の要求は接続を開かずに `TimeoutError` にするので、中の要求の数や応答の届き方によらず終わる。読む側で時間切れを短くし直さなくてよい。切断にも同じ仕組みで上限（5 秒と 0.05T の短い方）を付け、終わるのを待ってから次の vCenter へ進む。スレッドが残ると、次の回か同じ回の別の vCenter が、枠の不足で関係と状態をすべて失うため。通信で止められないのは、ホスト名の問い合わせだけである（受け取った後の計算も止められない）。ログアウトが上限で切れたら、警告 `inventory disconnect timed out` を残す。コレクタの接続（`plugins/runtime.py`）では、`disconnect_limit(config)` を持つ組み込みのコレクタ（`builtin.vcenter.host_top_vms`）だけが、同じ仕組みで切断に上限を付ける（plugin-api の契約ではない）。
  - `RequestDeadline` は、pyVmomi の `stub.scheme`・`DropConnections` と、`http.client` の `_create_connection` に頼る。効かなくなったら、`tests/services/test_tail_reads.py` の 127.0.0.1 の受け側の試験が落ちる（CI でも流れる）。
  - 失敗（関係の読み取りの失敗を含む）は、`record_entity_state_failure(..., prefix=...)` が `inventory_sync_states` の `{prefix}_last_failure_at`・`{prefix}_last_error` だけに書く。成功の列は `persist` が書く。`state_pnic_*` の列は物理 NIC のリンクが使う。
  - 新しい例外の型を足したら `_READ_ERRORS` にも足す（画面の案内は「画面が前提にする記録の文字列」を見る）。
  - テストは `tests/services/test_tail_reads.py`。`tests/fixtures/fake_vcenter.py` の `FakeVCenter` は、pyVmomi の要求の直列化まで本物で流し、送った要求の列と XML を残す。同期の要求の列を変える変更は、`REQUESTS_BEFORE` に当たる。
- **物理 NIC のリンクの状態と速度（Issue #567 の PR C1b。既定で無効）:** 正本は同じ計画書の 2.4。上の仕組みに載せる。キーは `host.pnic`、要素は装置名。
  - 読み取りは `collectors/pnic_state.py` の `read_host_pnics`。接続中のホストを 100 台ずつの組にして `config.network.pnic` だけを読む。1 組の失敗は、`InvalidProperty`・接続の失敗・時間切れなら残りをやめ、ほかの例外なら半分ずつに分けて後ろに回して読み直す（1 回の同期で `PNIC_MAX_REREADS` 回まで。どの組も読めなければ、先に離れた `PNIC_PROBE_HOSTS` 台を 1 台ずつ試し、どれも読めなければやめる）。pyVmomi は応答の全体を先に解釈するので、1 台の値の異常が組の全体の例外になるためである。`read_host_pages` は使わない（1 台ずつの読み直しが 3 台続けて失敗すると、残りを読まないため）。
  - 1 台も読めなければ、最初の失敗を投げる。一部だけなら成功で、`PnicRead.unread` と型の名前を警告に残す。
  - 保存は `services/pnic_state.py` の `persist_host_pnics`。規則は `HOST_PNIC_RULES`（`ENTITY_STATE_RULES` には入れない）。読めなかったホストは `carry_over`。`state_pnic_instance_uuid` が違えば（空を含む）`host.pnic` の行だけを消してやり直す。やり直すのは読めた回だけなので、それまでは読む側が前の vCenter の行と成功の列を隠す（`host_pnic_column`。`state_pnic_*` を読むときは、列を直接読まずこれを使う）。
  - API は `key=host.pnic` のときだけ返す。`key` を省いた一覧、発火時の材料、LLM の材料、調査資料には入れない（`tests/test_storage_nfs_not_exported.py`・`tests/test_entity_state_api.py`）。
  - **実機では未確認。** 値の返り方の推測は `tests/fixtures/pnic_samples.py` の 1 か所に集めている。値の読み方を直すときは、そこに `origin="real"` の見本を足してから直す。
- **分散スイッチの構成（Issue #567 の PR D1b-1・D1b-2。既定で無効）:** 正本は同じ計画書の 2.1・2.3。上の仕組みに、物理 NIC の次に載せる。種類は `dvs`・`dvs_portgroup`（`collectors/config_values.py` の `DVS_CATEGORIES`）。
  - 読み取りは `collectors/dvs_config.py` の `read_dvs_config`（1 つの要求）。関係の観測に分散ポートグループが無く、保存済みの行も無い回は読まない（`_dvs_config_tail` の `wanted`）。DVS の無い環境で要求・時間の上限・接続の開き直しが増えないことは、`tests/services/test_dvs_config_sync.py` が固定する。
  - 保存は `services/inventory_config.py` の `persist_dvs_config`。今の値と差分の表は構成と同じで、`_save_values` に種類の集合を渡し、互いの行を読みも消しもしない。種類を足すときは、どちらの集合に入るかを確かめる（`DVS_CATEGORIES` に無い種類は構成の側）。
  - 前回あった種類が 1 つも返らない回は、1 回目は行を残して失敗にし（`config_dvs_empty_held` に種類を残す）、次も返らなければ消す。見えた対象の値を 1 つも読めない回も失敗で、行と成功の列は動かさない。
  - `config_dvs_instance_uuid` が違えば（空を含む）① の行だけを消してやり直す。行が 1 つも無い状態から書いた回も、`config_dvs_first_success_at` をやり直す。
  - **`config_dvs_*` の列は直接読まず、`services/inventory_config_diffs.py` の `dvs_config_column` を通す**（差分の API・`/status`・構成変更のカード）。作り直す前の vCenter の成功の列と、もう読まない vCenter に残った失敗を隠す。読む対象があるかの条件は `_dvs_config_tail` の `wanted` と同じにする。
  - 分散ポートグループの継承の印（`inherited`）は、差分を読む `_to_item` で「DVS の既定に従う」に替える。種類か項目を足したら、同じファイルの表示名も足す（`tests/test_inventory_api.py` の一覧に書く）。差分を記録する対象の種類を足したら、画面の判定（`frontend/src/panels/timeline/configDiffTargets.ts`）にも足す（足さないと「記録していません」と出る）。
  - **実機では未確認。** 値の返り方の推測は `tests/fixtures/dvs_samples.py` の 1 か所に集めている。
- **ホストごとのマウントの状態（Issue #562 の PR E1）:** 正本は [計画書](../plans/2026-12-08-storage-paths.md) の 2.9。今の値と変化は同じ表で、収集の状態は新しい表 `inventory_storage_sync_states`（`vcenter_id` が主キー、`mount_*` の列）。
  - 読み取りは `collectors/storage_mounts.py` の `read_storage_mounts`（`STORAGE_MOUNT_PATHS` を `read_overview` で 1 回の要求）と純粋な関数 `normalize_storage_mounts`。`host` のマウントの読み方と値の形は `collectors/storage_paths.py` の `read_mounts`・`mount_value`（調べる道具と共有）。データストアのパスが 1 つでも missingSet なら、そのデータストアは「読めなかった」とする。
  - 保存は `services/storage_mounts.py` の `persist_storage_mounts`。規則は `STORAGE_MOUNT_RULES`（`elements=True`・`hash_fields=MOUNT_HASH_FIELDS`（`vmknic_active` 以外の 6 項目）・`refresh_value=True`）。`apply_entity_states` にはこの規則だけを渡すので、ほかのキーの行には触れない。接続していないホストは `carry_over`（キーごと）。読めなかったデータストアと `mountInfo` の無いマウントは、要素ごとに持ち越すために、前の値を観測に入れて保存した後に `verified_at` を前の時刻に戻す（`carried_over` の判定を保つため）。`mount_instance_uuid` が変わったら `storage.mount` だけを再設定する。
  - ホストは返ったのにデータストアが 0 件の応答は、前回の行があれば 1 回目は全ホストを `carry_over` にし、警告を残し、`mount_empty_held` を真にする（`mount_object_count` は前回のまま）。2 回続いたら記録して（全マウントが `removed`）印を戻す。通常の回でも印を戻す。ホストが 0 台の応答は従来どおり `EntityStateReadMissing`。
  - マウントの一覧に出たのに `read.hosts` に無いホストは、前回の行があれば、前回の名前で `ObservedEntity` を作って `carry_over` にし、台数を警告に残す（`entities` から外すと行が黙って消えるため）。
  - マウントの数が `MOUNT_WARN_COUNT`（5 万）を超えたら、記録は続けて件数を警告に残す。比べる項目が同じでも `refresh_value` で毎回すべての行を UPDATE する。
  - `mount_object_count` は、その回に値を書いたマウントの数（要素ごとの持ち越しを含み、キーごとに持ち越したホスト〔切断中・応答に無い〕のマウントは数えない）。
  - **制限:** 要素ごとの持ち越しの回避策では、持ち越した要素も `apply_entity_states` の「要素の半分以上が変わった」の警告の分母に数えられる。`ObservedEntity` に要素ごとの持ち越しを足すかは E2 で決める（計画書 2.5）。
  - ジョブは `storage_mount_sync`（`sync_storage_mounts` → vCenter ごとに `sync_storage_mounts_once`）。読み取りは `_read_in_thread` が起こす専用のデーモンスレッドで、前の回のスレッドが生きていれば `InventoryReadStillRunning`、停止の後は `InventoryReadsClosed`、上限を過ぎたら `InventoryReadTimeout`（例外の型はインベントリの同期のものを使う）。保存だけを `inventory._locks[vcenter.id]` の内側の別の `session_scope` で行う。`main.py` の起動と停止で `start_storage_mount_reads`・`shutdown_storage_mount_reads` を呼ぶ。
  - API（`services/entity_state_views.py`）は `key=storage.mount` のときだけ返し、`_recording` が `mount_*` の列と `storage_mount_enabled` から `status` と時刻を作る。`key` を省いた要求は従来どおり `ENTITY_STATE_RULES` のキーだけ。
  - モックは `mock_storage_mounts`（VMFS と NFS の 2 つのデータストア、奇数の 30 分の枠でホスト 2 の NFS が `AllPathsDown_Start` で届かなくなる）。
  - テストは `tests/collectors/test_storage_mounts.py`（pyVmomi の型を `serialize_retrieve_call` で直列化）、`tests/services/test_storage_mount_persist.py`（SQLite と PostgreSQL）、`tests/services/test_storage_mount_sync.py`、`tests/test_entity_state_api.py`。
- **ストレージのジョブの共通の部品（Issue #562 の E1・C）:** `services/storage_jobs.py`。`read_in_thread`（ジョブごとのスレッドの表を受け取り、専用のデーモンスレッドで読む。前の回が生きていれば `InventoryReadStillRunning`、停止の後は `InventoryReadsClosed`、上限で `InventoryReadTimeout`）、`read_with_connection`（呼び出したスレッドで接続・読み取り・切断）、`save_under_lock`（`inventory._locks[vcenter_id]` の内側の別の `session_scope`）、`record_failure`（`{prefix}_last_failure_at`・`{prefix}_last_error` に型の名前と定型句だけ）、`enabled_vcenters`。ジョブごとにスレッドの表と接続が別なので、E1 と C が同時に走っても読み取りは互いを待たず、保存だけがロックを順に取る。
- **データストアと LUN の対応・NFS の接続先（Issue #562 の PR C）:** 正本は [計画書](../plans/2026-12-08-storage-paths.md) の 2.3・2.9（実装での決定は 2.3 の末尾）。
  - 読み取りは `collectors/storage_mapping.py` の `read_storage_mapping`（`DATASTORE_PATHS` を `read_overview` で 1 回の要求）と純粋な関数 `normalize_storage_mapping`。`info` が `VmfsDatastoreInfo` なら `vmfs.extent[].diskName` を `disk_device`（区画の番号を外す。形を数える）と `device_element` で要素にし、`NasDatastoreInfo` なら `nfs_value` で `storage.nfs` の値を作る（`userName` は読まない）。データストアのパスが 1 つでも missingSet なら「読めなかった」。
  - 表は `inventory_datastore_devices`（モデル `InventoryDatastoreDevice`、移行 `f562a1b2c3d4`。同じ移行で `inventory_storage_sync_states` に `mapping_*` を足した）。開いた行の部分一意索引 `(vcenter_id, datastore_moid, device_element) WHERE valid_to IS NULL`、照会用の `(vcenter_id, device_element, valid_from)`、保持用の `(valid_to)`。関係の表（`inventory_relations`）には書かない。
  - 保存は `services/storage_mapping.py` の `persist_storage_mapping`。開いている行のうち観測に無いもの（持ち越すデータストアの行を除く）を `valid_to = max(started_at, valid_from)` で閉じ、新しい対応を開き、残った行の `observed_at` を進める（名前が変わった行は `datastore_name` も直す）。修飾の要る要素を作れなかったデータストア（`incomplete`）も持ち越す。`storage.nfs` は規則 `STORAGE_NFS_RULES`（`entity_types={"Datastore"}`・`max_value_bytes=4096`・`summarize`）だけを `apply_entity_states` に渡す。0 件の持ち越しの印は `mapping_empty_held`、vCenter の入れ替わりは `mapping_instance_uuid`。
  - ジョブは `storage_mapping_sync`（`sync_storage_mapping` → `sync_storage_mapping_once`。既定 3600 秒）。`main.py` の起動と停止で `start_storage_mapping_reads`・`shutdown_storage_mapping_reads`。保持は `purge_old_inventory` が `storage_mapping_retention_days` より前に閉じた行を消す。実機での確かめ用に、件数だけを返す `mapping_summary` を持つ。
  - API は `GET /api/inventory/status` の `mapping_*` と、`entity-states`・`entity-state-changes` の `key=storage.nfs`、PDL の照会 `GET /api/inventory/storage/device-lookup`（PR D）。
  - PDL の照会（PR D、計画書 2.4。実装での決定は 2.4 の末尾）は `services/storage_mapping.py` の `lookup_storage_device`。候補の要素は `lookup_device_id`（`disk_device` と小文字）と `_fit_element` で、保存と同じ規則で作る。修飾なしに当たらずホストも無いときだけ、`endswith(..., autoescape=True)` の末尾一致で `host_required` を確かめる（その時点で開いていた行だけ）。VM は `services/inventory_impact.py` の `related_moids`（`vm_datastore`、ホストがあれば `vm_host` で絞る）、VM の記録の始まりは同じファイルの `relations_recorded_since`、VM の `stale` は `relations_observed_before` と `relations_stale_after`、VM の並びは `name_order`（どれも影響範囲と共通）。入力は `device_ids.DEVICE_ID_PATTERN` の全体一致と、`/` を含まない `host_moid`（`valid_lookup_host_moid`）だけを受け、API は 422、サービスの関数は ValueError（`/` で別のホストの修飾つきの行に届かないため）。データストアの `stale` は `mapping_last_success_at` ＋ 間隔の 2 倍で決める。照会を別のモジュールに分けると、`tests/test_storage_nfs_not_exported.py` の `ALLOWED`・`READERS` に足すことになる。テストは `tests/test_inventory_api.py`（SQLite と PostgreSQL）の `test_device_lookup_*`。
  - 影響範囲の LUN のグループ（PR G、計画書 2.7。実装での決定は 2.7 の末尾）は `services/storage_mapping.py` の `add_impact_luns`。`api/routes/inventory.py` の `/impact` が `get_inventory_impact` の結果に合わせる（影響範囲の本体 `services/inventory_impact.py` は対応の表を読まない。`tests/test_storage_nfs_not_exported.py` の許可の一覧は変えていない）。データストアは `related_moids`（`host_datastore`・`vm_datastore`）で選び、ホストで修飾した要素（ローカルのデバイスとは限らない）は `startswith(f"{host}/", autoescape=True)` で起点のホスト（VM は `vm_host` のホスト）に絞る。記録の始まりと `stale` は PDL の照会と同じ `mapping_recorded_since`・`mapping_stale`。ジョブが無効（`storage_mapping_enabled`）で一度も成功していなければ `luns` を足さない。データストアが起点のときは対応の行の開閉を `datastore_lun` として `changes` に時刻の順で合わせる。問い合わせは件数で増えない（`tests/test_inventory_api.py` で数を固定）。
  - モックは `mock_storage_mapping`（VMFS に共有の LUN 1 つとホストごとのローカルの LUN、NFS に模擬の接続先）。
  - テストは `tests/collectors/test_storage_mapping.py`（直列化を含む）、`tests/services/test_storage_mapping_persist.py`（SQLite と PostgreSQL）、`tests/services/test_storage_mapping_sync.py`、`tests/test_entity_state_api.py`、`tests/test_storage_nfs_not_exported.py`（LLM と調査資料の出力のモジュールが状態の表・対応の表・`storage.nfs` を参照しないこと）、`tests/test_db_session_migrations.py`、`tests/services/test_storage_vcsim.py`（vcsim のあるときだけ。E1 のマウントの読み取りも）。
- **LUN とパスの今の値と変化（Issue #562 の PR E2a、full だけ）:** 正本は [計画書](../plans/2026-12-08-storage-paths.md) の 2.5（実装での決定は 2.5 の末尾）。
  - 値と規則は `collectors/storage_path_values.py` の 1 か所（`STORAGE_PATH_KEY`・`STORAGE_LUN_KEY`・`STORAGE_PATH_RULES`。案 C）。`host_values` が `read_luns` の結果からホストの観測の値を作る（disk 以外の LUN・名前の無いパス・同じパスの名前の 2 本目以降は、数えて除く）。`path_name_shape` はパスの名前の形（`runtime`・既知の接頭辞・`other`）だけを返し、`path_distributions` が状態と形の分布を数える（サービスは値の形を知らない）。
  - 読み取りは `collectors/storage_path_reads.py` の `read_storage_paths`。ホストの一覧（`PATH_HOST_PATHS`）を `read_overview` で読み、`select_due(instance_uuid, hosts)` が返したホストだけを `read_host_pages(page_size=1)` 1 回で `PATH_FULL_PATHS`（`scsiLun`・`multipathInfo`）を読む（3 台続けて失敗したら打ち切る規則がそのまま効く。打ち切っても、一覧を読めていれば送出せず `error` に型の名前）。`full_deadline` を過ぎたら新しいホストの要求を始めない。結果は `StoragePathRead`（ホストごとに `HostFull` の `ok`・`missing`・`empty`。`multipathInfo` が返らず `scsiLun` がある応答は `missing`）。途中の結果は `ReadProgress` に置き、時間切れで呼び出し元が `take()` すると、その時点の結果（`read_host_pages` の `on_failure` で起きた時点に載せた失敗したホストと、`on_request` で知った要求中のホストを失敗として）を返し、以後のページは足さない。
  - 保存は `services/storage_paths.py` の `persist_storage_paths`。`apply_entity_states` に `STORAGE_PATH_RULES` と保存の範囲 `moids`（読めたホストと、一覧から消えたホスト）を渡す。範囲の外の行には触れない。消えたホストは範囲にだけ入れて観測に入れないので、変化の行なしで消える。`missing` と、前の行がある `empty` のホストは範囲に入れない（持ち越し）。前の行が無い `empty` は 0 件として時期を進める。`retries`（`_retries` の vCenter の分）を受け取り、読めたホスト・一覧から消えたホスト・読めない状態のホストを外し（`reset` のときはすべて外す）、失敗と持ち越しのホストの回数を 1 増やす。結果は `PathSave`（読めたホストと持ち越したホスト）。`paths_full_read_at`（`{moid: 読み始めの時刻}`）は読めたホストだけ進め、消えたホストと読めないホスト（切断・メンテナンス）を外す。`paths_instance_uuid` が変わったら `reset=True` で 2 つのキーを消す。
  - full の時期は `select_due_hosts`（初めてのホストを moid の順、期限の来たホストを古い順、`_retries` のホストのうち `retry_delay` が過ぎたものを最後に試した時刻の古い順。判定にはジョブの間隔の半分の余裕）。`_retries` はプロセスの中だけ。ホストの一覧を読めた回は、full が 1 台も読めなくても成功として保存する。
  - ホストの状態の遷移ごとの、再試行の記録（`_retries`）・full の時期（`paths_full_read_at`）・途中の結果（`ReadProgress.take()`）の変わり方（PR #640 の指摘で洗い直した。各行にテストがある）。

    | この回のホスト | `_retries` | `paths_full_read_at` | 時間切れのときの途中の結果 |
    |---|---|---|---|
    | 読めた（`ok`） | 外す | 読み始めの時刻にする | `full` に入る |
    | LUN 0 件で前の行が無い（`empty`） | 外す | 読み始めの時刻にする | `full` に入る |
    | 失敗した | 回数を 1 増やし、時刻を新しくする | 変えない | 失敗に入る（起きた時点で載せる） |
    | 持ち越した（`missing`、前の行がある `empty`） | 回数を 1 増やし、時刻を新しくする | 変えない | `full` に入る（保存で持ち越す） |
    | 要求が時間の上限まで返らない | 回数を 1 増やす | 変えない | 失敗に入る（要求中のホスト） |
    | 打ち切り・時間の上限で要求を始めなかった | 変えない | 変えない | どちらにも入らない |
    | 読めない状態（切断・メンテナンスモード・状態を読めない） | 外す（戻った次の回に初めてのホストとして読む） | 外す | 選ばれない |
    | 一覧から消えた | 外す | 外す | 選ばれない（行は消す） |
    | vCenter が入れ替わった（`reset`） | すべて外す | この回に読めたホストだけにする | — |
    | ホストの一覧を読めない回（失敗の回） | 変えない | 変えない | 結果は無い（失敗として記録） |

  - **light（PR E2b。実装での決定は 2.5 の末尾）。** `read_storage_paths` は (a) `select_due(instance_uuid, hosts)` の full、(b) `select_light(instance_uuid, hosts)` から (a) のホストを除いた `HOST_LIGHT_PATHS`（`config.multipathState`）を `read_host_pages`（20 台ずつ、上限は残りの半分）で、(c) `select_requested(instance_uuid, hosts, light)` の full、の順に読む（light の失敗・打ち切りは送出しない）。`ReadProgress` は (a) の前に due を、light の要求ごとに要求中のホストを持ち、`take()` で要求中の light を `light_failed`、要求していない light を `light_skipped` にする。`collectors/storage_path_values.py` の `light_states` が状態を full と同じく正規化し、`plan_light(light, stored, *, ignored, after_full)` が `LightPlan`（`changed`・`mismatched`・`suppressed`、`requested`）を返す（純粋な関数。回数は持たない）。サービスは (a) で `select_due_hosts(..., requested=...)` に持ち越した要求と PDL・APD のイベントのホストを渡して期限の来たホストの後ろに並べ、(c) で `plan_light` の `requested` を返し、時間切れで (c) に届かなかった回は `take()` の light で計画を作り直す。`_load_schedule` で保存済みの `storage.path` のハッシュと PDL・APD のイベントのホスト（`STORAGE_EVENT_TYPES`・`_EVENT_HOST_ROLES` は `BUILTIN_PATTERNS` から作る）を読む。保存は `_light_entities` が名前の一致するパスだけを `lun`・`adapter` を写して作り、`ObservedEntity.keep_unseen={STORAGE_PATH_KEY}`・`carry_over={STORAGE_LUN_KEY}` で渡す。`_remember` が `_light_memory`（`LightMemory`: `requests`・`mismatch`・`after_full`・`ignored`・`light_failed_at`・`light_read_at`・`change_requested_at`・`deferred`）を更新し、消えた・読めないホストと入れ替わりの前の分を外す。`sync_storage_paths` は回ごとに、有効な vCenter に無い `_retries`・`_light_memory` の分を外す。`select_light` は `light_read_at`（最後に light か full でパスの状態を読めた時刻。PR #643 の指摘 2）の古い順に並べ、記録の無いホストを先に、`light_failed_at` のあるホストを後ろ（失敗の時刻の古い順）に並べる。(c) で full も読めたホストは、`persist_storage_paths` が light の観測（`observed_at` は `StoragePathRead.light_observed_at`）を先に `apply_entity_states` してから full を当てる（PR #643 の指摘 1。同じ状態ならハッシュが同じで変化の行は 1 つ）。PR E3: `plan` の中で、`change_requested_at`（light の状態の変化で full を頼んだ時刻の新しい 2 つまで）のうち窓（`change_full_interval(settings)`: full の間隔の 4 分の 1 とジョブの間隔の大きいほう、既定 15 分。判定にジョブの間隔の半分の余裕）の中にあるものが `CHANGE_FULLS_PER_WINDOW`（2）以上のホストを `LightPlan.throttled` に入れ、`requested` から外す（名前の食い違いと PDL・APD のイベントの要求は外さない。変化の行は light で記録する）。`_remember` は `changed & requested` のホストに時刻を足し（`_note_change_request`。新しい 2 つだけ残す）、見送ったホストを `deferred` に入れる（`requests` に残っていれば入れない）。`select_due` は、窓の中の回数が 2 未満になった `deferred` を要求として渡し、full を読めたら `deferred` から外して、その時刻も窓に数える。要求で読む full は `REQUESTED_FULLS_PER_RUN`（50）まで: `select_due_hosts(..., requested_limit=..., urgent=...)` が要求のホストだけを区切り（初めて・期限の来たホストは区切らない）、`urgent`（`_event_hosts` が返す PDL・APD のイベントのホスト → 最後のイベントの時刻。この回の時刻で頭打ち）を要求の先頭に時刻の古い順で並べ、`deferred` は見送った時刻と `requests` の時刻の古いほうで並べる。`select_due` が要求の無い並びとの差で (a) の要求の台数を数え、`select_requested` はその残りの台数まで返す。読めなかった要求は `requests` に持ち越し、台数を警告に残す。再起動の直後（`_light_memory` に vCenter の記録が無い回）は、`_load_schedule(..., restarted=True)` の `_unread_changes` が、`full_interval` の内の `storage.path` の変化の最後の時刻が `paths_full_read_at` より `_read_timeout` を超えて後のホストを返し、`requests` に戻す。`sync_storage_paths_once` は `LightMemory` と `_retries` の写しを変え、`save_under_lock` が通って（commit まで）から `LightMemory.take` で記録に写し戻す。時期の読み込み・読み取り・保存のどこで失敗しても記録は進まず、再起動のあとの最初の回が失敗したら、記録が無いままなので次の回も起こし直す（PR #645 の Codex の指摘）。`_local_mismatches` は、ホストの `localDisk` が None の LUN（`HostPathValues.unknown_local`）を除き、ホストごとの LUN を単位に数える。`_local_mismatches` が、この回に full で保存した `storage.lun` の要素と、開いている `inventory_datastore_devices` の要素を比べ、共有かローカルかの判定が食い違う LUN（ホストが修飾つきでデータストアが修飾なし、またはその逆）を数えて警告に残す（件数だけ）。量と時間は `scripts/measure_storage_paths.py`（合成のデータ。結果は運用ガイド）。前提の確かめは `compare_light_and_full`（`collectors/storage_path_light.py` の `compare_path_names`。件数だけ）。
  - light の側のホストの遷移（レビューの S1 で洗い直した。各行にテストがある）。

    | この回の light のホスト | `light_failed_at` | `light_read_at` | 読み取りの結果 | 次の回の light の並び | テスト |
    |---|---|---|---|---|---|
    | 読めた | 外す | この回の時刻 | `light` | 読んだ時刻の古い順（読んでいないホストより後） | `test_light_order_puts_failed_hosts_last_and_unread_hosts_first`、`test_light_reads_every_host_in_turn_when_only_part_fits_in_a_run` |
    | 要求が失敗した・missingSet | 時刻を新しくする | 変えない | `light_failed` | 後ろ（時刻の古い順） | 同上、`test_job_light_missing_is_a_light_failure` |
    | 要求が時間の上限まで返らない | 時刻を新しくする | 変えない | `light_failed`（`take()`） | 後ろ | `test_timeout_during_the_light_is_saved_with_the_due_full_and_light_failures`、`test_progress_at_a_timeout_in_the_light_keeps_due_and_the_light_in_flight` |
    | 3 台続けて失敗した打ち切りで要求しなかった | 変えない | 変えない | `light_skipped` | 前の回に読めたホストより先（PR #643 の指摘 2 の前は moid の順で、読めたホストと混ざっていた） | `test_job_light_abort_counts_only_the_failed_hosts_as_failures`、`test_hosts_left_by_a_light_abort_are_read_before_the_hosts_read_last_time` |
    | light の上限（残りの半分）で要求しなかった | 変えない | 変えない | `light_skipped` | 同上 | `test_light_uses_at_most_half_of_the_rest_and_requested_full_still_runs` |
    | 外側の時間切れで要求しなかった | 変えない | 変えない | `light_skipped`（`take()`） | 同上 | `test_progress_at_a_timeout_in_the_light_keeps_due_and_the_light_in_flight` |
    | 要求は成功したが応答に無かった | 変えない | 変えない | `light_skipped` | 同上 | `test_job_light_host_absent_from_a_reply_is_skipped_not_failed` |
    | 読めて状態が変わったが、窓の中ですでに 2 回 full を頼んでいる（PR E3） | 外す | この回の時刻 | `light`（変化の行は記録） | 読んだ時刻の古い順 | full を頼まず、`deferred` に入れる。`change_requested_at` は変えない。1 回落ちて戻るだけなら 2 回とも頼む。名前の食い違い・PDL と APD のイベントの要求は別に頼む: `test_one_drop_and_recovery_read_a_full_both_times`、`test_third_change_within_the_window_is_deferred_and_every_change_is_recorded`、`test_change_is_asked_for_a_full_again_once_the_window_has_room`、`test_full_request_window_is_per_host`、`test_name_mismatch_is_not_throttled_by_the_state_change_interval`、`test_event_request_is_not_throttled_by_the_state_change_interval`、`test_full_request_window_allows_the_read_to_start_a_little_after_the_job`。見送った台数には、名前の食い違いで頼んだホストを数えない（`test_host_asked_for_a_full_by_a_name_mismatch_is_not_counted_as_throttled`） |
    | `deferred` にあり、窓の中の回数が 2 未満になった（PR E3） | 外す | この回の時刻 | (a) の要求（上限の内） | — | 1 回だけ full を読み、`deferred` から外して時刻を窓に数える: `test_deferred_full_is_read_once_in_the_first_run_after_the_window_opens` |
    | `deferred` にあり、窓は明けたが要求の上限で読めない（PR E3 のレビュー） | 外す | この回の時刻 | 読まない（次の回の (a) の要求） | — | `deferred` に残る。並びは見送った時刻と `requests` の時刻の古いほう（待つあいだに再び変わっても並びが下がらない）: `test_deferred_hosts_are_read_oldest_first_and_a_new_change_keeps_the_older_time` |
    | 最後の full の後に PDL・APD のイベントがある（PR E3 のレビュー） | 変えない | 変えない | (a) の要求の先頭（上限の内、イベントの時刻の古い順） | — | 持ち越しが上限を埋め続けても次の回に読む。full を読めば合図が消える: `test_event_host_is_read_next_run_even_when_carried_requests_fill_the_cap`、`test_event_hosts_are_read_oldest_event_first_and_carried_requests_are_not_starved`、`test_mass_pdl_on_every_host_finishes_in_the_same_number_of_runs` |
    | 再起動の直後で、変化の行のあとに full を読めていない（PR E3 のレビュー） | 変えない | 変えない | (a) の要求（上限の内） | — | `_unread_changes` で `requests` に戻す。同じ回の (c) で読んだホストは戻さない。再起動でない回は読み直さない: `test_restart_requests_a_full_for_hosts_whose_path_change_has_no_full_after_it`、`test_no_restart_request_without_a_restart` |
    | 再起動のあとの最初の回が失敗した（時期の読み込み・読み取り・保存。PR #645 の指摘） | 変えない | 変えない | 読まない | — | 記録を作らないので、次の回にもう一度 `_unread_changes` から起こし直す。成功した回のあとは起こし直さない: `test_restart_requests_are_rebuilt_when_the_first_run_after_the_restart_fails`、`test_restart_requests_are_not_rebuilt_after_the_first_successful_run` |
    | 保存が失敗した（commit の失敗を含む。PR #645 の指摘） | 変えない | 変えない | 読まない（次の回にもう一度読む） | — | DB と一緒に、要求・見送り・窓の回数・名前の食い違い・light の順・再試行の記録も進めない: `test_a_failed_save_does_not_advance_the_light_memory_or_the_retries` |
    | 要求が上限（1 回 50 台）を超えた（PR E3） | 外す | この回の時刻 | 超えた分は読まない | — | `requests` に持ち越し、次の回の (a) で要求の古い順に上限まで読む。(c) は (a) の要求の残りの台数まで。初めて・期限の来たホストは区切らない: `test_requested_fulls_are_capped_per_run_and_the_rest_are_read_in_later_runs`、`test_carried_requests_read_in_the_run_leave_less_room_for_new_requests`、`test_cap_on_carried_requests_does_not_hold_back_new_or_expired_hosts` |
    | 読めて、頼んだ full も同じ回の (c) で読めた | 外す | この回の時刻 | `light` と `full` | 読んだ時刻の古い順 | light の観測を先に保存してから full を当てる（状態が違えば 2 行、同じなら 1 行）: `test_light_change_is_kept_when_the_requested_full_of_the_same_run_sees_a_recovery`、`test_light_and_requested_full_with_the_same_state_make_one_change_row` |
    | この回に full を読む（(a) に並んだ） | 変えない | この回の時刻（full で読めたら） | light を読まない | 読んだ時刻の順 | `test_job_reads_due_full_first_then_light_then_requested_full`、`test_light_is_not_applied_to_hosts_whose_full_was_read_before_the_light`、`test_a_host_whose_full_was_read_waits_behind_hosts_not_read_for_longer` |
    | 読めない状態（切断・メンテナンスモード） | 外す | 外す | 選ばれない | — | `test_light_failure_records_are_dropped_with_vanished_and_unreadable_hosts`、`test_light_reads_every_host_in_turn_when_only_part_fits_in_a_run`、`test_full_request_window_record_is_bounded_and_dropped_with_the_host`（`change_requested_at`・`deferred` も外す。時刻はホストごとに 2 つまで） |
    | 一覧から消えた | 外す | 外す | 選ばれない | — | 同上 |
    | vCenter が入れ替わった（`reset`） | すべて外す（`requests`・`mismatch`・`after_full`・`ignored` も） | すべて外す | 選ばれない（全ホストが (a)） | — | `test_reset_forgets_every_light_record_of_the_old_vcenter`、`test_light_is_not_read_when_the_vcenter_was_replaced` |
    | 削除・無効にした vCenter | vCenter の分を外す | vCenter の分を外す | — | — | `test_job_forgets_records_of_deleted_and_disabled_vcenters` |

  - ジョブは `storage_paths_sync`（`sync_storage_paths` → `sync_storage_paths_once`）。`sync_storage_paths_once` は `storage_paths_enabled` を見ない（実機の確かめで呼ぶため）。部品は `storage_jobs` の `read_in_thread`・`read_with_connection`・`save_under_lock`・`record_failure`（prefix `paths`）。`main.py` の起動と停止で `start_storage_path_reads`・`shutdown_storage_path_reads`。
  - 返す `StoragePathResult` は件数と分布（`states`・`shapes`。保存した値から数える）と例外の型の名前だけで、名前・パスの名前・デバイス ID は持たない。
  - モックは `mock_storage_paths`（ホストごとに共有の LUN 2 つ〔パス 2 本ずつ〕とローカルの LUN 1 つ〔パス 1 本〕。奇数の 30 分の枠でホスト 1 の vmhba3 のパスが `dead`）。
  - テストは `tests/collectors/test_storage_path_values.py`、`tests/collectors/test_storage_path_reads.py`（直列化と `pathSet` の list を含む）、`tests/collectors/test_storage_path_light.py`（light の読み取り・比べ方・`plan_light`）、`tests/services/test_storage_paths_sync.py`、`tests/services/test_entity_state.py`（範囲の引数）、`tests/test_db_session_migrations.py`、`tests/test_entity_state_api.py`、`tests/test_storage_nfs_not_exported.py`、`tests/services/test_storage_vcsim.py`（vcsim のあるときだけ）。
  - 対応の表の `datastore_name` は、LLM に渡すときは匿名化の対象にする（PR D・G で扱う。計画書 2.4）。出力に渡さないことのテストは、名前の照合（状態の表と変化の表・対応の表・状態を読む関数の名前）と、守る側の入口（LLM・チャット・ダイジェスト・調査資料の出力・通知・調べもの・監査ログ）からの import の推移（AST）の 2 つで確かめ、照合そのものが壊したときに落ちることも確かめる。
- **後続の Issue のための制限:** 今の口では、「値は更新するが、見えない要素は消さない」観測（Issue #562 の軽い読み取り）を表せない（PR E2b で決める）。「一部の対象だけを保存し、ほかの対象の行には触れない」ことは、PR E2a で `apply_entity_states` に足した保存の範囲 `moids` で表せる（引数を渡さない呼び出しは今までどおり、観測に無い対象の行を消す）。E1 の `storage.mount` は、要素ごとの持ち越しを、前の値を観測に入れて `verified_at` を戻す回避策で表した（上の「ホストごとのマウントの状態」）。「特定の対象を、見えない対象の削除から外す」こと（Issue #565 の `ServiceInstance`）は、`apply_entity_states` を変えずに、観測に必ず `ServiceInstance` を持ち越しで入れる形（`ensure_vcenter_entity`）で満たした。

### インシデントのログの写し

Issue #548 で、インシデントにログを紐付ける表 `incident_logs`（移行 `d548a1b2c3d4`）を足した。イベントの写し（`incident_events`）にならう。理由の正本は [インシデント記録の計画書](../plans/2026-11-25-incident-records.md) の 10 章である。

- **外部キー:** インシデントへの外部キーだけを張り（`ON DELETE CASCADE`）、元の `log_records` と `vcenters` には張らない。ログは保持期間（`LOG_RETENTION_DAYS`、既定 7 日）で消えるが、写しは残る。インシデントを消すと（admin の削除、`INCIDENT_RETENTION_DAYS` による削除）、写しも消える。
- **重複の判定:** `log_records` の自然キー（`uq_log_source_position` の列）に `incident_id` を加えた一意制約 `uq_incident_logs_source` で判定する。`log_records` は `sqlite_autoincrement` ではないので、SQLite では消えた行の id が別の行に使われることがある。`incident_logs` 自体は `sqlite_autoincrement` にする（ほかの紐付けの表と同じ）。
- **時刻の確認:** `services/incidents.py` の `copy_log` は、要求の `occurred_at`（または範囲）を、NULL になりえない `effective_at` と比べる。`occurred_at` と比べると、時刻の書かれていないログを紐付けられないため。
- **写す項目:** ホスト・重大度・ログの時刻（`occurred_at`）・取り込みの時刻（`collected_at`）・`effective_at`・本文・vCenter の名前と、元の行の位置。本文は `COPY_TEXT_LIMIT`（2,000 文字）で切り、`message_truncated` を立てる（イベントの写しには無い列。ログの本文は長い行が多く、切ったことを画面で示すため）。ログの型（`pattern_key`）は写さない。アプリ名と施設（syslog の facility）は `log_records` に列が無いので写さない。
- **上限:** 1 件のインシデントに 500 件（`LINK_LIMITS`）。1 件はおよそ 10.5 KB（文字列の列を上限まで、1 文字 3 バイトで数える。本文 2,000 文字で 6 KB、ホスト名 512 文字で約 1.5 KB、`added_by`・vCenter 名・元の行の位置などで約 2.9 KB）なので、最大でおよそ 5 MB になる。
- **紐付けの流れ:** ほかの紐付けと同じく `add_links` を通る（インシデントの行のロック、SAVEPOINT ごとの挿入、一意制約の違反は `already_linked`）。経過の自動の記録は `LINK_NAMES` の「ログ」を使う。
- **出力と LLM:** 写しは、チャットとダイジェストには渡さない。インシデントの LLM の要約（Issue #555）には、本文を除く一部（時刻・種別・重大度と、ホスト・vCenter・紐付けた人のトークン）を送る（`services/llm/incident_llm_material.py` の `incident_logs`）。インシデント単位の調査資料の出力（経過・イベント・通知・ログ）には入る（次の節）。

### インシデントの調査資料の出力

Issue #548 で、インシデント単位の調査資料の出力（`GET /api/incidents/{id}/export`）を足した。理由の正本は [インシデント記録の計画書](../plans/2026-11-25-incident-records.md) の 11 章である。

- **モジュール:** 生成は `services/incident_export.py` の `generate_incident_export`。タイムラインの出力（`services/incident_timeline_export.py`）と、無害化（`code_span`・`note_block`）・時刻の書式（`format_time`・`csv_time`）・CSV・JSON・ZIP の書き出し・`ExportResultTooLarge` を `services/investigation_export_format.py` で共有する。`time_zone` の検査と添付の応答（スレッドでの生成、取り消し時の枠の扱い、アプリのログ）は `api/investigation_export.py` で共有する。外から来た文字列の規則を変えるときは、この共有のモジュールだけを直す。
- **読み込みとスレッド:** ルーターは `read_incident_detail` で読んだ行を `IncidentDetail`（Pydantic）に移してから、`asyncio.to_thread` で生成する。ORM の行をスレッドに渡すと、遅延読み込みや閉じたセッションで落ちる。SQLite の tz の無い時刻は `UtcDateTime` が UTC にそろえる。
- **同時実行の枠:** `api/investigation_export.py` の `incident_export_slot`（`INCIDENT_EXPORT_CONCURRENCY`、プロセスごとに 2 つ）を、詳細を読む前に待たずに取る。空きが無ければ 503 と `Retry-After: 5`。取った枠はルーターの `ExitStack` に入れて `run_export` に渡すので、要求が取り消されてもスレッドの生成が終わるまで返さない。
  - 上限いっぱいのインシデント（詳細の JSON 32 MB）では、ZIP の生成 1 本の山が約 96 MB・約 0.8 秒だった。レート制限（`_RATE_LIMITED_PATTERNS` の `incident_timeline_view`）は IP ごとに数えるので、同時の数はこの枠で抑える。
  - 経過の自動の記録には件数の上限が無いので、読み込む量と報告書（Markdown も経過を切らない）の大きさにも上限は無い。上限の決まっている写し・メモ・要約だけでおよそ 28 MB になる。
  - `timeline_aggregation_slot` は使わない。チャット・タイムライン・案 10 の出力で共有の 1 つのカウンタなので、使うとタイムラインの自動の読み直しや案 10 の出力と取り合い、503 になる。
- **DB の接続:** 詳細を Pydantic の値に移したあと、生成の前に `session.commit()` で接続をプールに返す。生成は数百ミリ秒〜1 秒かかり、そのあいだ接続を握るとプール（既定 5 + 10）が埋まるため。
- **診断の結果:** 報告書の表には、実行の時刻・コマンドの表題・ホスト名・結果・終了コード・エラーの区分を出す。`incident.json` には `DIAGNOSTIC_RUN_FIELDS` の列（実行の ID、`command_ref`、`product`、`finished_at`、`run_by` も含む）が入る。出力・コマンドライン・引数・接続先はどちらにも入れない（案 9 の計画書の 10 章）。列を足すときは、この一覧と計画書を一緒に直す。
- **テスト:** `tests/test_incident_export_api.py`。主な形は SQLite と PostgreSQL の両方で流す（CI の data-postgres に載せた）。

## 4. 依存関係（概略）

```mermaid
flowchart LR
  routes[api_routes] --> deps[get_session]
  routes --> services[services]
  services --> db[db_models_session]
  routes --> schemas[api_schemas]
```

## 5. 次フェーズ（本書の拡張候補）

- `collectors/*` と `services/ingestion.py` の収集パイプライン詳細
- `jobs/scheduler.py` とジョブID/ログの対応表
- LLMまわり（`services/llm_*`）の設定とトレース
