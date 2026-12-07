/**
 * @vitest-environment happy-dom
 */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import type { ReactElement } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AlertRulesPanel } from './AlertRulesPanel'
import { EventTypeGuidesPanel } from './EventTypeGuidesPanel'
import { ScoreRulesPanel } from './ScoreRulesPanel'

/**
 * 設定の削除の確認（Issue #528）。ブラウザ標準の confirm() ではなくアプリの確認ダイアログで、
 * 対象の名前と影響を示し、「削除する」で消す。サブタブを離れたら確認を取りやめにする。
 */

function json(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
}

type Case = {
  readonly name: string
  readonly listUrl: string
  readonly rows: unknown[]
  readonly deleteUrl: string
  readonly render: (active: boolean) => ReactElement
  /** 一覧の行の削除ボタンを出す（折りたたんだ行は開く） */
  readonly openRow: () => Promise<HTMLElement>
  readonly title: string
  readonly texts: readonly string[]
}

const cases: Case[] = [
  {
    name: 'スコアルール',
    listUrl: '/api/event-score-rules',
    rows: [{ id: 3, event_type: 'vim.event.VmPoweredOffEvent', score_delta: 20 }],
    deleteUrl: '/api/event-score-rules/3',
    render: (active) => <ScoreRulesPanel onError={vi.fn()} active={active} />,
    openRow: async () => (await screen.findByDisplayValue('20')).closest('tr')!,
    title: 'スコアルールの削除',
    texts: [
      'イベント種別「vim.event.VmPoweredOffEvent」のスコアルールを削除しますか？',
      'この種別の既存イベントのスコアは、ルールなしのベースに戻ります。この操作は元に戻せません。',
    ],
  },
  {
    name: 'イベント種別ガイド',
    listUrl: '/api/event-type-guides',
    rows: [{ id: 5, event_type: 'vim.event.HostConnectionLostEvent', general_meaning: 'ホストとの接続が切れた', action_required: true }],
    deleteUrl: '/api/event-type-guides/5',
    render: (active) => <EventTypeGuidesPanel onError={vi.fn()} active={active} />,
    openRow: async () => {
      const summary = await screen.findByLabelText(/^vim\.event\.HostConnectionLostEvent/, { selector: 'summary' })
      fireEvent.click(summary)
      return summary.closest('details')!
    },
    title: 'イベント種別ガイドの削除',
    texts: [
      'イベント種別「vim.event.HostConnectionLostEvent」のガイドを削除しますか？',
      '意味・原因・対処方法の説明と、「対処が必要」の強調表示がなくなります。この操作は元に戻せません。',
    ],
  },
  {
    name: 'アラートルール',
    listUrl: '/api/alerts/rules',
    rows: [{
      id: 7, name: 'High score', rule_type: 'event_score', is_enabled: true, alert_level: 'critical',
      config: { threshold: 80, cooldown_minutes: 30 }, created_at: '2026-10-01T00:00:00Z', revision: '11111111-1111-4111-8111-111111111111',
    }],
    deleteUrl: '/api/alerts/rules/7',
    render: (active) => <AlertRulesPanel onError={vi.fn()} active={active} />,
    openRow: async () => {
      const summary = await screen.findByLabelText(/^High score、/, { selector: 'summary' })
      fireEvent.click(summary)
      return summary.closest('details')!
    },
    title: 'アラートルールの削除',
    texts: [
      'アラートルール「High score」を削除しますか？',
      'このルールで発火中のアラート、通知履歴、待機中の通知も削除されます。インシデントに紐付けたアラートは残ります。',
    ],
  },
]

describe.each(cases)('$name の削除の確認', (c) => {
  let deletes: string[]

  beforeEach(() => {
    deletes = []
    // ブラウザ標準の confirm() に戻ったら、確定しないので削除のテストが落ちる
    vi.stubGlobal('confirm', vi.fn(() => false))
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input)
      if (init?.method === 'DELETE') {
        deletes.push(url)
        return new Response(null, { status: 204 })
      }
      if (url.split('?')[0] === c.listUrl) return json(deletes.length > 0 ? [] : c.rows)
      if (url === '/api/metrics/catalog') return json({ metrics: [] })
      return json({}, 404)
    }))
  })

  afterEach(() => vi.unstubAllGlobals())

  async function openConfirm() {
    const row = await c.openRow()
    fireEvent.click(within(row).getByRole('button', { name: '削除' }))
    return screen.findByRole('alertdialog', { name: c.title })
  }

  it('対象の名前と影響を示し、「削除する」で消す', async () => {
    render(c.render(true))
    const dialog = await openConfirm()
    for (const text of c.texts) expect(dialog).toHaveTextContent(text)
    expect(deletes).toEqual([])
    fireEvent.click(within(dialog).getByRole('button', { name: '削除する' }))
    await waitFor(() => expect(deletes).toEqual([c.deleteUrl]))
    expect(globalThis.confirm).not.toHaveBeenCalled()
  })

  it('キャンセルしたら消さない', async () => {
    render(c.render(true))
    const dialog = await openConfirm()
    fireEvent.click(within(dialog).getByRole('button', { name: 'キャンセル' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(deletes).toEqual([])
  })

  it('確認を開いたままサブタブを離れたら、確認を取りやめにして消さない', async () => {
    const view = render(c.render(true))
    await openConfirm()
    view.rerender(c.render(false))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    view.rerender(c.render(true))
    await new Promise((resolve) => setTimeout(resolve, 0))
    // 隠しただけで待ち続けていたら、戻ったときに確認が出直す
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(deletes).toEqual([])
  })
})
