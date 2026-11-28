# Python テストを短縮して CI の待ち時間を減らす

2026-11-29 · 4ワーカーと `loadfile` を採用。時間依存テストの修正後に GitHub Actions で5回再検証した。

まず認可テストの各ケース内で FastAPI アプリを共有する。次に、CI のワーカー数とテストの配分方式を一つずつ変えて測る。目標は、同じテストをすべて実行したうえで、pytest の中央値を現行構成から15%以上短縮し、CI 全体の中央値も短縮すること。

## 根拠

- `main` への push で初回成功した CI 343件のうち、Python ジョブが動いた323件を比較した。CI 全体の中央値は7月の145秒から11月の281秒へ伸びた。11月16日の週から23日の週にかけて、CI 全体は252秒から371秒、pytest ステップは210秒から329秒へ伸びた。 [CI 実行履歴](https://github.com/t-m0riyama/vcenter-event-assistant/actions/workflows/ci.yml)
- 11月17日と28日の実行で、pytest の対象は2,115件から3,339件へ増えた。認可テストを追加した10月8日の PR の前後では、pytest ステップも58秒から127秒へ伸びた。10月の比較は前後各1回。 [11月17日の実行](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/44147917723) · [11月28日の実行](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/46151646863) · [10月8日の PR](https://github.com/t-m0riyama/vcenter-event-assistant/pull/246) · [直前の実行](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/37710593624) · [直後の実行](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/37716133009)
- ローカルの4ワーカー計測では、`create_app()` が1,462回呼ばれ、全ワーカーのテスト時間の合計の約57%を占めた。ローカルで最も時間のかかったファイルは `test_route_policy.py` だった。現行の `loadfile` はこのファイルを丸ごと一つのワーカーに割り当てる。CI で実際にどの程度偏っているかは、各ワーカーの終了時刻を計測して確かめる。 [現行の CI 設定](../../.github/workflows/ci.yml#L91-L107)

## 0. 比較用の基準を取る

- 検証用の PR で、現行の `uv run pytest -n 2 --dist loadfile --durations=30` を基準とする。Python ジョブで `nproc` とランナーイメージを記録する。比較する両条件で同じ計測ステップを使う。
- 同じベースコミット、依存ロック、ランナーイメージ、PR イベント、キャッシュ条件で、基準と変更を各5回以上実行する。基準と変更をできるだけ交互に流し、試す変更だけを差分にする。各試行のコミット、run ID、attempt 番号、ワーカー数、配分方式を記録する。
- `Python tests` ステップ、`python` ジョブ、CI 全体の中央値と範囲を記録する。CI 全体はワークフロー実行開始から最後のジョブ終了までとする。偏りの計測では、ワーカーごとの最後のテスト完了時刻も残す。
- 変更前後の収集済みノード ID、および各回の成功・スキップ件数を比較する。直近の成功例は3,212件成功・127件スキップだった。実験の基準には、比較用コミットで取り直した件数を使う。 [基準の参考実行](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/46151646863)

## 1. 認可テストのアプリ生成を減らす

`test_route_enforces_role` の各パラメータケースで、認証・診断の設定を適用する既存 fixture の実行後に `app = create_app()` を一度呼ぶ。未ログイン、権限不足、必要な権限を持つ各リクエストの `open_client(..., app=app)` に同じアプリを渡す。クライアント、Cookie、DB の分離は既存の fixture を使い、許可・拒否のアサーションと副作用のあるケースの除外条件を維持する。アプリの共有範囲は1ケースに限る。 [認可テスト](../../tests/test_route_policy.py#L237-L270) · [クライアント fixture](../../tests/conftest.py#L203-L224)

まずローカルで次を変更前後に実行し、対象ケースと結果が一致すること、アプリ生成の呼び出し回数が減ることを確認する。その後、2ワーカーと `loadfile` の構成で CI を比較する。同じファイルの機能無効時の404検証も含めて通す。

```sh
rtk proxy uv run --frozen pytest tests/test_route_policy.py -p no:cacheprovider --durations=30
```

11月29日に同じローカルの仮想環境で変更前後を各1回実行した。収集された225件のノード ID と実行結果が一致し、両方とも全件成功した。所要時間は114.20秒から50.66秒に短縮した。

変更後の全体テストは2ワーカーと `loadfile` で3,186件成功、132件スキップだった。サンドボックスで uv キャッシュまたはローカル SSH の待ち受けが拒否された21件は、該当3ファイルを制限外で再実行するとすべて成功した。

### GitHub Actions の比較結果

ベースは `639c802`。基準版と変更版を交互に5回ずつ実行した。全10回で Ubuntu 26.04 の同じランナーイメージ、4 vCPU、同じ `uv.lock` と uv キャッシュ、2ワーカーと `loadfile` を確認した。JUnit のテスト識別子と結果も全回一致した（3,213件成功、127件スキップ）。 [計測用ドラフト PR](https://github.com/t-m0riyama/vcenter-event-assistant/pull/411)

- **pytest ステップ**　中央値437秒 → 406秒（7.1%短縮）。範囲は基準409〜495秒、変更358〜451秒。
- **Python ジョブ**　中央値467秒 → 444秒（4.9%短縮）。範囲は基準433〜532秒、変更386〜490秒。
- **CI 全体**　中央値556秒 → 531秒（4.5%短縮）。範囲は基準472〜744秒、変更397〜710秒。

変更版は5回すべて成功した。基準版は4回成功し、1回で `DiagnosticsPanel.test.tsx` のフォーカス検証が失敗した。その回も Python テストは成功しており、時間の集計に含めた。pytest の短縮が15%に届かなかったため、この変更単独での採用は見送る。次の比較では認可テストを現行版に戻した条件で、ワーカー数だけを変える。 [基準版のフロントエンド失敗](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/46161446767/job/141029827358)

## 2. ワーカー数だけを増やす

基準の `nproc` が4以上なら、同じテストコードで `-n 2 --dist loadfile` と `-n 4 --dist loadfile` を比較する。実際に起動したワーカー数をログで確認し、採用時も比較で確認した数を指定する。

時間依存テストの失敗は別途記録する。ローカルの8ワーカーではインベントリ設定のタイムアウト検証が1回失敗した。4ワーカーで同じ失敗が出る場合は、負荷をかけた状態で再現するか確認し、原因を切り分けてから採用を判断する。 [タイムアウト検証](../../tests/services/test_inventory_config.py#L571)

### ワーカー数の比較結果

`loadfile` を固定し、`639c802` の認可テストで2ワーカーと4ワーカーを交互に各5回実行した。すべてのワークフローが成功し、JUnit 上のケースと結果は全回一致した（3,213件成功、127件スキップ）。全回とも Ubuntu 26.04 の同じランナーイメージで4 vCPU だった。 [計測用ドラフト PR](https://github.com/t-m0riyama/vcenter-event-assistant/pull/411)

- **pytest ステップ**　中央値421秒 → 311秒（26.1%短縮）。
- **Python ジョブ**　中央値451秒 → 344秒（23.7%短縮）。
- **CI 全体**　中央値552秒 → 524秒（5.1%短縮）。Python ジョブの開始待ちの中央値は8秒 → 142秒で、全体の時間には待ち時間の差も含まれる。

pytest と CI 全体の両方が短縮し、全試行が成功したため、通常の Python ジョブを4ワーカーに変更する。4ワーカーでの最終テスト完了時刻の差は中央値12.1秒で、認可テスト225件は常に1ワーカーが実行した。

## 3. 配分方式だけを変更する

前段階で採用したワーカー数を固定し、`--dist loadfile` と `--dist worksteal` を比較する。認可テストが複数のワーカーに分散し、最後のワーカーを待つ時間が減るかを見る。DB やコレクタレジストリの状態がテストの実行順に依存していないかも確認する。順序依存で失敗した場合は、対象のテストを特定して修正するまで `loadfile` を維持する。

### 配分方式の比較結果

4ワーカーで `loadfile` と `worksteal` を5回ずつ登録した。最初の `loadfile` は直前のコミットと同じ内容だったため変更検知が Python ジョブを省略した。残る `loadfile` 4回のうち3回で、インベントリの関係がコミットされるまで待つ試験の0.8秒の監視が期限切れになった。5回の `worksteal` はすべて成功した。 [省略された実行](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/46164418892) · [失敗例](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/46164502920)

実行できた試行の pytest 中央値は `loadfile` 291秒（4回）、`worksteal` 331秒（5回）。ワーカーの最終報告時刻の開きの中央値は9.2秒から1.1秒に縮まり、認可テストは1ワーカーから2ワーカーへ分散した。今回の試行では pytest の短縮に結びつかなかったため、`loadfile` を維持する。

### 時間依存テストの安定化

インベントリのテストが構成の待機処理に到達したことをイベントで知らせる。別の DB セッションが関係のコミットと時刻を確認した後、構成を読むスレッドを待たせたまま、構成の待機処理に経過済みの期限を渡す。これで実際のタイムアウト経路を通り、構成が保存されないこととスレッドが引き続き待機していることを確認できる。 [安定化したテスト](../../tests/services/test_inventory_config.py#L571)

修正後の4ワーカー・`loadfile` は GitHub Actions で5回すべて成功した。Python のテスト識別子と結果は全回で一致し、修正前の成功回と同じ3,213件成功・127件スキップだった。中央値は pytest 303秒（250〜351秒）、Python ジョブ335秒、CI 全体383秒。これは安定性の再確認であり、短縮率には2対4ワーカーを交互に実行した比較を使う。ローカルも通常の4ワーカー構成で3,207件成功・132件スキップだった。 [再検証1](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/46165644687) · [再検証2](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/46165667428) · [再検証3](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/46165689565) · [再検証4](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/46165709899) · [再検証5](https://github.com/t-m0riyama/vcenter-event-assistant/actions/runs/46165733462)

## 採用と見直し

- **採用**。pytest の中央値が比較対象から15%以上短縮し、CI 全体の中央値も短縮する。すべての試行が成功し、収集済みノード ID と成功・スキップ件数が一致する。ばらつきが大きい場合は追加で計測し、失敗回も記録に含める。
- **見送り**。基準を満たさない変更を外してから次の候補を試す。変更は独立したコミットにし、採用後に不安定化した場合は該当する変更だけを戻せるようにする。
- **次の対策**。ここまでで目標に届かなければ、実測時間を元にした pytest のシャード分割を比較する。Python の短縮後に別のジョブが全体の終了時刻を決めるようになった場合は、そのジョブを次の対象とする。
- **記録**。採用結果と比較した run ID を PR と [開発者向けの CI 計測手順](../development/development.md) に残し、採用後の `main` push でも同じ指標と件数を確認する。
