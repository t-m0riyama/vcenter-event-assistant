"""文言・属性・方針の指摘の「改善前後」カードを proposals/ に HTML で作る（PNG 化は proposals.mjs）。"""
import os
from html import escape as e
from pathlib import Path

# 出力先は AUDIT_OUT（README の手順 3）。無ければこのスクリプトの一つ上のディレクトリ
OUT = Path(os.environ.get('AUDIT_OUT') or Path(__file__).resolve().parent.parent) / 'proposals'
OUT.mkdir(parents=True, exist_ok=True)
CARDS = {
    'P-UX-002_error-reason': ('UX-002 サーバーの理由を伝える', [
        ('改善前（実測）', 'banner', 'リクエストに失敗しました。時間をおいて再度お試しください。', '応答は 400 {"detail":"host could not be resolved: audit-demo.invalid"}'),
        ('改善案', 'banner', 'ホスト名「audit-demo.invalid」を解決できません。ホスト名または IP アドレスを確認してください。', '「時間をおいて」は 5xx・429・通信断のときだけ'),
    ]),
    'P-UX-005_connection-test': ('UX-005 接続テストの実行中と結果', [
        ('改善前（実装）', 'code', '[接続テスト] ← 押しても変化なし\nalert(JSON.stringify(r, null, 2))\n（応答の JSON をそのまま整形して表示）', 'ブラウザの alert に JSON（成功時。ソースで確認）'),
        ('改善案', 'status', '[テスト中…]（無効）\n→ ✓ 接続できました（mock-demo-vc）\n  本番では SSL 証明書の検証を有効にしてください', '行の下に role="status" で表示'),
    ]),
    'P-UX-006_network-error': ('UX-006 通信断のメッセージ', [
        ('改善前（実測）', 'banner', 'Failed to fetch', '別の帯に「収集状況を更新できません: Failed to fetch」'),
        ('改善案', 'banner', 'サーバーに接続できません。ネットワークとサーバーの状態を確認してください。', 'TypeError を api.ts で日本語の ApiError に変換'),
    ]),
    'P-UX-009_subtab-aria': ('UX-009 設定のサブタブの選択状態', [
        ('改善前（実装）', 'code', '<button type="button" class="active"\n        aria-selected="true">vCenter</button>', 'axe aria-allowed-attr。role のない button に aria-selected は不可'),
        ('改善案', 'code', '<button type="button" class="active"\n        aria-current="page">vCenter</button>', 'メインタブ（MainTabNavigation）と同じ規則'),
    ]),
    'P-UX-012_vcenter-table': ('UX-012 vCenter 一覧の短い値', [
        ('改善前（実測）', 'table', 'は\nい', '「有効」列の「はい」が 1 文字ずつ改行'),
        ('改善案', 'table', '有効', 'white-space: nowrap とバッジで 1 行に'),
    ]),
    'P-UX-013_terms': ('UX-013 表記の統一（例）', [
        ('改善前（実測）', 'list', 'CSV をダウンロード ／ CSVをダウンロード\nCPU 閾値（%） ／ CPU 使用率のしきい値（%）\nMemory 閾値（%） ／ メモリ使用率のしきい値（%）\n全て ／ すべて\nall ／ daily ／ weekly ／ monthly', 'accessibility/texts-seed.json から'),
        ('改善案', 'list', 'CSV をダウンロード\nCPU 使用率のしきい値（%）\nメモリ使用率のしきい値（%）\nすべて\nすべて ／ 日次 ／ 週次 ／ 月次', '用語集を docs/design/design-ui-ux.md に追加'),
    ]),
    'P-UX-016_empty-guide': ('UX-016 vCenter が 0 台のときの案内', [
        ('改善前（実測）', 'plain', '登録 vCenter 0\n対象の vCenter はありません。', '次の操作の案内なし'),
        ('改善案', 'cta', 'vCenter が登録されていません。イベントを収集するには、まず接続先を登録してください。', '[vCenter を登録する]（admin のとき。閲覧者には依頼の案内）'),
    ]),
    'P-UX-017_login-focus': ('UX-017 ログイン失敗後のフォーカス', [
        ('改善前（実測）', 'plain', 'エラー表示後、document.activeElement = BODY\nパスワード欄は空', 'Tab で欄まで戻る必要がある'),
        ('改善案', 'plain', 'エラー表示後、パスワード欄にフォーカス\nすぐに入力し直せる', 'エラー文は role="alert" のまま'),
    ]),
    'P-UX-018_target-size': ('UX-018 タッチターゲットの統一（タイムライン以外）', [
        ('現状（1440・ライト、44px 未満の操作部品の実測）', 'list', 'タイムライン以外の 19 画面で計 257 件\nイベント 56 ／ 概要 34 ／ ログ 21 ／ 設定の各画面 12〜13 件\n例: 灰色のボタン 32〜36px、「使い方を表示」22px', 'タイムラインは 57 件（対象外）'),
        ('決定した方針（2026-12-06）', 'list', 'タイムライン以外の画面の操作部品は最小高さ 44px に統一\nタイムラインは情報の密度を優先して対象外\n行内リンクなど WCAG 2.5.8 の例外は設計文書に明記', '設計文書 1.1 に例外を追記してから部品を合わせる'),
    ]),
    'P-UX-019_file-input': ('UX-019 チャットの添付欄', [
        ('改善前（実装・実測）', 'code', '<input type="file" class="chat-panel__attachment-input">\n<!-- 1px に縮めて隠す。Tab の 16 回目で止まる。名前なし -->', 'axe label 違反'),
        ('改善案', 'code', '<input type="file" class="chat-panel__attachment-input"\n       tabindex="-1" aria-hidden="true">\n<button>ファイルを添付</button>', '操作は隣のボタンに一本化'),
    ]),
}


def block(kind: str, text: str) -> str:
    t = e(text).replace('\n', '<br>')
    if kind == 'banner':
        return f'<div class="banner-err">{t}</div>'
    if kind == 'code':
        return f'<pre class="raw" style="background:var(--color-background-secondary);padding:12px;border-radius:8px;margin:0;white-space:pre-wrap">{e(text)}</pre>'
    if kind == 'status':
        return f'<div style="border:1px solid var(--color-border);border-radius:10px;padding:12px;background:var(--color-success-surface);color:var(--color-success-text)">{t}</div>'
    if kind == 'table':
        return f'<table style="width:200px"><tr><th style="width:60px">有効</th><th>ユーザー</th></tr><tr><td style="width:24px">{t}</td><td>mock-user</td></tr></table>'
    if kind == 'cta':
        return f'<div class="panel"><p style="margin:0 0 12px">{t}</p><button class="btn btn--filled">vCenter を登録する</button></div>'
    return f'<div class="panel">{t}</div>'


for name, (title, sides) in CARDS.items():
    secs = ''.join(
        f'<section><h2 class="{"tag-before" if i == 0 else "tag-after"}">{e(h)}</h2>{block(k, t)}<p class="note">{e(n)}</p></section>'
        for i, (h, k, t, n) in enumerate(sides))
    (OUT / f'{name}.html').write_text(f'<!DOCTYPE html><html lang="ja"><head><meta charset="utf-8"><link rel="stylesheet" href="_base.css"><title>{e(title)}</title></head><body><h1 style="font-size:17px;margin:0 0 16px">{e(title)}</h1><div class="cmp">{secs}</div></body></html>')
print(len(CARDS), 'cards')
