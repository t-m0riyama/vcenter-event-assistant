# UI/UX・技術選定

UI/UX方針をまとめたドキュメント。

---

## 1. デザイン（UI/UX方針・見た目）

### 1.1 方針

- **システムUI寄せ** — フォントは `-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, …` のシステムフォントスタック。Apple Human Interface Guidelines（HIG）を参考にしたトーンで統一。
- **8pt グリッド** — 余白・パディングは 4px / 8px / 12px / 16px / 24px / 32px / 48px の変数（`--spacing-*`）で統一。
- **タッチターゲット** — ボタン・入力欄・タブ・開閉（`summary`）など、枠や塗りで示す操作は最小高さ 44px を確保し、操作しやすさを優先。次は対象外とする。
  - **タイムライン** — 情報の密度を優先し、タブ全体を対象外とする（段のボタン・アラームの帯など）。44px にした共通の部品をタイムラインで使うときは、`panels/timeline/TimelinePanel.css` で元の高さに戻す。パネルの CSS は後から読み込まれるため順番には頼らず、`.timeline-panel` を頭に付けて詳細度で勝たせる（例: `.timeline-panel .zoned-range-fields__presets .btn`）。
  - **文字で示す操作** — 枠も塗りもなく文字の色や下線で示すリンク・ボタン・開閉（表のセルの対象名、「前後5分のログ」「インシデントに追加」、種別ガイドの「表示」、ログの本文の開閉など）は、文字の行の高さでよい。ただし WCAG 2.5.8 を満たすこと: 高さ 24px 以上にするか（`.timeline-link` は上下 4px の余白で 27px）、中心の 24px の円がほかの操作に重ならない間隔を空ける。一覧の行を低くしたいときは、ボタンを小さくせず、横に並べるなど配置で詰める。
  - **ラベルで包んだチェックボックス・ラジオ** — ラベルと一緒に押せるので、ラベルを含めた行で考える。
  - 専用のクラスで `.btn` などを上書きするときも、`min-height` を 44px より下げない（`styles/touchTarget.test.ts` で検査する）。
- **CSS 構成** — 役割ごとにファイル分割。`variables.css` でテーマを定義し、他ファイルは原則として変数のみ参照。
- **命名規則** — レイアウト・パネル・ボタンは汎用クラス（`.panel`, `.btn`）を使用。ヘルプパネルなどUIブロックは BEM（`.help-panel__title`）を使用。


### 1.3 カラーパレット

- **プライマリ** — `--color-primary`、`--color-primary-dark`、淡い面の `--color-primary-50`、フォーカスリングの `--color-primary-focus-ring`。主ボタンの塗りと枠は `--color-primary-fill`、ホバーの塗りと枠は `--color-primary-fill-hover`、文字は `--color-on-primary`。情報バッジなどの強調文字、リンク、選択中のタブの文字には `--color-accent-text` を使う。`--color-primary` と `--color-success` は塗り・枠・図形だけに使い、文字には使わない（白地で 4.5:1 に届かないため。`styles/colorContrast.test.ts` で検査する）。
- **セマンティック** — 文字と面は、エラー `--color-error-text` / `--color-error-surface`、警告 `--color-warning-text` / `--color-warning-surface`、成功 `--color-success-text` / `--color-success-surface`、無効状態 `--color-disabled-text` / `--color-disabled-surface`。重大のバッジや件数付きマーカーの塗りと文字は `--color-critical` / `--color-on-critical`。重大の帯や縁と警告のアラーム帯には `--color-critical-figure` と `--color-warning-figure` を使う。
- **グレースケール** — `--color-gray-50` ～ `--color-gray-900`。本文は `--color-text-primary`、補助の文字は `--color-text-secondary`。
- **背景・枠** — `--color-background`、`--color-background-elevated`、`--color-background-secondary`。一般の区切りには `--color-border`、入力欄とグレーのボタンの輪郭には `--color-control-border` を使う。
- **タイムラインの件数の推移** — その他のイベント `--color-timeline-other`、要注意イベント `--color-timeline-notable`、アラート `--color-timeline-alert`、エラーログ `--color-timeline-log`、メトリクス超過 `--color-timeline-metric`。
- **コントラストの下限** — 明暗の両テーマで、文字と地は 4.5:1、図形や操作部品の輪郭と地は 3:1。`colorContrast.test.ts` で上記の代表的なトークンの組を検証する。
- メトリクス超過帯は濃淡で区間数を示すため、半透明時は 3:1 の例外とし、最も濃い不透明時の色を検証する。

### 1.4 タイポグラフィ

- **サイズ** — Dynamic Type 風の変数（`--font-size-large-title` 34px ～ `--font-size-caption2` 11px）。768px 以下で一括縮小。
- **ウェイト** — regular 400、semibold 600、bold 700。
- **用途** — 見出し（h1: large-title、h2: title3）、本文・ボタン（body）、ラベル・注釈（subhead / footnote）。

### 1.5 コンポーネント

- **パネル** — 白背景・1px 枠・角丸 14px・軽いシャドウ。ヘッダーは flex でタイトルとアクションを両端配置。
- **ボタン** — 角丸 10px。filled（青塗り）、bordered（青枠）、tinted（青塗り・メニュー用）、gray（二次アクション）。フォーカス時は白＋青の二重リング（3px + 6px）。
- **フォーム** — 入力・セレクト・テキストエリアは高さ 44px（textarea は最小 88px）、角丸 6px、枠線。フォーカス時は青枠＋青の 2px リング。プレースホルダーは gray-400。
- **エラー状態** — `aria-invalid="true"` の欄を赤枠＋赤の 3px シャドウにする（`styles/forms.css`）。フォーカス時は赤を維持しつつ外側に青の 6px リングでフォーカス視認性を確保。理由は欄の下に赤い文字（`.field-error`）で出す。
- **バッジ** — 角丸の小さな印（`styles/badges.css`）。既定はグレー（無効など）、`.badge--info`・`.badge--success`・`.badge--warning`・`.badge--error`・`.badge--critical`。状態をバッジで示す行では、操作のボタンを「無効にする」のように動詞にして、状態と同じ語にしない。
- **確認ダイアログ** — 削除・無効化などの確認は、ブラウザ標準の `confirm()` ではなくアプリのダイアログ（`hooks/useConfirmDialog.tsx` の `useConfirmDialog` が開き、部品は `components/ConfirmDialog.tsx`、見た目は `styles/dialog.css`）で出す。返る `dialog` を描画に置き忘れると何も出ずに止まるので注意する。本文には対象の名前と、操作で何が起きるか（消えるもの・残るもの・取り消せるか）を書く。確定のボタンは「削除する」のように操作名にし、取り消せない操作（削除）だけを危険の色にする（無効化・有効化は通常の色）。`role="alertdialog"` にして × は置かず、キャンセルと Esc は取りやめとして扱う。最初のフォーカスはキャンセルに置く。ブラウザ標準の `confirm`・`alert`・`prompt` は、ESLint（`frontend/eslint.config.js`）で製品のコードから使えないようにしてある。
- **ドロップダウン** — `<details>` ベース。メニューは絶対配置・影付き・角丸。項目はホバーで gray-100、フォーカスで primary-50 背景＋青 2px リング。
- **タスクカード** — 背景 elevated、枠・角丸 10px。ヘッダーにドラッグハンドル（フォーカスはボタン同様の二重リング）と削除ボタン。グリッドは 640px / 768px で 2/3 カラムに変化。

### 1.6 アクセシビリティ（視覚）

- フォーカスは `:focus-visible` でリングを表示（outline は削除）。
- 欄のエラーは `aria-invalid` で示し、欄の下の理由と `aria-describedby` で結ぶ。送信で誤りが見つかったら、理由を付けてから最初の誤りの欄へフォーカスを移す。フォームは `noValidate` にしてブラウザ標準の吹き出しを使わず、`hooks/useFieldErrors.tsx` で理由を出す。送信のボタンは入力が揃うまで無効にせず、押したときに足りない欄と理由を示す。画面全体のエラーの帯は赤枠・薄い赤背景で明示。
- 一覧は、取得が終わるまで「0 件」や空の文を出さない。読み込み中は `aria-busy` とスケルトン、取得の失敗は一覧の位置に理由と「再試行」を出す（Issue #500・#501。部品は `components/ListState.tsx`）。
- ドラッグハンドルは `role="button"` と `aria-label="タスクを並べ替える"` を付与。

### 1.7 用語と表記

同じ概念には、どの画面でも同じ語と書き方を使う（Issue #510）。

| 使う表記 | 使わない表記 | 補足 |
|---|---|---|
| すべて | 全て | 絞り込みの「すべて」など |
| しきい値 | 閾値 | ラベルは「CPU 使用率のしきい値（%）」「メモリ使用率のしきい値（%）」 |
| メモリ | Memory | 指標の名前を画面に出すとき |
| 再読み込み | 一覧を更新・再取得・読み直す | サーバーから読み直すボタン。実行中は「読み込み中…」。対象を示すときは「コマンドの一覧を再読み込み」のように前に付ける |
| 日次・週次・月次 | daily・weekly・monthly | ダイジェストの種別。API の値は英語のまま |
| CSV をダウンロード | CSVをダウンロード | 英数字と日本語の間は半角の空白を入れる |

- 「ホスト鍵を再取得」は、ホストに問い合わせ直す別の操作なので「再読み込み」にしない。
- 「編集を破棄して読み直す」は、破棄を伴う別の操作なので「再読み込み」にしない。
- タイムラインの調査の見出しの「更新」は、そのまま残す。読み込みに失敗したときに同じ見出しにエラーの帯の「再読み込み」が並ぶので、名前の同じボタンが 2 つにならないようにするため。
- プラグインの一覧のボタンは「一覧を再読み込み」とする。隣の「変更を反映」（構成の再読み込み）と区別するため。
- アラートのレベルの「クリティカル」と、vCenter の重大度の「重大」は別の概念なので、別の語のままにする（2026-12-06 に決定）。

---

## 2. UI/UX 方針（画面構成・振る舞い）

- **単一ページ** — 同一画面に配置。
- **アクセシビリティ** — バリデーション時に `aria-invalid` と `.invalid` クラスでフィールドの不正を表現。

