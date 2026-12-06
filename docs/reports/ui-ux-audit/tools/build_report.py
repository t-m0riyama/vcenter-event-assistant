"""findings_data.py と計測ファイルから findings.json・report.md・report.html を作る。

使い方（リポジトリのルートで）: python3 docs/reports/ui-ux-audit/tools/build_report.py
"""

from __future__ import annotations

import collections
import html
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from findings_data import COVERAGE, COVERAGE_STATES, FINDINGS, GOOD, UNVERIFIED  # noqa: E402

AUDIT_DATE = '2026-12-06'
SEV_ORDER = {'重大': 0, '高': 1, '中': 2, '低': 3}


def check_paths() -> list[str]:
    missing = []
    for f in FINDINGS:
        for p in f['screenshots'] + [f['before_image']] + ([f['proposal_image']] if f['proposal_image'] else []):
            if not (ROOT / p).exists():
                missing.append(f"{f['id']}: {p}")
    for screen, cells in COVERAGE:
        for state in COVERAGE_STATES:
            v = cells[state]
            if v.startswith('確認済: screenshots/') and not v.endswith('*') and not (ROOT / v.removeprefix('確認済: ')).exists():
                missing.append(f'{screen}/{state}: {v}')
    return missing


def axe_summary() -> dict:
    sweep = json.loads((ROOT / 'accessibility/sweep-seed.json').read_text())
    by_rule: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    runs = 0
    hscroll = 0
    for r in sweep:
        if r.get('skipped'):
            continue
        runs += 1
        hscroll += 1 if r['measure']['horizontalScroll'] else 0
        for v in r['axe']:
            by_rule[v['id']][(r['viewport'], r['theme'])] += v['nodes']
    rules = {}
    for rule, c in by_rule.items():
        rules[rule] = {f'{vp}_{th}': n for (vp, th), n in sorted(c.items())}
    return {'runs': runs, 'horizontal_scroll_runs': hscroll, 'violation_nodes_by_rule': rules}


# 評価を終えた時点（2026-12-06、ブランチ t-m0riyama/ui-refine）の記録。
# レポートをリポジトリに入れた後に再生成しても、その時点の差分を書かないよう固定する。
AUDIT_TIME_GIT_STATUS = """$ git diff --stat HEAD
（差分なし）

$ git status --porcelain
?? package.json
?? pnpm-lock.yaml"""


def build_json(summary: dict) -> dict:
    return {
        'audit': {
            'date': AUDIT_DATE,
            'target': 'vCenter Event Assistant（ブランチ t-m0riyama/ui-refine、コミット 8eeeb97a 時点のビルド）',
            'environment': 'メモリ DB の監査用サーバー 2 台（:9411 = MOCK_MODE＋スクリーンショット用シード＋診断有効、:9412 = 空の DB）、Chromium（Playwright 1.65.1）、axe-core（@axe-core/playwright）',
            'viewports': ['1920x1080', '1440x900', '1366x768'],
            'themes': ['light', 'dark'],
            'axe_tags': ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'],
            'axe_summary': summary,
            'severity_scale': {'重大': '業務の継続を妨げる・データを失う', '高': '業務の判断を誤らせる、または作業が止まる', '中': '作業に余計な手間がかかる、または基準に適合しない', '低': '軽微、または改善の余地'},
        },
        'findings': [
            {
                'id': f['id'],
                'summary': f['title'],
                'screens': f['screens'],
                'reproduction_steps': f['steps'],
                'screenshots': f['screenshots'],
                'expected_behavior': f['expected'],
                'actual_behavior': f['actual'],
                'impact': f['impact'],
                'criteria': f['criteria'],
                'basis': f['basis'],
                'evidence': f['evidence'],
                'severity': f['severity'],
                'proposal': f['proposal'],
                'comparison': {'before': f['before_image'], 'after': f['proposal_image']},
                'related_source': f['source'],
                'difficulty': f['difficulty'],
                'acceptance_criteria': f['acceptance'],
            }
            for f in sorted(FINDINGS, key=lambda x: (SEV_ORDER[x['severity']], x['id']))
        ],
        'screen_coverage': [{'screen': sc, **cells} for sc, cells in COVERAGE],
        'positive_observations': GOOD,
        'unverified': UNVERIFIED,
    }


def counts() -> collections.Counter:
    return collections.Counter(f['severity'] for f in FINDINGS)


def md(data: dict, summary: dict, status: str) -> str:
    c = counts()
    lines = [
        '# vCenter Event Assistant UI/UX 評価レポート',
        '',
        f'評価日: {AUDIT_DATE}　／　対象: {data["audit"]["target"]}',
        '',
        '## 1. 結論',
        '',
        f'指摘は {len(FINDINGS)} 件（重大 {c["重大"]}・高 {c["高"]}・中 {c["中"]}・低 {c["低"]}）。重大に当たるもの（業務の継続を妨げる・データを失う）は見つからなかった。',
        '',
        '優先して直したいのは、**エラーと読み込み中の伝え方**に関する 4 件（UX-001・002・003・004）。入力の誤りでサーバーの JSON が出る、具体的な理由が「時間をおいて」に置き換わる、取得の失敗や読み込み中が「0 件」に見える、という問題で、障害調査の場面で判断を誤らせるおそれがある。どれも `frontend/src/api.ts` のエラー文の組み立てと、一覧の状態の持ち方に原因が集まっている。',
        '',
        '次に、**WCAG 2.2 AA に適合しない箇所**（UX-007 コントラスト、UX-008 ダークのモック帯、UX-009 設定のサブタブ、UX-019 添付欄）。いずれも既存のトークンや属性の差し替えで直せる。',
        '',
        '## 2. 評価の方法',
        '',
        f'- 環境: {data["audit"]["environment"]}。本番・実データには接続していない。製品のソースコードは変更していない（8 章の git status）。',
        '- 画面: ログイン、メインタブ 9 画面（概要・イベント・ログ・グラフ・ダイジェスト・通知履歴・チャット・タイムライン・インシデント）、設定のサブタブ 10 画面（一般・vCenter・スコアルール・イベント種別ガイド・アラート・プラグイン・診断・ユーザー・認証ディレクトリ・チャット）の計 20 画面。',
        f'- 巡回: 20 画面 × 3 解像度 × 明暗 2 テーマ（計 {summary["runs"]} 回）でスクリーンショット・axe-core・寸法の計測を行い、空の DB でも 1440×900 で 19 画面を確認した（空の DB では診断が無効のため表示されない）。',
        '- 状態: 読み込み中・処理失敗（HTTP 500・通信断）・入力エラー・処理成功・セッション切れは、Playwright の route で API の応答を差し替えて再現した（accessibility/states.json）。',
        '- 業務シナリオ: イベントをインシデントに追加、概要からタイムラインの手掛かりへ、インシデントを開く、設定の vCenter を開く、の 4 つで操作回数を数えた（accessibility/scenarios.json）。',
        '- 画面一覧と状態ごとの確認範囲は 2.1 の表のとおり（確認していない組み合わせは「未検証」）。',
        '- 基準: Nielsen の 10 原則、WCAG 2.2 AA、docs/design/design-ui-ux.md、業務効率、視認性、誤操作防止、回復性、日本語表記の一貫性。',
        '- 区別: 各指摘の「根拠の種類」は、自動検査・計測・設計文書の規則に照らしたものを「客観」、評価者の判断を含むものを「主観」とした。',
        '',
        '### 2.1 画面一覧と状態の確認範囲',
        '',
        '| 画面 | ' + ' | '.join(COVERAGE_STATES) + ' |',
        '|---|' + '---|' * len(COVERAGE_STATES),
        *[f'| {sc} | ' + ' | '.join(cells[st] for st in COVERAGE_STATES) + ' |' for sc, cells in COVERAGE],
        '',
        '「S01」などは accessibility/states.json、「シナリオ A」などは accessibility/scenarios.json の ID。通常の画面は 3 解像度 × 明暗の 6 枚ずつ。',
        '',
        '## 3. 自動検査の結果（axe-core）',
        '',
        '| ルール | 1440 ライト | 1440 ダーク | 1366 ライト | 1920 ライト |',
        '|---|---|---|---|---|',
    ]
    for rule, d in summary['violation_nodes_by_rule'].items():
        lines.append(f'| {rule} | {d.get("1440_light", 0)} | {d.get("1440_dark", 0)} | {d.get("1366_light", 0)} | {d.get("1920_light", 0)} |')
    lines += [
        '',
        '数値は全画面の違反ノード数の合計（同じ部品が画面ごとに数えられる）。詳細は accessibility/axe/ と accessibility/sweep-seed.json。横スクロールは全 {} 回の巡回で {} 回。'.format(summary['runs'], summary['horizontal_scroll_runs']),
        '',
        '## 4. 指摘の一覧',
        '',
        '| ID | 重要度 | 根拠 | 概要 | 難易度 |',
        '|---|---|---|---|---|',
    ]
    for f in data['findings']:
        lines.append(f'| {f["id"]} | {f["severity"]} | {"客観" if f["basis"] == "objective" else "主観"} | {f["summary"]} | {f["difficulty"]} |')
    lines += ['', '## 5. 指摘の詳細', '']
    for f in data['findings']:
        lines += [
            f'### {f["id"]} {f["summary"]}',
            '',
            f'- **重要度**: {f["severity"]}　**根拠の種類**: {"客観（検出・計測）" if f["basis"] == "objective" else "主観（評価者の判断を含む提案）"}　**修正難易度**: {f["difficulty"]}',
            f'- **対象画面**: {"、".join(f["screens"])}',
            '- **再現手順**:',
            *[f'  {i}. {s}' for i, s in enumerate(f['reproduction_steps'], 1)],
            f'- **期待する動作**: {f["expected_behavior"]}',
            f'- **実際の動作**: {f["actual_behavior"]}',
            f'- **影響**: {f["impact"]}',
            f'- **評価基準**: {"／".join(f["criteria"])}',
            f'- **根拠**: {"／".join(f["evidence"])}',
            f'- **改善案**: {f["proposal"]}',
            f'- **改善前後の比較**: 改善前 `{f["comparison"]["before"]}`' + (f'、改善案 `{f["comparison"]["after"]}`' if f['comparison']['after'] else '（モックアップなし。改善案の文章を参照）'),
            f'- **関連するソース**: {"、".join(f["related_source"])}',
            '- **受け入れ条件**:',
            *[f'  - [ ] {a}' for a in f['acceptance_criteria']],
            f'- **スクリーンショット**: {"、".join(f"`{s}`" for s in f["screenshots"])}',
            '',
        ]
    lines += ['## 6. 良かった点', '', *[f'- {g}' for g in GOOD], '', '## 7. 未検証の項目', '', *[f'- {u}' for u in UNVERIFIED], '',
              '## 8. 製品のソースを変更していないことの確認', '', '評価を終えた時点（レポートをリポジトリに入れる前）の状態。追跡中のファイルに差分はない。レポートは当時 `reports/`（.gitignore の対象）に出力していたため一覧に出ない。ルートの `package.json`・`pnpm-lock.yaml`（未追跡）は評価を始める前から存在していたもの（作成 2026-12-06 20:23:39、評価の最初のコマンドで存在を確認）で、評価では変更していない。', '', '```', status, '```', '',
              '## 9. 次の進め方（提案）', '',
              '改善の実装は承認後に別タスクで行う。まとめ方の案:',
              '',
              '1. エラー文と一覧の状態（UX-001・002・003・004・006）: api.ts の変換と一覧の状態を 1 つの PR に。',
              '2. アクセシビリティの属性と色（UX-007・008・009・019）: トークンと属性の差し替えなので 1 つの PR に。',
              '3. メインタブと確認ダイアログ（UX-010・015）。',
              '4. 一覧の密度・表記・検証の統一（UX-011・012・013・014）。',
              '5. タッチターゲットの統一（UX-018）: タイムライン以外の画面を 44px にそろえる。',
              '',
              '### 9.1 決定した方針（2026-12-06）',
              '',
              '- UX-013: アラートのレベルの「クリティカル」と vCenter の重大度の「重大」は、別の語のままとする。',
              '- UX-018: タイムライン以外の画面の操作部品を、設計文書どおり最小高さ 44px に統一する。タイムラインは対象外。',
              '- UX-010: タブ行は横幅に合わせて収まるだけタブを表示し、「…」は横幅によらず常に表示する（当初の案 A・B は取り下げ）。',
              '',
              '### 9.2 リポジトリに入れたファイル',
              '',
              '巡回で撮ったスクリーンショット（20 画面 × 3 解像度 × 明暗）のうち、リポジトリにはこのレポートが参照するものだけを入れた。残りは `tools/` の手順で撮り直せる。axe-core の結果（accessibility/axe/）は全件を入れた。',
              '']
    return '\n'.join(lines)


def h(s: str) -> str:
    return html.escape(s)


def html_report(data: dict, summary: dict, status: str) -> str:
    c = counts()
    sev_cls = {'重大': 'crit', '高': 'high', '中': 'mid', '低': 'low'}
    rows = ''.join(
        f'<tr><td><a href="#{f["id"]}">{f["id"]}</a></td><td><span class="sev {sev_cls[f["severity"]]}">{f["severity"]}</span></td><td>{"客観" if f["basis"] == "objective" else "主観"}</td><td>{h(f["summary"])}</td><td>{h(f["difficulty"])}</td></tr>'
        for f in data['findings'])
    axe_rows = ''.join(
        f'<tr><td>{h(rule)}</td><td>{d.get("1440_light", 0)}</td><td>{d.get("1440_dark", 0)}</td><td>{d.get("1366_light", 0)}</td><td>{d.get("1920_light", 0)}</td></tr>'
        for rule, d in summary['violation_nodes_by_rule'].items())
    cards = []
    for f in data['findings']:
        after = f['comparison']['after']
        cmp_html = (f'<div class="cmp"><figure><figcaption>改善前</figcaption><a href="{h(f["comparison"]["before"])}"><img src="{h(f["comparison"]["before"])}" alt="{h(f["id"])} 改善前"></a></figure>'
                    + (f'<figure><figcaption>改善案（モックアップ）</figcaption><a href="{h(after)}"><img src="{h(after)}" alt="{h(f["id"])} 改善案"></a></figure>' if after else '<figure><figcaption>改善案</figcaption><p class="muted">モックアップなし。下の改善案の文章を参照。</p></figure>')
                    + '</div>')
        shots = ''.join(f'<a href="{h(s)}"><img class="thumb" src="{h(s)}" alt="{h(s)}"></a>' for s in f['screenshots'])
        cards.append(f'''<section class="card" id="{f["id"]}">
<h3>{f["id"]} {h(f["summary"])}</h3>
<p class="meta"><span class="sev {sev_cls[f["severity"]]}">{f["severity"]}</span> 根拠: {"客観（検出・計測）" if f["basis"] == "objective" else "主観（評価者の判断を含む提案）"}　難易度: {h(f["difficulty"])}　対象: {h("、".join(f["screens"]))}</p>
{cmp_html}
<dl>
<dt>再現手順</dt><dd><ol>{"".join(f"<li>{h(s)}</li>" for s in f["reproduction_steps"])}</ol></dd>
<dt>期待する動作</dt><dd>{h(f["expected_behavior"])}</dd>
<dt>実際の動作</dt><dd>{h(f["actual_behavior"])}</dd>
<dt>影響</dt><dd>{h(f["impact"])}</dd>
<dt>評価基準</dt><dd>{h(" ／ ".join(f["criteria"]))}</dd>
<dt>根拠</dt><dd><ul>{"".join(f"<li><code>{h(e)}</code></li>" for e in f["evidence"])}</ul></dd>
<dt>改善案</dt><dd>{h(f["proposal"])}</dd>
<dt>関連するソース</dt><dd><ul>{"".join(f"<li><code>{h(s)}</code></li>" for s in f["related_source"])}</ul></dd>
<dt>受け入れ条件</dt><dd><ul>{"".join(f"<li>{h(a)}</li>" for a in f["acceptance_criteria"])}</ul></dd>
<dt>スクリーンショット</dt><dd class="shots">{shots}</dd>
</dl></section>''')
    return f'''<!DOCTYPE html>
<html lang="ja"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>vCenter Event Assistant UI/UX 評価レポート</title>
<style>
:root{{--bg:#f2f4f8;--fg:#1a1f29;--muted:#525b68;--card:#fff;--line:#dde2e8;--link:#005ecb}}
@media (prefers-color-scheme: dark){{:root{{--bg:#000;--fg:#f2f2f7;--muted:#aeaeb2;--card:#1c1c1e;--line:#3a3a3c;--link:#409cff}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.7 -apple-system,BlinkMacSystemFont,"Segoe UI","Hiragino Sans",sans-serif}}
main{{max-width:1180px;margin:0 auto;padding:32px 24px}} a{{color:var(--link)}}
h1{{font-size:28px;margin:0 0 4px}} h2{{font-size:20px;margin:40px 0 12px;border-bottom:1px solid var(--line);padding-bottom:6px}} h3{{font-size:17px;margin:0 0 6px}}
.muted,.meta{{color:var(--muted);font-size:13px}} table{{border-collapse:collapse;width:100%;font-size:14px;background:var(--card)}} th,td{{border-bottom:1px solid var(--line);padding:8px;text-align:left;vertical-align:top}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:20px;margin:16px 0}}
.cmp{{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin:12px 0}} figure{{margin:0}} figcaption{{font-size:13px;color:var(--muted);margin-bottom:4px}}
.cmp img{{width:100%;border:1px solid var(--line);border-radius:8px}} .thumb{{width:220px;border:1px solid var(--line);border-radius:6px;margin:0 8px 8px 0}}
dl{{display:grid;grid-template-columns:140px 1fr;gap:6px 16px;margin:12px 0 0}} dt{{font-weight:600;color:var(--muted);font-size:13px}} dd{{margin:0}} dd ol,dd ul{{margin:0;padding-left:20px}}
code{{font-size:12px;word-break:break-all}} .sev{{display:inline-block;min-width:2.5em;text-align:center;border-radius:999px;padding:0 8px;font-size:12px;font-weight:700;color:#fff}}
.sev.crit{{background:#7d1f1b}} .sev.high{{background:#a8302e}} .sev.mid{{background:#825700}} .sev.low{{background:#525b68}}
td.ok{{font-size:12px}} td.nv{{font-size:12px;color:var(--muted)}} td.na{{font-size:12px;color:var(--muted);font-style:italic}}
pre{{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px;overflow:auto}}
@media (max-width:800px){{.cmp{{grid-template-columns:1fr}} dl{{grid-template-columns:1fr}}}}
</style></head><body><main>
<h1>vCenter Event Assistant UI/UX 評価レポート</h1>
<p class="muted">評価日 {AUDIT_DATE}　／　{h(data["audit"]["target"])}</p>
<h2>1. 結論</h2>
<p>指摘は {len(FINDINGS)} 件（重大 {c["重大"]}・高 {c["高"]}・中 {c["中"]}・低 {c["低"]}）。重大に当たるもの（業務の継続を妨げる・データを失う）は見つからなかった。</p>
<p>優先して直したいのは、<strong>エラーと読み込み中の伝え方</strong>に関する 4 件（UX-001・002・003・004）。入力の誤りでサーバーの JSON が出る、具体的な理由が「時間をおいて」に置き換わる、取得の失敗や読み込み中が「0 件」に見える、という問題で、障害調査の場面で判断を誤らせるおそれがある。次に、WCAG 2.2 AA に適合しない箇所（UX-007・008・009・019）。いずれも既存のトークンや属性の差し替えで直せる。</p>
<h2>2. 評価の方法</h2>
<ul>
<li>環境: {h(data["audit"]["environment"])}。本番・実データには接続していない。製品のソースコードは変更していない（8 章）。</li>
<li>20 画面 × 3 解像度（1920×1080・1440×900・1366×768）× 明暗 2 テーマ、計 {summary["runs"]} 回の巡回でスクリーンショット・axe-core・寸法を記録。空の DB でも 1440×900 で確認。</li>
<li>読み込み中・処理失敗・入力エラー・処理成功・セッション切れは、API の応答を差し替えて再現（accessibility/states.json）。業務シナリオ 4 つで操作回数を計測（accessibility/scenarios.json）。</li>
<li>根拠の種類: 自動検査・計測・設計文書の規則に照らしたものを「客観」、評価者の判断を含むものを「主観」とした。</li>
</ul>
<h2>2.1 画面一覧と状態の確認範囲</h2>
<table><tr><th>画面</th>{''.join(f'<th>{h(st)}</th>' for st in COVERAGE_STATES)}</tr>{''.join('<tr><td>' + h(sc) + '</td>' + ''.join(f'<td class="{"ok" if cells[st].startswith("確認済") else ("na" if cells[st] == "該当なし" else "nv")}">' + h(cells[st]) + '</td>' for st in COVERAGE_STATES) + '</tr>' for sc, cells in COVERAGE)}</table>
<p class="muted">「S01」などは accessibility/states.json、「シナリオ A」などは accessibility/scenarios.json の ID。</p>
<h2>3. 自動検査の結果（axe-core、違反ノード数の合計）</h2>
<table><tr><th>ルール</th><th>1440 ライト</th><th>1440 ダーク</th><th>1366 ライト</th><th>1920 ライト</th></tr>{axe_rows}</table>
<p class="muted">同じ部品が画面ごとに数えられる。横スクロールは全 {summary["runs"]} 回の巡回で {summary["horizontal_scroll_runs"]} 回。</p>
<h2>4. 指摘の一覧</h2>
<table><tr><th>ID</th><th>重要度</th><th>根拠</th><th>概要</th><th>難易度</th></tr>{rows}</table>
<h2>5. 指摘の詳細</h2>
{"".join(cards)}
<h2>6. 良かった点</h2><ul>{"".join(f"<li>{h(g)}</li>" for g in GOOD)}</ul>
<h2>7. 未検証の項目</h2><ul>{"".join(f"<li>{h(u)}</li>" for u in UNVERIFIED)}</ul>
<h2>8. 製品のソースを変更していないことの確認</h2><p>評価を終えた時点（レポートをリポジトリに入れる前）の状態。追跡中のファイルに差分はない。レポートは当時 <code>reports/</code>（.gitignore の対象）に出力していたため一覧に出ない。ルートの <code>package.json</code>・<code>pnpm-lock.yaml</code>（未追跡）は評価を始める前から存在していたもの（作成 2026-12-06 20:23:39）で、評価では変更していない。</p><pre>{h(status)}</pre>
<h2>9. 次の進め方（提案）</h2><p>改善の実装は承認後に別タスクで行う。まとめ方の案:</p>
<ol><li>エラー文と一覧の状態（UX-001・002・003・004・006）</li><li>アクセシビリティの属性と色（UX-007・008・009・019）</li><li>メインタブと確認ダイアログ（UX-010・015）</li><li>一覧の密度・表記・検証の統一（UX-011・012・013・014）</li><li>タッチターゲットの統一（UX-018）: タイムライン以外の画面を 44px にそろえる</li></ol>
<h3>9.1 決定した方針（2026-12-06）</h3><ul><li>UX-013: アラートのレベルの「クリティカル」と vCenter の重大度の「重大」は、別の語のままとする。</li><li>UX-018: タイムライン以外の画面の操作部品を、設計文書どおり最小高さ 44px に統一する。タイムラインは対象外。</li><li>UX-010: タブ行は横幅に合わせて収まるだけタブを表示し、「…」は横幅によらず常に表示する（当初の案 A・B は取り下げ）。</li></ul>
<h3>9.2 リポジトリに入れたファイル</h3><p>巡回で撮ったスクリーンショット（20 画面 × 3 解像度 × 明暗）のうち、リポジトリにはこのレポートが参照するものだけを入れた。残りは <code>tools/</code> の手順で撮り直せる。axe-core の結果（accessibility/axe/）は全件を入れた。</p>
</main></body></html>'''


def main() -> None:
    missing = check_paths()
    if missing:
        print('存在しない画像:', *missing, sep='\n  ')
        sys.exit(1)
    summary = axe_summary()
    data = build_json(summary)
    status = AUDIT_TIME_GIT_STATUS
    (ROOT / 'findings.json').write_text(json.dumps(data, ensure_ascii=False, indent=2))
    (ROOT / 'report.md').write_text(md(data, summary, status))
    (ROOT / 'report.html').write_text(html_report(data, summary, status))
    print('findings:', len(FINDINGS), dict(counts()))
    print('axe runs:', summary['runs'], 'rules:', list(summary['violation_nodes_by_rule']))


if __name__ == '__main__':
    main()
