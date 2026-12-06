# vCenter Event Assistant UI/UX 評価レポート

評価日: 2026-12-06　／　対象: vCenter Event Assistant（ブランチ t-m0riyama/ui-refine、コミット 8eeeb97a 時点のビルド）

## 1. 結論

指摘は 19 件（重大 0・高 3・中 10・低 6）。重大に当たるもの（業務の継続を妨げる・データを失う）は見つからなかった。

優先して直したいのは、**エラーと読み込み中の伝え方**に関する 4 件（UX-001・002・003・004）。入力の誤りでサーバーの JSON が出る、具体的な理由が「時間をおいて」に置き換わる、取得の失敗や読み込み中が「0 件」に見える、という問題で、障害調査の場面で判断を誤らせるおそれがある。どれも `frontend/src/api.ts` のエラー文の組み立てと、一覧の状態の持ち方に原因が集まっている。

次に、**WCAG 2.2 AA に適合しない箇所**（UX-007 コントラスト、UX-008 ダークのモック帯、UX-009 設定のサブタブ、UX-019 添付欄）。いずれも既存のトークンや属性の差し替えで直せる。

## 2. 評価の方法

- 環境: メモリ DB の監査用サーバー 2 台（:9411 = MOCK_MODE＋スクリーンショット用シード＋診断有効、:9412 = 空の DB）、Chromium（Playwright 1.65.1）、axe-core（@axe-core/playwright）。本番・実データには接続していない。製品のソースコードは変更していない（8 章の git status）。
- 画面: ログイン、メインタブ 9 画面（概要・イベント・ログ・グラフ・ダイジェスト・通知履歴・チャット・タイムライン・インシデント）、設定のサブタブ 10 画面（一般・vCenter・スコアルール・イベント種別ガイド・アラート・プラグイン・診断・ユーザー・認証ディレクトリ・チャット）の計 20 画面。
- 巡回: 20 画面 × 3 解像度 × 明暗 2 テーマ（計 120 回）でスクリーンショット・axe-core・寸法の計測を行い、空の DB でも 1440×900 で 19 画面を確認した（空の DB では診断が無効のため表示されない）。
- 状態: 読み込み中・処理失敗（HTTP 500・通信断）・入力エラー・処理成功・セッション切れは、Playwright の route で API の応答を差し替えて再現した（accessibility/states.json）。
- 業務シナリオ: イベントをインシデントに追加、概要からタイムラインの手掛かりへ、インシデントを開く、設定の vCenter を開く、の 4 つで操作回数を数えた（accessibility/scenarios.json）。
- 画面一覧と状態ごとの確認範囲は 2.1 の表のとおり（確認していない組み合わせは「未検証」）。
- 基準: Nielsen の 10 原則、WCAG 2.2 AA、docs/design/design-ui-ux.md、業務効率、視認性、誤操作防止、回復性、日本語表記の一貫性。
- 区別: 各指摘の「根拠の種類」は、自動検査・計測・設計文書の規則に照らしたものを「客観」、評価者の判断を含むものを「主観」とした。

### 2.1 画面一覧と状態の確認範囲

| 画面 | 通常 | データなし | 読み込み中 | 処理成功 | 処理失敗 | 入力エラー |
|---|---|---|---|---|---|---|
| ログイン | 確認済: screenshots/screens/login_1440_light.png | 該当なし | 未検証 | 確認済: 全手順の前提（ログイン後の画面） | 未検証 | 確認済: S10 |
| 概要 | 確認済: screenshots/screens/summary_1440_light.png | 確認済: screenshots/empty/summary_1440_light.png | 確認済: S02（初回表示の全体） | 該当なし | 未検証 | 該当なし |
| イベント | 確認済: screenshots/screens/events_1440_light.png | 確認済: screenshots/empty/events_1440_light.png | 確認済: S01 | 確認済: S13（運用メモ）・シナリオ A（インシデントに追加） | 確認済: S03・verify-ux004-ux019.json | 未検証 |
| ログ | 確認済: screenshots/screens/logs_1440_light.png | 確認済: screenshots/empty/logs_1440_light.png | 未検証 | 未検証 | 確認済: S04（通信断） | 未検証 |
| グラフ | 確認済: screenshots/screens/metrics_1440_light.png | 確認済: screenshots/empty/metrics_1440_light.png | 未検証 | 未検証 | 未検証 | 未検証 |
| ダイジェスト | 確認済: screenshots/screens/digests_1440_light.png | 確認済: screenshots/empty/digests_1440_light.png | 未検証 | 未検証 | 未検証 | 未検証 |
| 通知履歴 | 確認済: screenshots/screens/alerts-history_1440_light.png | 確認済: screenshots/empty/alerts-history_1440_light.png | 未検証 | 未検証 | 未検証 | 該当なし |
| チャット | 確認済: screenshots/screens/chat_1440_light.png | 確認済: screenshots/empty/chat_1440_light.png | 未検証 | 未検証 | 未検証 | 未検証 |
| タイムライン | 確認済: screenshots/screens/timeline_1440_light.png | 確認済: screenshots/empty/timeline_1440_light.png | 未検証 | 確認済: シナリオ B（手掛かりを見る） | 未検証 | 未検証 |
| インシデント | 確認済: screenshots/screens/incidents_1440_light.png | 確認済: screenshots/empty/incidents_1440_light.png | 未検証 | 確認済: シナリオ C（詳細を開く） | 未検証 | 未検証 |
| 設定 › 一般 | 確認済: screenshots/screens/settings-general_1440_light.png | 確認済: screenshots/empty/settings-general_1440_light.png | 未検証 | 未検証 | 未検証 | 未検証 |
| 設定 › vCenter | 確認済: screenshots/screens/settings-vcenters_1440_light.png | 確認済: screenshots/empty/settings-vcenters_1440_light.png | 未検証 | 未検証（追加・接続テストは名前解決の失敗で 400。UX-002） | 確認済: S05・S11・S12 | 確認済: S06・S07 |
| 設定 › スコアルール | 確認済: screenshots/screens/settings-score-rules_1440_light.png | 確認済: screenshots/empty/settings-score-rules_1440_light.png | 未検証 | 未検証 | 未検証 | 未検証 |
| 設定 › イベント種別ガイド | 確認済: screenshots/screens/settings-event-type-guides_1440_light.png | 確認済: screenshots/empty/settings-event-type-guides_1440_light.png | 未検証 | 未検証 | 未検証 | 未検証 |
| 設定 › アラート | 確認済: screenshots/screens/settings-alerts_1440_light.png | 確認済: screenshots/empty/settings-alerts_1440_light.png | 未検証 | 未検証 | 未検証 | 確認済: シナリオ E |
| 設定 › プラグイン | 確認済: screenshots/screens/settings-plugins_1440_light.png | 確認済: screenshots/empty/settings-plugins_1440_light.png | 未検証 | 未検証 | 未検証 | 未検証 |
| 設定 › 診断 | 確認済: screenshots/screens/settings-diagnostics_1440_light.png | 未検証（空の DB のサーバーでは診断が無効で表示されない） | 未検証 | 未検証 | 未検証 | 未検証 |
| 設定 › ユーザー | 確認済: screenshots/screens/settings-users_1440_light.png | 確認済: screenshots/empty/settings-users_1440_light.png | 未検証 | 未検証 | 未検証 | 確認済: S09・シナリオ F |
| 設定 › 認証ディレクトリ | 確認済: screenshots/screens/settings-directories_1440_light.png | 確認済: screenshots/empty/settings-directories_1440_light.png | 未検証 | 未検証 | 未検証 | 未検証 |
| 設定 › チャット | 確認済: screenshots/screens/settings-chat_1440_light.png | 確認済: screenshots/empty/settings-chat_1440_light.png | 未検証 | 未検証 | 未検証 | 未検証 |

「S01」などは accessibility/states.json、「シナリオ A」などは accessibility/scenarios.json の ID。通常の画面は 3 解像度 × 明暗の 6 枚ずつ。

## 3. 自動検査の結果（axe-core）

| ルール | 1440 ライト | 1440 ダーク | 1366 ライト | 1920 ライト |
|---|---|---|---|---|
| color-contrast | 69 | 43 | 69 | 69 |
| label | 1 | 1 | 1 | 1 |
| aria-allowed-attr | 100 | 100 | 100 | 100 |

数値は全画面の違反ノード数の合計（同じ部品が画面ごとに数えられる）。詳細は accessibility/axe/ と accessibility/sweep-seed.json。横スクロールは全 120 回の巡回で 0 回。

## 4. 指摘の一覧

| ID | 重要度 | 根拠 | 概要 | 難易度 |
|---|---|---|---|---|
| UX-001 | 高 | 客観 | 入力エラーのときにサーバーの生の JSON（英語）がそのまま表示される | 中 |
| UX-002 | 高 | 客観 | サーバーが返した具体的な理由（ホスト名を解決できない等）が「時間をおいて再度お試しください」に置き換わる | 低 |
| UX-004 | 高 | 客観 | 一覧の取得に失敗しても「全 0 件・該当なし」と表示され、再試行の手段がない | 中 |
| UX-003 | 中 | 客観 | 読み込み中に「全 0 件」「条件に一致するイベントはありません」と表示され、空の結果と区別できない | 中 |
| UX-005 | 中 | 客観 | 接続テストに実行中の表示がなく、結果はブラウザの alert() に JSON で出る | 中 |
| UX-006 | 中 | 客観 | 通信が切れたときのメッセージが「Failed to fetch」（英語）のまま | 低 |
| UX-007 | 中 | 客観 | 青い文字・成功の文字にコントラスト 4.5:1 未満の色が使われている | 低 |
| UX-008 | 中 | 客観 | ダークテーマでモックモードの帯が明るい地に薄い文字になり、ほぼ読めない（1.98:1） | 低 |
| UX-009 | 中 | 客観 | 設定のサブタブが button に aria-selected を付けており、選択中であることが支援技術に伝わらない | 低 |
| UX-010 | 中 | 客観 | 横幅に余裕があっても「インシデント」「設定」が「…」の中に隠れる（タブ行の幅が 1200px で頭打ち） | 低〜中（タブ行の配置の変更。ヘッダーとの揃えの確認が要る） |
| UX-011 | 中 | 主観 | イベント一覧の 1 行が高く（120〜157px）、1366×768 で全体が見える行は 2 行だけ | 中 |
| UX-014 | 中 | 客観 | 入力の検証の方式が画面ごとに違い、理由の出る位置と言語が揃っていない | 中 |
| UX-015 | 中 | 客観 | 削除・無効化の確認がブラウザ標準の confirm で、対象の名前と影響が書かれていない | 中 |
| UX-012 | 低 | 客観 | vCenter 一覧の「有効」列の「はい」が 1 文字ずつ改行される | 低 |
| UX-013 | 低 | 客観 | 同じ意味の語の表記が画面によって違う（全て／すべて、閾値／しきい値、英語の絞り込み など） | 低 |
| UX-016 | 低 | 主観 | データが無いとき（vCenter 0 台）に、次にすべき操作が示されない | 低 |
| UX-017 | 低 | 主観 | ログインに失敗した後、フォーカスがページの先頭（body）に戻る | 低 |
| UX-018 | 低 | 客観 | 操作部品の高さが設計方針の 44px を下回るものが多い（タイムライン以外を 44px に統一する） | 中 |
| UX-019 | 低 | 客観 | チャットの添付用のファイル入力が、見えないのに Tab で止まり、名前もない | 低 |

## 5. 指摘の詳細

### UX-001 入力エラーのときにサーバーの生の JSON（英語）がそのまま表示される

- **重要度**: 高　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 中
- **対象画面**: 設定 › vCenter（登録フォーム）
- **再現手順**:
  1. admin でログインする
  2. 「…」→「設定」→「vCenter」を開く
  3. 何も入力せずに「追加」を押す（またはポートに 99999 を入れて追加する）
- **期待する動作**: 未入力・範囲外の項目が分かり、日本語で直し方が示される。該当する入力欄に印が付く。
- **実際の動作**: エラー帯に {"detail":[{"type":"string_too_short","loc":["body","name"],"msg":"String should have at least 1 character",...}]} がそのまま出る。入力欄の aria-invalid は 0 件。
- **影響**: どの欄を直せばよいか読み取れず、登録作業が止まる。英語と内部の項目名（username など）を利用者が読み解く必要がある。
- **評価基準**: Nielsen 9: エラーの認識・診断・回復を助ける／Nielsen 2: システムと実世界の一致／WCAG 2.2 3.3.1 エラーの特定／WCAG 2.2 3.3.3 エラー修正の提案／日本語表記の一貫性
- **根拠**: accessibility/states.json（S06, S07）／frontend/src/api.ts:149-170（422 で detail が配列のときは本文 text をそのまま返す。formatValidationDetail は download のときだけ使われる）
- **改善案**: (1) 登録フォームの必須項目に required と送信前の検証を付け、項目ごとに日本語の理由を出す。(2) responseErrorMessage で 422 の配列 detail を常に formatValidationDetail で「項目: 理由」に整え、項目名を画面のラベルに対応付ける。(3) 該当欄に aria-invalid と .invalid を付け、理由を aria-describedby で結ぶ（設計文書 1.5「エラー状態」の方針どおり）。
- **改善前後の比較**: 改善前 `screenshots/states/S06-input-vcenter-empty_after.png`、改善案 `proposals/P-UX-001_validation.png`
- **関連するソース**: frontend/src/api.ts（responseErrorMessage, formatValidationDetail）、frontend/src/panels/settings/VCentersPanel.tsx:94-112（追加の処理）、frontend/src/styles/forms.css（.invalid）
- **受け入れ条件**:
  - [ ] 空のまま「追加」を押すと、表示名・ホスト・ユーザー・パスワードの各欄の下に日本語の理由が出て、各欄に aria-invalid="true" が付く
  - [ ] ポートに 99999 を入れると「ポートは 1〜65535 で入力してください」相当の日本語が出る
  - [ ] どの画面でも、エラー帯に "detail" や "loc" などの JSON の文字列が出ない（422 を返す API を対象に単体テストで確認）
- **スクリーンショット**: `screenshots/states/S06-input-vcenter-empty_after.png`、`screenshots/states/S07-input-vcenter-port_after.png`

### UX-002 サーバーが返した具体的な理由（ホスト名を解決できない等）が「時間をおいて再度お試しください」に置き換わる

- **重要度**: 高　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 低
- **対象画面**: 設定 › vCenter（追加・接続テスト）
- **再現手順**:
  1. 設定 › vCenter で、名前解決できないホスト（例: audit-demo.invalid）を入れて「追加」を押す
  2. 一覧の「接続テスト」を押す（今回の環境では mock.vcenter.local が名前解決できず同じ結果）
- **期待する動作**: 「ホスト名を解決できません: audit-demo.invalid」のように原因が分かり、ホスト名の見直しへ誘導される。
- **実際の動作**: （スクリーンショットのファイル名 S11-success-vcenter-add は「成功を確かめる手順」の意で、実際の結果は失敗。）API は 400 {"detail":"host could not be resolved: audit-demo.invalid"} を返すが、画面には「リクエストに失敗しました。時間をおいて再度お試しください。」とだけ出る。
- **影響**: 入力の誤りなのに「待てば直る」と読めるため、再試行を繰り返して時間を失う。障害時の接続確認で原因の切り分けができない。
- **評価基準**: Nielsen 9: エラーの認識・診断・回復を助ける／Nielsen 1: システム状態の可視化／WCAG 2.2 3.3.3 エラー修正の提案／障害発生時の回復性
- **根拠**: accessibility/connection-test-dialog.json（応答本文）／frontend/src/api.ts:149-170（400 は download のとき以外 GENERIC_API_ERROR）
- **改善案**: 400 で detail が文字列のときはその内容を使う（422 と同じ扱い）。英語の detail はサーバー側で日本語にするか、X-VEA-Error-Code に対応する日本語の文言を画面側に持つ。「時間をおいて」は 5xx・429・通信断のときだけに限る。
- **改善前後の比較**: 改善前 `screenshots/states/S11-success-vcenter-add_after.png`、改善案 `proposals/P-UX-002_error-reason.png`
- **関連するソース**: frontend/src/api.ts（responseErrorMessage）、サーバー側の vCenter 追加・接続テストの API（detail の文言）
- **受け入れ条件**:
  - [ ] 名前解決できないホストで追加すると、ホスト名を見直すよう促す日本語の文言が出る
  - [ ] 「時間をおいて再度お試しください」は 5xx・429・通信断のときにだけ出る（単体テストで 400/422/500 を区別して確認）
- **スクリーンショット**: `screenshots/states/S11-success-vcenter-add_after.png`、`screenshots/states/S12-success-connection-test_after6s.png`

### UX-004 一覧の取得に失敗しても「全 0 件・該当なし」と表示され、再試行の手段がない

- **重要度**: 高　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 中
- **対象画面**: イベント（ほかの一覧も同じ作りの可能性。未検証）
- **再現手順**:
  1. イベント一覧の API が HTTP 500 を返すようにする（route で再現）
  2. 「イベント」タブを開く
  3. API を正常に戻し、「概要」→「イベント」とタブを往復する
- **期待する動作**: 取得に失敗したことと、再試行の操作が一覧の位置に示される。件数は 0 と断定しない。API が戻れば再取得で回復する。
- **実際の動作**: 上部に「リクエストに失敗しました。時間をおいて再度お試しください。」が出る一方、一覧は「全 0 件」「条件に一致するイベントはありません」。再試行ボタンは 0 件。API を戻した後にタブを往復しても /api/events への要求は 0 回で、同じ表示のまま。表示件数を 100 に変えると要求が出て 14 行が表示された（回復の手段が条件の変更しかない）。
- **影響**: 障害時に「イベントが 0 件」と読み違える。回復には条件を変える必要があり（ページの再読み込みは未確認）、その手順が画面から分からない。
- **評価基準**: Nielsen 9: エラーからの回復／Nielsen 1: システム状態の可視化／障害発生時の回復性
- **根拠**: accessibility/states.json（S03）／accessibility/verify-ux004-ux019.json（タブ往復の要求数 0、表示件数の変更後 14 行）
- **改善案**: 失敗した一覧は件数を「—」にし、一覧の位置に「イベントを取得できませんでした」と「再試行」ボタンを出す。前回の取得結果があれば残し、古いことを示す。タブを開き直したときに失敗状態なら再取得する。
- **改善前後の比較**: 改善前 `screenshots/states/S03-error-500-events_after.png`、改善案 `proposals/P-UX-003_loading-error.png`
- **関連するソース**: frontend/src/hooks/useEventsPanelController.ts:150-190、frontend/src/panels/events/EventsPanel.tsx、frontend/src/App.tsx（app-error-banner）
- **受け入れ条件**:
  - [ ] 取得に失敗したとき、一覧に「全 0 件」と「条件に一致するイベントはありません」が出ない
  - [ ] 一覧の位置に「再試行」が出て、API が戻った後に押すと一覧が表示される
  - [ ] E2E で 500 → 回復の流れを確認する
- **スクリーンショット**: `screenshots/states/S03-error-500-events_after.png`、`screenshots/states/S03-error-500-events_recover-tab-switch.png`、`screenshots/states/S03-error-500-events_recover-page-size.png`

### UX-003 読み込み中に「全 0 件」「条件に一致するイベントはありません」と表示され、空の結果と区別できない

- **重要度**: 中　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 中
- **対象画面**: イベント
- **再現手順**:
  1. イベント一覧の API の応答に 4 秒の遅延を入れる（Playwright の route で再現）
  2. 「イベント」タブを開き、0.8 秒後の表示を見る
- **期待する動作**: 読み込み中であることが分かる（「読み込み中…」やスケルトン、aria-busy）。件数は確定するまで出さない。
- **実際の動作**: 「全 0 件」と「条件に一致するイベントはありません」が出る。aria-busy・role=progressbar などの要素は 0 件。
- **影響**: 回線やサーバーが遅いとき、障害調査中に「イベントは無い」と誤って判断するおそれがある。
- **評価基準**: Nielsen 1: システム状態の可視化／WCAG 2.2 4.1.3 ステータスメッセージ（読み込み中が支援技術に伝わらない）／情報の視認性
- **根拠**: accessibility/states.json（S01）／frontend/src/components/Pagination.tsx:38（loading のとき「読み込み中…」を出す仕組みがある）／frontend/src/panels/events/EventsPanel.tsx:76-86, 169-171（loading を渡しておらず、行が 0 なら空の文言を出す）
- **改善案**: useEventsPanelController に読み込み中の状態を持たせ、Pagination の loading に渡す。読み込み中は空の文言の代わりに「読み込み中…」と行のスケルトンを出し、一覧に aria-busy="true" を付ける。ログ・通知履歴など同じ作りの一覧にも同じ規則を当てる。
- **改善前後の比較**: 改善前 `screenshots/states/S01-loading-events_during.png`、改善案 `proposals/P-UX-003_loading-error.png`
- **関連するソース**: frontend/src/hooks/useEventsPanelController.ts、frontend/src/panels/events/EventsPanel.tsx、frontend/src/components/Pagination.tsx
- **受け入れ条件**:
  - [ ] API の応答を遅らせたとき、「全 0 件」と空の文言が出ず「読み込み中…」が出る
  - [ ] 読み込み中の一覧に aria-busy="true" が付き、完了で外れる
- **スクリーンショット**: `screenshots/states/S01-loading-events_during.png`

### UX-005 接続テストに実行中の表示がなく、結果はブラウザの alert() に JSON で出る

- **重要度**: 中　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 中
- **対象画面**: 設定 › vCenter（接続テスト）
- **再現手順**:
  1. 設定 › vCenter の一覧で「接続テスト」を押す
  2. 1.5 秒後の画面を見る
- **期待する動作**: ボタンが「テスト中…」になり二重押しできない。結果は行の近くに日本語で出る（成功・失敗・推奨事項）。
- **実際の動作**: 1.5 秒後もボタンや画面に変化がない（今回の応答は 400。到着までの時間は計測していないが、6 秒後にはエラー帯が出ていた）。成功時は alert(JSON.stringify(r, null, 2)) で生の JSON を出す実装（ソースで確認。成功の画面は今回の環境では未検証）。
- **影響**: 押せたのか分からず連打を招く。結果の JSON を読み解く必要がある。alert() は画面全体を止める。
- **評価基準**: Nielsen 1: システム状態の可視化／Nielsen 8: 美的で最小限のデザイン／既存のデザインシステムとの整合（dialog.css のダイアログがある）／誤操作防止
- **根拠**: accessibility/connection-test-dialog.json／frontend/src/panels/settings/VCentersPanel.tsx:140-157
- **改善案**: 実行中はボタンを無効にして「テスト中…」と示す。結果は行の下にステータス（role="status"）で「接続できました（vCenter 8.0.x）」「接続できません: 理由」と日本語で出し、SSL 検証の推奨も同じ場所に添える。
- **改善前後の比較**: 改善前 `screenshots/states/S12-success-connection-test_after.png`、改善案 `proposals/P-UX-005_connection-test.png`
- **関連するソース**: frontend/src/panels/settings/VCentersPanel.tsx（test）
- **受け入れ条件**:
  - [ ] 接続テストの実行中はボタンが無効で「テスト中…」と表示される
  - [ ] 結果が alert() ではなく行の近くに日本語で出て、スクリーンリーダーに読み上げられる（role="status"）
- **スクリーンショット**: `screenshots/states/S12-success-connection-test_after.png`

### UX-006 通信が切れたときのメッセージが「Failed to fetch」（英語）のまま

- **重要度**: 中　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 低
- **対象画面**: 全画面（ログで確認）
- **再現手順**:
  1. すべての API を通信断にする（route.abort）
  2. 「ログ」タブを開く
- **期待する動作**: 「サーバーに接続できません。ネットワークを確認してください」のような日本語。
- **実際の動作**: エラー帯に「Failed to fetch」、別の帯に「収集状況を更新できません: Failed to fetch」。一覧は「全 0 件」。
- **影響**: 障害時に原因（通信断か、サーバー停止か）が分からず、回復の判断が遅れる。
- **評価基準**: Nielsen 9／日本語表記の一貫性／障害発生時の回復性
- **根拠**: accessibility/states.json（S04）／frontend/src/utils/errors.ts:4-6（Error.message をそのまま返す）
- **改善案**: fetch の TypeError を api.ts で捕まえ、日本語の通信断メッセージを持つ ApiError に変換する。toErrorMessage でも TypeError を日本語に置き換える。
- **改善前後の比較**: 改善前 `screenshots/states/S04-error-network_after.png`、改善案 `proposals/P-UX-006_network-error.png`
- **関連するソース**: frontend/src/api.ts（send）、frontend/src/utils/errors.ts
- **受け入れ条件**:
  - [ ] 通信断のとき、画面のどこにも「Failed to fetch」が出ず、日本語の通信断メッセージが出る
- **スクリーンショット**: `screenshots/states/S04-error-network_after.png`

### UX-007 青い文字・成功の文字にコントラスト 4.5:1 未満の色が使われている

- **重要度**: 中　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 低
- **対象画面**: 概要、イベント、通知履歴、インシデント、ダイジェスト、全画面のメインタブ・設定のサブタブ（選択中）
- **再現手順**:
  1. 各画面を明暗の両テーマで開き、axe-core（wcag2a/aa, 21a/aa, 22aa）を実行する
- **期待する動作**: 設計文書 1.3 の下限（文字と地は明暗の両テーマで 4.5:1）を満たす。
- **実際の動作**: axe の color-contrast 違反（1440・明暗、計測値）: 行内リンク .timeline-link #007aff/白 4.01、要対処の行の上 3.5、選択中のタブ文字 #007aff/#f7f8fa 3.78（ダーク #0a84ff/#2c2c2e 3.82）、通知履歴の「成功」#34c759/白 2.21、ダイジェストの選択中の絞り込み 3.55（ダーク 3.74）。
- **影響**: 弱視の利用者や明るい環境で、リンクや選択中のタブが読みにくい。「成功」は特に読みにくい。
- **評価基準**: WCAG 2.2 1.4.3 コントラスト（最低限）／既存のデザインシステムとの整合（1.3 は文字に --color-success-text 等を使う方針）
- **根拠**: accessibility/axe/seed/*_1440_light.json, *_1440_dark.json（color-contrast）／frontend/src/styles/base.css:34-41（.timeline-link の color: var(--color-primary)）／frontend/src/App.css:382-385（.settings-subtabs button.active）／frontend/src/panels/alerts/AlertHistoryPanel.css:92-95（.success-tag に --color-success）
- **改善案**: 文字に使う青は既存の --color-primary-dark（ライト #005ecb、ダーク #409cff）に、成功の文字は --color-success-text に替える。計算値はライト 6.06（白）/5.71（#f7f8fa）/5.29（#ffebea）、ダーク 4.92（#2c2c2e）/5.46（#331f20）/4.82（#192f47）、成功 6.6（白）。colorContrast.test.ts にこれらの組を足す。
- **改善前後の比較**: 改善前 `screenshots/screens/events_1440_light.png`、改善案 `proposals/P-UX-007_text-contrast.png`
- **関連するソース**: frontend/src/styles/base.css、frontend/src/App.css、frontend/src/panels/alerts/AlertHistoryPanel.css、frontend/src/panels/digests/DigestsPanel（選択中のボタン）、frontend/src/styles/colorContrast.test.ts
- **受け入れ条件**:
  - [ ] 全画面・明暗の両テーマ・3 解像度で axe の color-contrast 違反が 0 件
  - [ ] colorContrast.test.ts に .timeline-link・選択中のタブ・成功タグの組が加わり通る
- **スクリーンショット**: `screenshots/screens/events_1440_light.png`、`screenshots/screens/alerts-history_1440_light.png`

### UX-008 ダークテーマでモックモードの帯が明るい地に薄い文字になり、ほぼ読めない（1.98:1）

- **重要度**: 中　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 低
- **対象画面**: 全画面のヘッダー（MOCK_MODE=1 のとき）
- **再現手順**:
  1. MOCK_MODE=1 のサーバーにダークテーマで入る
- **期待する動作**: ダークの地に合った背景で 4.5:1 以上。
- **実際の動作**: 背景が #f2f2f7、文字が #aeaeb2 で 1.98:1（axe 計測値）。
- **影響**: デモ・検証環境で「外部に接続しない」という重要な注意が読めない。本番（モックなし）では出ない。
- **評価基準**: WCAG 2.2 1.4.3／既存のデザインシステムとの整合（未定義のトークン）
- **根拠**: accessibility/axe/seed/*_dark.json（.mock-mode-banner）／frontend/src/App.css:51-59（background: var(--color-fill-secondary, #f2f2f7)。--color-fill-secondary は variables.css に定義がなく、代替値が両テーマで使われる）
- **改善案**: 背景を既存の --color-background-secondary に替える（ダーク #2c2c2e で 6.3:1、ライトは #f7f8fa で見た目はほぼ同じ）。未定義のトークンを参照している箇所がほかにないか、CSS のトークン検査を追加する。
- **改善前後の比較**: 改善前 `screenshots/screens/settings-alerts_1366_dark.png`、改善案 `proposals/P-UX-008_mock-banner-dark.png`
- **関連するソース**: frontend/src/App.css（.mock-mode-banner）、frontend/src/styles/variables.css
- **受け入れ条件**:
  - [ ] ダークテーマで .mock-mode-banner の axe color-contrast 違反が 0 件
  - [ ] variables.css に定義のない var(--color-*) の参照が 0 件（検査で確認）
- **スクリーンショット**: `screenshots/screens/settings-alerts_1366_dark.png`

### UX-009 設定のサブタブが button に aria-selected を付けており、選択中であることが支援技術に伝わらない

- **重要度**: 中　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 低
- **対象画面**: 設定の全サブタブ
- **再現手順**:
  1. 「設定」を開き、axe-core を実行する
- **期待する動作**: 選択中のサブタブが読み上げで分かる（メインタブと同じく aria-current="page"、またはタブの役割一式）。
- **実際の動作**: axe の aria-allowed-attr 違反が設定の各画面で 10 件（サブタブの数）。role のない button に aria-selected は使えない。
- **影響**: スクリーンリーダーの利用者が、いまどの設定を開いているか分からない。
- **評価基準**: WCAG 2.2 4.1.2 名前・役割・値／既存のデザインシステムとの整合（メインタブは aria-current="page"）
- **根拠**: accessibility/axe/seed/settings-*_1440_light.json（aria-allowed-attr）／frontend/src/App.tsx:461-475
- **改善案**: aria-selected を aria-current="page" に替える（MainTabNavigation と同じ規則）。役割を tab にするなら tablist・tabpanel・矢印キーの操作まで揃える必要があり、変更が大きい。
- **改善前後の比較**: 改善前 `screenshots/screens/settings-general_1440_light.png`、改善案 `proposals/P-UX-009_subtab-aria.png`
- **関連するソース**: frontend/src/App.tsx（settings-subtabs）、frontend/src/components/MainTabNavigation.tsx（参考）
- **受け入れ条件**:
  - [ ] 設定の全サブタブで axe の aria-allowed-attr 違反が 0 件
  - [ ] 選択中のサブタブに aria-current="page" が付く
- **スクリーンショット**: `screenshots/screens/settings-general_1440_light.png`

### UX-010 横幅に余裕があっても「インシデント」「設定」が「…」の中に隠れる（タブ行の幅が 1200px で頭打ち）

- **重要度**: 中　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 低〜中（タブ行の配置の変更。ヘッダーとの揃えの確認が要る）
- **対象画面**: 全画面のメインタブ
- **再現手順**:
  1. 1920×1080・1440×900・1366×768 で任意の画面を開く
  2. 「…」→「設定」を開く
- **期待する動作**: 主要な業務タブが見えている。隠れたタブを開いているときは、その名前が見える。
- **実際の動作**: 3 解像度とも直接見えるタブは「概要〜タイムライン」の 8 つ。本体の幅が 1200px（App.css）で頭打ちのため、タブ行の幅は 1104px で止まり、1920px でも左右に余白が残ったまま 2 つが折りたたまれる。10 タブを並べるのに要る幅は 1267px（計測値）。「…」はすでに横幅によらず常に表示され、隠れたタブの判定も行の幅で計測している（MainTabNavigation.tsx）。設定を開くと「…」に下線が付くだけで、表示テキストは空（aria-label は「タブを切り替え（現在: 設定）」）。設定の vCenter までは 3 クリック。
- **影響**: インシデント記録と設定へ毎回 2 クリック以上かかる。いまどの画面にいるかが見た目で分からない。
- **評価基準**: Nielsen 1: システム状態の可視化／Nielsen 6: 記憶より認識／業務効率および操作回数
- **根拠**: accessibility/scenarios.json（D-reach-settings）／accessibility/measure-ux010-tabs.json（タブ行の幅と収まるタブの数）／frontend/src/App.css:9（max-width: 1200px）／frontend/src/components/MainTabNavigation.tsx:112-145
- **改善案**: （2026-12-06 に利用者と方針を決定）タブ行は 1200px の上限に縛らず、画面の横幅いっぱいを使って、収まるだけのタブを表示する。「…」は今と同じく横幅によらず常に表示する。本体の内容の幅（1200px）は変えず、タブ行だけを広げる方法を基本とする。計測: 本体の上限を外したスタイルを注入すると、タブ行の幅は 1920: 1824px、1440: 1344px、1366: 1270px になり、3 解像度とも 10 タブすべてが表示された（1366 は余り 3px で、要注意の印などで幅が増えると設定が「…」に戻りうる）。残る課題: さらに狭い画面で隠れたタブを開いているとき、その名前が行に出ない点は別に扱う。
- **改善前後の比較**: 改善前 `screenshots/states/UX-010-tabs_1920_current.png`、改善案 `screenshots/states/UX-010-tabs_1920_no-max-width.png`
- **関連するソース**: frontend/src/components/MainTabNavigation.tsx、frontend/src/App.css
- **受け入れ条件**:
  - [ ] 1920×1080・1440×900 で 10 タブすべてがメインタブの行に表示される
  - [ ] 1366×768 でも、要注意の印が付いた状態で 10 タブすべてが表示される（収まらない場合は隠れるタブとその理由を記録する）
  - [ ] 「…」が横幅によらず常に表示され、全タブを選べる
  - [ ] 本体の内容の幅とヘッダーの配置は変わらない
- **スクリーンショット**: `screenshots/screens/settings-vcenters_1920_light.png`、`screenshots/scenarios/C-incident-export_overflow-menu.png`、`screenshots/states/UX-010-tabs_1920_current.png`、`screenshots/states/UX-010-tabs_1920_no-max-width.png`、`screenshots/states/UX-010-tabs_1366_no-max-width.png`

### UX-011 イベント一覧の 1 行が高く（120〜157px）、1366×768 で全体が見える行は 2 行だけ

- **重要度**: 中　**根拠の種類**: 主観（評価者の判断を含む提案）　**修正難易度**: 中
- **対象画面**: イベント
- **再現手順**:
  1. シード入りのデータでイベントタブを開き、各解像度で行の高さとビューポート内の行数を数える
- **期待する動作**: 一覧で多くの行を見比べられる（業務用の一覧として）。
- **実際の動作**: 行の高さ 120〜157px。全体が見える行は 1920: 4 行、1440: 3 行、1366: 2 行（計測値）。原因は「前後5分のログ／タイムライン」と「インシデントに追加」が 2 段に分かれ、運用メモの「編集」が 44px のボタンで縦に積まれること。
- **影響**: 障害時に時系列のイベントを見比べるのにスクロールが増える。
- **評価基準**: 業務効率および操作回数／情報の視認性／Nielsen 8: 美的で最小限のデザイン
- **根拠**: accessibility/scenarios.json（G-density-*）
- **改善案**: 行の操作リンク 3 つを 1 行に並べ、運用メモの「編集」はメモの文字の横に置く（UX-018 の方針でボタンの高さ 44px は保ち、縦に積まないことで行を低くする）。種別の vim.event. は省いて全体を title で示す案も検討する。（行の高さを詰める提案は評価者の判断を含む）
- **改善前後の比較**: 改善前 `screenshots/screens/events_1366_light.png`、改善案 `proposals/P-UX-011_event-rows.png`
- **関連するソース**: frontend/src/panels/events/EventsPanel.tsx、frontend/src/panels/events/EventsPanel.css
- **受け入れ条件**:
  - [ ] シードのデータで 1366×768 のとき、全体が見える行が 4 行以上（目標値は利用者と合意して決める）
  - [ ] 操作リンクとメモの編集がキーボードで従来どおり操作できる
- **スクリーンショット**: `screenshots/screens/events_1366_light.png`、`screenshots/screens/events_1920_light.png`

### UX-014 入力の検証の方式が画面ごとに違い、理由の出る位置と言語が揃っていない

- **重要度**: 中　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 中
- **対象画面**: 設定 › アラート、設定 › ユーザー、設定 › vCenter
- **再現手順**:
  1. 設定 › アラートでルール名を空のまま「追加」を押す
  2. 設定 › ユーザーで初期パスワードと確認に違う値を入れる
  3. （vCenter は UX-001）
- **期待する動作**: どの画面でも、該当欄の直下に日本語で理由が出て、欄と理由が関連付けられている。
- **実際の動作**: アラート: ブラウザ標準の検証に任せており、今回の Chromium では「Please fill out this field.」（英語）。ユーザー: 独自の「パスワードが一致しません。」が確認欄（x=649）ではなくロール欄の下（x=161）に出て、確認欄の aria-describedby は無い。作成ボタンは理由の説明なしに無効になる。vCenter: 検証なしでサーバーの JSON が出る（UX-001）。
- **影響**: どこを直すか探す手間がかかる。スクリーンリーダーでは不一致の理由が伝わらない。
- **評価基準**: Nielsen 4: 一貫性と標準／WCAG 2.2 3.3.1・3.3.2／WCAG 2.2 1.3.1 情報と関係性／既存のデザインシステムとの整合（1.5 エラー状態）
- **根拠**: accessibility/scenarios.json（E, F）／frontend/src/panels/settings/UsersPanel.tsx:291／frontend/src/panels/settings/AlertRulesPanel.tsx
- **改善案**: フォームの検証を共通の部品（項目ごとの理由・aria-invalid・aria-describedby）にまとめ、ブラウザ標準の吹き出しは使わない（noValidate）。ユーザー作成の理由は確認欄の直下に移す。
- **改善前後の比較**: 改善前 `screenshots/states/S09-input-user-mismatch_error.png`、改善案 `proposals/P-UX-001_validation.png`
- **関連するソース**: frontend/src/panels/settings/UsersPanel.tsx、frontend/src/panels/settings/AlertRulesPanel.tsx、frontend/src/styles/forms.css
- **受け入れ条件**:
  - [ ] 3 つのフォームで、理由が該当欄の直下に日本語で出る
  - [ ] 理由が出た欄に aria-invalid="true" と、理由を指す aria-describedby が付く
- **スクリーンショット**: `screenshots/scenarios/E-input-alert-rule-empty_after.png`、`screenshots/states/S09-input-user-mismatch_error.png`

### UX-015 削除・無効化の確認がブラウザ標準の confirm で、対象の名前と影響が書かれていない

- **重要度**: 中　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 中
- **対象画面**: 設定 › vCenter（削除・無効）
- **再現手順**:
  1. 設定 › vCenter の一覧で「削除」または「無効」を押す
- **期待する動作**: どの vCenter を削除するのか、何が起きるのかが書かれ、確定のボタンに操作名（削除する）が書かれている。
- **実際の動作**: （ブラウザ標準のダイアログは Playwright のスクリーンショットに写らないため、画像は閉じた後の画面。文言は states.json の dialogs に記録。）確認の文言は「削除しますか？」「無効にしますか？」だけ（対象名なし）。ブラウザ標準のダイアログのため、ボタンは「OK／キャンセル」。行の「無効」ボタンは、同じ行の状態表示の「無効」と同じ語で、操作か状態か紛らわしい。
- **影響**: 複数の vCenter があるとき、誤った行を消すおそれがある。削除は取り消せない。
- **評価基準**: 誤操作防止／Nielsen 5: エラーの防止／Nielsen 3: ユーザーの制御と自由／既存のデザインシステムとの整合（dialog.css）
- **根拠**: accessibility/states.json（S14, S15 の dialogs）／frontend/src/panels/settings/VCentersPanel.tsx:116, 127-128, 438
- **改善案**: アプリのダイアログ（インシデントへの追加と同じ dialog.css）で「vCenter『mock-demo-vc』を削除しますか？」と影響を示し、確定ボタンを「削除する」にする。行のボタンは「無効にする／有効にする」と動詞にする。（ダイアログに書く影響の内容は仕様の確認が必要）
- **改善前後の比較**: 改善前 `screenshots/states/S14-confirm-delete-vcenter_after.png`、改善案 `proposals/P-UX-015_confirm.png`
- **関連するソース**: frontend/src/panels/settings/VCentersPanel.tsx、frontend/src/styles/dialog.css、frontend/src/panels/incidents/IncidentLinkDialog.tsx（参考）
- **受け入れ条件**:
  - [ ] 削除の確認に対象の vCenter 名が表示され、確定ボタンが「削除する」
  - [ ] 行のボタンが「無効にする／有効にする」
  - [ ] window.confirm を使う箇所が vCenter の画面から無くなる
- **スクリーンショット**: `screenshots/states/S14-confirm-delete-vcenter_after.png`

### UX-012 vCenter 一覧の「有効」列の「はい」が 1 文字ずつ改行される

- **重要度**: 低　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 低
- **対象画面**: 設定 › vCenter（一覧）
- **再現手順**:
  1. 設定 › vCenter を開き、一覧を見る（1920・1440・1366 のすべてで発生）
- **期待する動作**: 短い値は 1 行で読める。
- **実際の動作**: 「は／い」と縦に割れる。名前（mock-demo-vc）やユーザー（mock-user）も途中で折り返す。操作ボタンの列と「関係の収集・構成の読み取り」列が幅を取っている。
- **影響**: 一覧の読み取りに時間がかかる。状態の見落としにつながる。
- **評価基準**: 情報の視認性／Nielsen 8
- **根拠**: screenshots/screens/settings-vcenters_1920_light.png／screenshots/screens/settings-vcenters_1366_light.png
- **改善案**: 「SSL 検証」「有効」列に white-space: nowrap を当て、有効はバッジ（有効／無効）で示す。名前とユーザーは折り返し位置を単語の切れ目にする。
- **改善前後の比較**: 改善前 `screenshots/screens/settings-vcenters_1920_light.png`、改善案 `proposals/P-UX-012_vcenter-table.png`
- **関連するソース**: frontend/src/panels/settings/VCentersPanel.tsx:395-445、frontend/src/styles/settings-list.css
- **受け入れ条件**:
  - [ ] 3 解像度で「有効」「SSL 検証」の値が 1 行で表示される
- **スクリーンショット**: `screenshots/screens/settings-vcenters_1920_light.png`

### UX-013 同じ意味の語の表記が画面によって違う（全て／すべて、閾値／しきい値、英語の絞り込み など）

- **重要度**: 低　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 低
- **対象画面**: イベント、ログ、グラフ、チャット、タイムライン、ダイジェスト、設定 › アラート、設定 › ユーザー、通知履歴
- **再現手順**:
  1. 全画面の見出し・ボタン・ラベルを収集して比べる（accessibility/texts-seed.json）
- **期待する動作**: 同じ概念には同じ語・同じ書き方を使う。
- **実際の動作**: 「CSV をダウンロード」（イベント・グラフ）と「CSVをダウンロード」（ログ）。「CPU 閾値（%）」「Memory 閾値（%）」（チャット）と「CPU 使用率のしきい値（%）」「メモリ使用率のしきい値（%）」（タイムライン）。「全て」（イベント・ログ・グラフ・タイムライン）と「すべて」（チャット・インシデント・タイムライン）。ダイジェストの絞り込みが all / daily / weekly / monthly（英語）。更新の操作が「更新」「再読み込み」「一覧を更新」「再取得」。
- **影響**: 同じものか別のものか迷う。英語の絞り込みは日本語の UI の中で目立つ。
- **評価基準**: 日本語表記の一貫性／Nielsen 4: 一貫性と標準
- **根拠**: accessibility/texts-seed.json／frontend/src/panels/logs/LogsPanel.tsx:327／frontend/src/components/MetricConditionsToolbar.tsx:51-52／frontend/src/panels/digests/DigestsPanel.tsx:21-23
- **改善案**: 用語集（「すべて」「しきい値」「メモリ」など）を決めて統一する。ダイジェストの絞り込みは「すべて／日次／週次／月次」とする。なお、アラートのレベルの「クリティカル」と vCenter の重大度の「重大」は別の概念なので、別の語のままとする（2026-12-06 に利用者が決定。統一の対象外）。
- **改善前後の比較**: 改善前 `screenshots/screens/digests_1440_light.png`、改善案 `proposals/P-UX-013_terms.png`
- **関連するソース**: 上記の各ファイル、docs/design/design-ui-ux.md（用語の節を追加）
- **受け入れ条件**:
  - [ ] texts-seed.json と同じ方法で収集したとき、上記の表記ゆれが無い
  - [ ] ダイジェストの絞り込みが日本語で表示される
  - [ ] 「クリティカル」（アラートのレベル）と「重大」（vCenter の重大度）は変更されていない
- **スクリーンショット**: `screenshots/screens/digests_1440_light.png`、`screenshots/screens/chat_1440_light.png`

### UX-016 データが無いとき（vCenter 0 台）に、次にすべき操作が示されない

- **重要度**: 低　**根拠の種類**: 主観（評価者の判断を含む提案）　**修正難易度**: 低
- **対象画面**: 概要（空の DB）、イベント（空の DB）
- **再現手順**:
  1. 空の DB のサーバーに admin で入る
- **期待する動作**: 「vCenter が未登録です。設定 › vCenter から登録してください」と、そこへの導線がある。
- **実際の動作**: 「登録 vCenter 0」「対象の vCenter はありません。」とだけ出る。設定は「…」の中にある（UX-010）。
- **影響**: 初回の導入で、何をすればよいか分からない。
- **評価基準**: Nielsen 10: ヘルプとドキュメント／Nielsen 6: 記憶より認識
- **根拠**: screenshots/empty/summary_1440_light.png
- **改善案**: admin のとき、vCenter が 0 台なら概要の先頭に登録への導線（ボタン）を出す。閲覧者には「管理者に登録を依頼してください」と出す。
- **改善前後の比較**: 改善前 `screenshots/empty/summary_1440_light.png`、改善案 `proposals/P-UX-016_empty-guide.png`
- **関連するソース**: frontend/src/panels/summary/
- **受け入れ条件**:
  - [ ] vCenter が 0 台のとき、admin の概要に「設定 › vCenter」を開くボタンが出る
- **スクリーンショット**: `screenshots/empty/summary_1440_light.png`、`screenshots/empty/events_1440_light.png`

### UX-017 ログインに失敗した後、フォーカスがページの先頭（body）に戻る

- **重要度**: 低　**根拠の種類**: 主観（評価者の判断を含む提案）　**修正難易度**: 低
- **対象画面**: ログイン
- **再現手順**:
  1. 誤ったパスワードでログインする
  2. フォーカスの位置を確かめる
- **期待する動作**: パスワード欄（またはエラー文）にフォーカスが移り、続けて入力し直せる。
- **実際の動作**: エラー文「ユーザー名またはパスワードが正しくありません。」は出るが、document.activeElement は BODY。パスワード欄は空になる。
- **影響**: キーボードの利用者は、もう一度パスワード欄まで移動する必要がある。
- **評価基準**: WCAG 2.2 2.4.3 フォーカス順序（評価者の判断）／業務効率
- **根拠**: accessibility/states.json（S10）／frontend/src/auth/LoginScreen.tsx:21-32
- **改善案**: 失敗したらパスワード欄にフォーカスを移す。エラー文は role="alert" のまま。
- **改善前後の比較**: 改善前 `screenshots/states/S10-input-login-wrong_after.png`、改善案 `proposals/P-UX-017_login-focus.png`
- **関連するソース**: frontend/src/auth/LoginScreen.tsx
- **受け入れ条件**:
  - [ ] ログインに失敗した後、パスワード欄にフォーカスがある
- **スクリーンショット**: `screenshots/states/S10-input-login-wrong_after.png`

### UX-018 操作部品の高さが設計方針の 44px を下回るものが多い（タイムライン以外を 44px に統一する）

- **重要度**: 低　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 中
- **対象画面**: 全画面（特にタイムライン・イベント・設定）
- **再現手順**:
  1. 全画面で、表示中の button・入力・summary などの寸法を計測する
- **期待する動作**: 設計文書 1.1「ボタン・入力欄は最小高さ 44px」を満たす。
- **実際の動作**: 1440・ライトで高さ 44px 未満の操作部品はタイムライン 57 件、イベント 56 件、概要 34 件、ログ 21 件、設定の各画面 12〜13 件など、タイムライン以外の 19 画面の合計で 257 件（計測値。ヘッダーの「使い方を表示」など全画面に共通の部品、行内のリンクや summary も含む）。例: 灰色のボタン 32〜36px、タイムラインの段のボタン 32px、「使い方を表示」22px。WCAG 2.5.8（24px）未満は、行内リンク・チェックボックスなどの例外に当たるものが多く、タイムラインのアラームの帯（高さ 10px）は同じ操作が別の場所でできるかで判断が分かれる（未判定）。
- **影響**: 設計方針との差が広がると、画面ごとに押しやすさが違ってくる。
- **評価基準**: 既存のデザインシステムとの整合（1.1 タッチターゲット）／WCAG 2.2 2.5.8 ターゲットサイズ（最低限）は未判定
- **根拠**: accessibility/sweep-seed.json（under44, under24）
- **改善案**: （2026-12-06 に利用者と方針を決定）タイムライン以外の画面は、ボタン・入力欄などの操作部品を設計文書どおり最小高さ 44px に統一する。タイムラインは情報の密度を優先し、対象外として設計文書に例外を書く。行内のリンク・チェックボックスなど WCAG 2.5.8 の例外に当たるものの扱いも設計文書に書く。一覧の行を詰める UX-011 とは、ボタンを小さくするのではなく配置（横に並べる）で行の高さを減らすことで両立させる。
- **改善前後の比較**: 改善前 `screenshots/screens/timeline_1440_light.png`、改善案 `proposals/P-UX-018_target-size.png`
- **関連するソース**: docs/design/design-ui-ux.md 1.1（タイムラインの例外を追記）、frontend/src/styles/toolbar.css、frontend/src/styles/forms.css、frontend/src/App.css（ヘッダーの「使い方を表示」など）
- **受け入れ条件**:
  - [ ] 設計文書 1.1 に、タイムラインを対象外とすることと、行内リンクなどの例外が書かれている
  - [ ] sweep-seed.json と同じ方法で計測したとき、タイムライン以外の画面で、例外に当たらない 44px 未満の操作部品が 0 件
  - [ ] タイムラインの見た目と計測値は変わらない
- **スクリーンショット**: `screenshots/screens/timeline_1440_light.png`

### UX-019 チャットの添付用のファイル入力が、見えないのに Tab で止まり、名前もない

- **重要度**: 低　**根拠の種類**: 客観（検出・計測）　**修正難易度**: 低
- **対象画面**: チャット
- **再現手順**:
  1. チャットを開き、axe-core を実行する
- **期待する動作**: 見えない入力はフォーカスを受けないか、名前が付いている（設定 › チャットの同種の入力は aria-label あり）。
- **実際の動作**: axe の label 違反 1 件（.chat-panel__attachment-input）。1px に縮めて隠しているが tabindex は既定のまま。チャットの先頭から Tab を押すと 16 回目でこの入力に止まった（30 回ごとに繰り返し）。
- **影響**: キーボード・スクリーンリーダーの利用者が、名前のない見えない部品に止まる。
- **評価基準**: WCAG 2.2 4.1.2 名前・役割・値／WCAG 2.2 2.4.7 フォーカスの可視化
- **根拠**: accessibility/axe/seed/chat_1440_light.json（label）／accessibility/verify-ux004-ux019.json（Tab の 16・46・76 回目）／frontend/src/panels/chat/ChatAttachmentBar.tsx:50-57／frontend/src/panels/chat/ChatPanel.css:201
- **改善案**: ファイル入力に tabIndex={-1} と aria-hidden="true" を付け、操作は隣の「ファイルを添付」ボタンに一本化する。
- **改善前後の比較**: 改善前 `screenshots/screens/chat_1440_light.png`、改善案 `proposals/P-UX-019_file-input.png`
- **関連するソース**: frontend/src/panels/chat/ChatAttachmentBar.tsx
- **受け入れ条件**:
  - [ ] チャットで axe の label 違反が 0 件
  - [ ] Tab で添付のファイル入力に止まらない
- **スクリーンショット**: `screenshots/screens/chat_1440_light.png`

## 6. 良かった点

- 3 解像度・明暗の両テーマ・全 20 画面で横スクロールは発生しなかった（sweep-seed.json の horizontalScroll がすべて false）。
- イベント画面で Tab を 30 回押したとき、すべての移動先にフォーカスリングが表示された（keyboard-events-tab-sequence.json）。
- セッションが切れたときはログイン画面に戻り、「ログインの有効期限が切れました。再度ログインしてください。」と理由が出た（S17）。
- イベントのインシデントへの追加は 3 クリック・1 選択で終わり、「1 件を追加しました」と「インシデントを開く」が示された（シナリオ A）。
- 削除・無効化には確認があった（ただし文言は UX-015）。保存の失敗時に入力内容は消えなかった（S05）。
- html の lang は ja、main ランドマークと h1 が 1 つずつあり、メインタブは aria-current="page" で選択中を示している。

## 7. 未検証の項目

- スクリーンリーダー（VoiceOver・NVDA）での実際の読み上げ。
- 200% 拡大（1.4.4）と 400% 相当のリフロー（1.4.10）、1366px 未満の幅。
- フォーカスが固定要素に隠れないか（2.4.11）の網羅的な確認（Tab の移動はイベント画面の 30 箇所だけ確認）。
- Windows のハイコントラスト（forced-colors）表示。
- 実機の vCenter への接続、接続テストの成功時の表示（今回の環境ではモックのホストが名前解決できず 400）。モックモードで接続テストが名前解決に失敗するのが意図どおりかも未確認。
- 閲覧者・オペレーターのロールでの画面（admin だけで確認）。
- AD/LDAP の認証ディレクトリ、プラグインの導入、診断コマンドの実行、チャットの LLM 応答（モック）の各操作の流れ。
- PostgreSQL の環境、長時間の運用（セッションの自然な期限切れ、データ量が多いときの表示速度）。
- ブラウザ標準の検証メッセージの言語はブラウザの表示言語に依存する（今回の Chromium では英語）。
- イベント以外の一覧（ログ・通知履歴・ダイジェスト等）で、読み込み中・取得失敗の表示が UX-003/004 と同じかどうか。
- axe-core は WCAG の一部しか自動判定できない（incomplete の項目は accessibility/axe/ の各 JSON に記録）。

## 8. 製品のソースを変更していないことの確認

評価を終えた時点（レポートをリポジトリに入れる前）の状態。追跡中のファイルに差分はない。レポートは当時 `reports/`（.gitignore の対象）に出力していたため一覧に出ない。ルートの `package.json`・`pnpm-lock.yaml`（未追跡）は評価を始める前から存在していたもの（作成 2026-12-06 20:23:39、評価の最初のコマンドで存在を確認）で、評価では変更していない。

```
$ git diff --stat HEAD
（差分なし）

$ git status --porcelain
?? package.json
?? pnpm-lock.yaml
```

## 9. 次の進め方（提案）

改善の実装は承認後に別タスクで行う。まとめ方の案:

1. エラー文と一覧の状態（UX-001・002・003・004・006）: api.ts の変換と一覧の状態を 1 つの PR に。
2. アクセシビリティの属性と色（UX-007・008・009・019）: トークンと属性の差し替えなので 1 つの PR に。
3. メインタブと確認ダイアログ（UX-010・015）。
4. 一覧の密度・表記・検証の統一（UX-011・012・013・014）。
5. タッチターゲットの統一（UX-018）: タイムライン以外の画面を 44px にそろえる。

### 9.1 決定した方針（2026-12-06）

- UX-013: アラートのレベルの「クリティカル」と vCenter の重大度の「重大」は、別の語のままとする。
- UX-018: タイムライン以外の画面の操作部品を、設計文書どおり最小高さ 44px に統一する。タイムラインは対象外。
- UX-010: タブ行は横幅に合わせて収まるだけタブを表示し、「…」は横幅によらず常に表示する（当初の案 A・B は取り下げ）。

### 9.2 リポジトリに入れたファイル

巡回で撮ったスクリーンショット（20 画面 × 3 解像度 × 明暗）のうち、リポジトリにはこのレポートが参照するものだけを入れた。残りは `tools/` の手順で撮り直せる。axe-core の結果（accessibility/axe/）は全件を入れた。
