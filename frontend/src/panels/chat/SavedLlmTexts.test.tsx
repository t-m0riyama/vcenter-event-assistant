/**
 * @vitest-environment happy-dom
 */
import { readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { INCIDENT_LLM_OLD_SERVER } from '../../api/incidentLlmTexts'
import { GENERATED, ORIGINAL_HOST } from '../../test/incidentLlmFixtures'
import { SavedLlmTexts } from './SavedLlmTexts'

const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json' } })
const row = (id: number) => ({
  id, incident_id: `${String(id).padStart(8, '0')}-1111-4111-8111-111111111111`, kind: 'investigation_summary', target_scope: 'all',
  period_from: '2026-03-22T00:00:00Z', period_to: '2026-03-22T01:00:00Z', generated_by: 'alice',
  generated_at: '2026-03-22T01:05:00Z', input_sha256: 'a'.repeat(64), incident_title: `件名${id}`, incident_status: 'open',
})
const page = (ids: number[], next: string | null = null) => json({ items: ids.map(row), next_cursor: next })
const saved = (id: number) => json({ ...GENERATED, ...row(id), dropped_sentences: undefined })

/** `hang` は、要求が止められるまで応答しない（止められた理由で失敗する）。 */
type Reply = Response | Promise<Response> | 'hang'
/** 一覧の応答（出した順に使う）と、1 件の応答。 */
let lists: Reply[] = []
let texts: Reply[] = []
let calls: { url: string; signal: AbortSignal }[] = []
const listCalls = () => calls.filter(({ url }) => url.startsWith('/api/incident-llm-texts'))
const textCalls = () => calls.filter(({ url }) => url.startsWith('/api/incidents/'))

function deferred() {
  let resolve!: (r: Response) => void
  const promise = new Promise<Response>((r) => { resolve = r })
  return { promise, resolve: (r: Response) => act(async () => { resolve(r); await promise }) }
}

const tree = (active = true) => <SavedLlmTexts active={active} timeZone="UTC" />
const section = () => screen.queryByRole('region', { name: '保存した要約' })
const button = (name: string | RegExp) => screen.getByRole('button', { name })
const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })

beforeEach(() => {
  lists = []
  texts = []
  calls = []
  vi.stubGlobal('fetch', vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input)
    calls.push({ url, signal: init!.signal! })
    const reply = (url.startsWith('/api/incident-llm-texts') ? lists : texts).shift()
    if (reply === 'hang') {
      return new Promise((_, reject) => { init!.signal!.addEventListener('abort', () => reject(init!.signal!.reason as Error)) })
    }
    return Promise.resolve(reply ?? json({ detail: 'モックの応答が無い' }, 500))
  }))
})
afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  document.getElementById('draft')?.remove()
})

/** 区画の外の入力欄（チャットの下書きの代わり）。 */
function draftBox() {
  const input = document.createElement('input')
  input.id = 'draft'
  document.body.append(input)
  return input
}

/** 時間切れを手で起こす。要求ごとに 30 秒の時間切れが付くことも確かめる。 */
function manualTimeouts() {
  const controllers: AbortController[] = []
  const spy = vi.spyOn(AbortSignal, 'timeout').mockImplementation(() => {
    const controller = new AbortController()
    controllers.push(controller)
    return controller.signal
  })
  return {
    expire: () => act(async () => {
      expect(spy).toHaveBeenLastCalledWith(30_000)
      controllers.at(-1)!.abort(new DOMException('signal timed out', 'TimeoutError'))
    }),
  }
}
const TIMEOUT_TEXT = '30 秒以内に応答がありませんでした。'

describe('SavedLlmTexts: 出す・出さない（計画書 7.2）', () => {
  it('行があれば、インシデント・状態・種類・期間・生成の時刻と人を出し、インシデントの詳細へのリンクを付ける', async () => {
    lists = [page([1, 2])]
    render(tree())
    const items = within(await screen.findByRole('list', { name: '保存した要約' })).getAllByRole('listitem')
    expect(items).toHaveLength(2)
    expect(items[0]).toHaveTextContent('調査の要約')
    expect(items[0]).toHaveTextContent('対応中')
    expect(items[0]).toHaveTextContent(/生成: .+（alice）/)
    expect(items[0]).toHaveTextContent(/期間: .+ ～ .+/)
    expect(within(items[0]).getByRole('link', { name: '件名1（ID 00000001）' })).toHaveAttribute('href', `#/incidents/${row(1).incident_id}`)
    expect(screen.queryByRole('button', { name: '続きを読み込む' })).not.toBeInTheDocument()
  })

  it('最初の応答まで・0 件・経路の無い古いサーバー（404）では、区画ごと出さない', async () => {
    const wait = deferred()
    lists = [wait.promise]
    const first = render(tree())
    expect(section()).toBeNull()
    await wait.resolve(page([]))
    expect(section()).toBeNull()
    first.unmount()
    lists = [json({ detail: 'Not Found' }, 404)]
    render(tree())
    await settle()
    expect(listCalls()).toHaveLength(2)
    expect(section()).toBeNull()
  })

  it('応答の形が合わなければ、検査の細目ではなくサーバーの版が古いと出す', async () => {
    lists = [json({ items: [{ ...row(1), input_sha256: undefined }], next_cursor: null })]
    render(tree())
    expect(await screen.findByRole('alert')).toHaveTextContent(INCIDENT_LLM_OLD_SERVER)
    expect(screen.getByRole('alert')).not.toHaveTextContent('input_sha256')
  })

  it('失敗したら理由と再試行を出す。再試行で 0 件になっても、出した区画は空の文で残す', async () => {
    lists = [json({ detail: '落ちた' }, 500), page([])]
    render(tree())
    expect(await screen.findByRole('alert')).toHaveTextContent('保存した要約を取得できませんでした。')
    expect(screen.queryByText('保存した要約はありません。')).not.toBeInTheDocument()
    fireEvent.click(button('保存した要約を再試行'))
    expect(await screen.findByText('保存した要約はありません。')).toBeInTheDocument()
    await waitFor(() => expect(document.activeElement).toHaveClass('list-state'))
  })

  it('一覧の取得は 30 秒で諦める', async () => {
    const timeouts = manualTimeouts()
    lists = ['hang']
    render(tree())
    await timeouts.expire()
    expect(await screen.findByRole('alert')).toHaveTextContent(TIMEOUT_TEXT)
  })

  it('区画を出した後の読み直しが 404 なら、「ありません」ではなくサーバーの版が古いと出す', async () => {
    lists = [page([1]), json({ detail: 'Not Found' }, 404)]
    render(tree())
    fireEvent.click(await screen.findByRole('button', { name: '一覧を読み直す' }))
    expect(await screen.findByText(INCIDENT_LLM_OLD_SERVER)).toBeInTheDocument()
    expect(screen.queryByText('保存した要約はありません。')).not.toBeInTheDocument()
    expect(screen.queryByText(/一覧を読み直しました/)).not.toBeInTheDocument()
  })
})

describe('SavedLlmTexts: 行を開く', () => {
  it('開くと 1 件を読んで文・モデル・根拠のリンクを出し、フォーカスはボタンに残す。閉じて開き直しても読み直さない', async () => {
    lists = [page([1])]
    texts = [saved(1)]
    render(tree())
    const open = await screen.findByRole('button', { name: /^文を開く: 調査の要約・件名1（ID 00000001）・生成 / })
    expect(open).toHaveAttribute('aria-expanded', 'false')
    open.focus()
    fireEvent.click(open)
    const result = await screen.findByRole('region', { name: 'LLM の文（調査の要約）' })
    expect(result).toHaveTextContent(`${ORIGINAL_HOST} の接続が切れました。`)
    expect(result).toHaveTextContent('モデル: openai / gpt-test')
    expect(within(result).getAllByRole('link')[0]).toHaveAttribute('href', expect.stringMatching(/^#\/timeline/))
    expect(textCalls().map(({ url }) => url)).toEqual([`/api/incidents/${row(1).incident_id}/llm-texts/1`])
    expect(open).toHaveAttribute('aria-expanded', 'true')
    expect(open).toHaveFocus()
    fireEvent.click(open)
    expect(screen.queryByRole('region', { name: 'LLM の文（調査の要約）' })).not.toBeInTheDocument()
    expect(open).toHaveFocus()
    fireEvent.click(open)
    expect(screen.getByRole('region', { name: 'LLM の文（調査の要約）' })).toBeInTheDocument()
    expect(textCalls()).toHaveLength(1)
  })

  it('読んでいる間に閉じると要求を取り消し、遅れて届いた失敗も、開き直した行に出さない', async () => {
    const late = deferred()
    lists = [page([1])]
    texts = [late.promise, saved(1)]
    render(tree())
    fireEvent.click(await screen.findByRole('button', { name: /^文を開く/ }))
    expect(screen.getByText('文を読み込み中…')).toBeInTheDocument()
    fireEvent.click(button(/^文を閉じる/))
    expect(textCalls()[0].signal.aborted).toBe(true)
    fireEvent.click(button(/^文を開く/))
    await screen.findByRole('region', { name: 'LLM の文（調査の要約）' })
    await late.resolve(json({ detail: '遅い失敗' }, 500))
    await settle()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('削除された文（404）はそう出す。再試行で読めたら、消えたボタンの代わりに文の見出しへフォーカスを移す', async () => {
    lists = [page([1])]
    texts = [json({ detail: 'x' }, 404), saved(1)]
    render(tree())
    fireEvent.click(await screen.findByRole('button', { name: /^文を開く/ }))
    expect(await screen.findByRole('alert')).toHaveTextContent('削除された可能性があります')
    button('文の取得を再試行').focus()
    fireEvent.click(button('文の取得を再試行'))
    await waitFor(() => expect(screen.getByRole('heading', { name: 'LLM の文（調査の要約）' })).toHaveFocus())
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

describe('SavedLlmTexts: 行を開く（待つ間の操作）', () => {
  const open = async () => {
    const toggle = await screen.findByRole('button', { name: /^文を開く/ })
    toggle.focus()
    fireEvent.click(toggle)
  }

  it('再試行の応答を待つ間に入力欄へ移ったら、読めてもフォーカスを奪わない', async () => {
    const late = deferred()
    lists = [page([1])]
    texts = [json({ detail: '落ちた' }, 500), late.promise]
    render(tree())
    await open()
    const retry = await screen.findByRole('button', { name: '文の取得を再試行' })
    retry.focus()
    fireEvent.click(retry)
    const draft = draftBox()
    draft.focus()
    await late.resolve(saved(1))
    await screen.findByRole('region', { name: 'LLM の文（調査の要約）' })
    expect(draft).toHaveFocus()
  })

  it('最初に開いたときも、応答を待つ間に移ったフォーカスを奪わない', async () => {
    const late = deferred()
    lists = [page([1])]
    texts = [late.promise]
    render(tree())
    await open()
    const draft = draftBox()
    draft.focus()
    await late.resolve(saved(1))
    await screen.findByRole('region', { name: 'LLM の文（調査の要約）' })
    expect(draft).toHaveFocus()
  })

  it('本文の取得は 30 秒で諦める', async () => {
    const timeouts = manualTimeouts()
    lists = [page([1])]
    texts = ['hang']
    render(tree())
    await open()
    await timeouts.expire()
    expect(await screen.findByRole('alert')).toHaveTextContent(TIMEOUT_TEXT)
  })

  it('読めたら role="status" で知らせ、閉じたら消す', async () => {
    lists = [page([1])]
    texts = [saved(1)]
    render(tree())
    await open()
    expect(await screen.findByText('文を表示しました。')).toHaveAttribute('role', 'status')
    fireEvent.click(button(/^文を閉じる/))
    expect(screen.queryByText('文を表示しました。')).not.toBeInTheDocument()
  })

  it('モデルと生成した人の行は、区切りの無い長い名前でも折り返す（タイムラインと同じ部品とクラス）', async () => {
    lists = [page([1])]
    texts = [saved(1)]
    render(tree())
    await open()
    expect(await screen.findByText(/^モデル: /)).toHaveClass('llm-result__meta')
    const css = readFileSync(path.join(path.dirname(fileURLToPath(import.meta.url)), '../timeline/LlmResult.css'), 'utf8')
    expect(css).toMatch(/\.llm-result__meta \{[^}]*overflow-wrap: anywhere/)
  })
})

describe('SavedLlmTexts: 続きと読み直し', () => {
  const pressMore = async () => {
    const more = await screen.findByRole('button', { name: '続きを読み込む' })
    more.focus()
    fireEvent.click(more)
    return more
  }

  it('続きの取得は 30 秒で諦める', async () => {
    const timeouts = manualTimeouts()
    lists = [page([1], 'c1'), 'hang']
    render(tree())
    await pressMore()
    await timeouts.expire()
    expect(await screen.findByRole('alert')).toHaveTextContent(`続きを取得できませんでした。${TIMEOUT_TEXT}`)
  })

  it.each([
    [404, INCIDENT_LLM_OLD_SERVER],
    [422, '「一覧を読み直す」で先頭から読み直してください。'],
  ])('続きの %i は、サーバーの文ではなく決まった文にする', async (status, text) => {
    lists = [page([1], 'c1'), json({ detail: 'Invalid cursor' }, status)]
    render(tree())
    await pressMore()
    expect(await screen.findByRole('alert')).toHaveTextContent(text)
    expect(screen.getByRole('alert')).not.toHaveTextContent('Invalid cursor')
    expect(screen.getByRole('link', { name: /件名1/ })).toBeInTheDocument()
  })

  it('読み直している間は、続きを読まない（古い一覧に足して、読み直した一覧を上書きしない）', async () => {
    const late = deferred()
    lists = [page([2], 'c1'), late.promise]
    render(tree())
    const more = await screen.findByRole('button', { name: '続きを読み込む' })
    fireEvent.click(button('一覧を読み直す'))
    expect(more).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(more)
    await settle()
    expect(listCalls().map(({ url }) => url)).toEqual(['/api/incident-llm-texts', '/api/incident-llm-texts'])
    await late.resolve(page([3, 2], 'c1'))
    expect(await screen.findByRole('link', { name: /件名3/ })).toBeInTheDocument()
  })

  it('最後の続きを待つ間に入力欄へ移ったら、フォーカスを奪わない', async () => {
    const late = deferred()
    lists = [page([2], 'c1'), late.promise]
    render(tree())
    await pressMore()
    const draft = draftBox()
    draft.focus()
    await late.resolve(page([1]))
    await screen.findByRole('link', { name: /件名1/ })
    expect(draft).toHaveFocus()
  })

  it('最後の続きが 0 件なら、消えたボタンの代わりに区画の見出しへフォーカスを移す', async () => {
    lists = [page([2], 'c1'), page([])]
    render(tree())
    await pressMore()
    await waitFor(() => expect(screen.getByRole('heading', { name: '保存した要約' })).toHaveFocus())
  })

  it('「一覧を読み直す」を押したときだけ、読み直したことを知らせる（タブに戻ったときは知らせない）', async () => {
    lists = [page([1]), page([2, 1]), page([3, 2, 1])]
    const view = render(tree())
    fireEvent.click(await screen.findByRole('button', { name: '一覧を読み直す' }))
    expect(await screen.findByText('一覧を読み直しました（2 件）。')).toHaveAttribute('role', 'status')
    view.rerender(tree(false))
    view.rerender(tree())
    await screen.findByRole('link', { name: /件名3/ })
    expect(screen.queryByText(/一覧を読み直しました/)).not.toBeInTheDocument()
  })

  it('カーソルで続きを足し、続きが無くなったら足した最初の行へフォーカスを移す', async () => {
    lists = [page([3], 'c1'), page([2, 1])]
    render(tree())
    const more = await screen.findByRole('button', { name: '続きを読み込む' })
    more.focus()
    fireEvent.click(more)
    await waitFor(() => expect(button(/^文を開く.*件名2/)).toHaveFocus())
    expect(listCalls()[1].url).toBe('/api/incident-llm-texts?cursor=c1')
    expect(screen.getAllByRole('link')).toHaveLength(3)
    expect(screen.getByText('2 件を読み足しました（表示中 3 件）。')).toBeInTheDocument()
    expect(more).not.toBeInTheDocument()
  })

  it('続きの失敗では読めた分を残し、件数と理由を出して、同じ所から読み直せる', async () => {
    lists = [page([2], 'c1'), json({ detail: '落ちた' }, 500), page([1], 'c2')]
    render(tree())
    const more = await screen.findByRole('button', { name: '続きを読み込む' })
    more.focus()
    fireEvent.click(more)
    fireEvent.click(more) // 読んでいる間の二度押しは送らない。
    expect(await screen.findByRole('alert')).toHaveTextContent(/続きを取得できませんでした。.*新しい順の 1 件/)
    expect(listCalls()).toHaveLength(2)
    fireEvent.click(more)
    expect(await screen.findByRole('link', { name: /件名1/ })).toBeInTheDocument()
    expect(listCalls()[2].url).toBe('/api/incident-llm-texts?cursor=c1')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(more).toHaveFocus()
  })

  it('続きを読んでいる間に読み直したら、続きの要求を取り消して遅い応答を足さない', async () => {
    const late = deferred()
    lists = [page([2], 'c1'), late.promise, page([3, 2], 'c1')]
    render(tree())
    fireEvent.click(await screen.findByRole('button', { name: '続きを読み込む' }))
    fireEvent.click(button('一覧を読み直す'))
    await screen.findByRole('link', { name: /件名3/ })
    expect(listCalls()[1].signal.aborted).toBe(true)
    await late.resolve(page([1]))
    await settle()
    expect(screen.queryByRole('link', { name: /件名1/ })).not.toBeInTheDocument()
    expect(button('続きを読み込む')).not.toHaveAttribute('aria-disabled')
  })

  it('タブを往復すると読み足した件数まで取り直し、開いた行は開いたまま、新しい行が先頭に入る', async () => {
    lists = [page([2], 'c1'), page([1]), page([3, 2], 'c2')]
    texts = [saved(2)]
    const view = render(tree())
    fireEvent.click(await screen.findByRole('button', { name: '続きを読み込む' }))
    await screen.findByRole('link', { name: /件名1/ })
    fireEvent.click(button(/^文を開く.*件名2/))
    await screen.findByRole('region', { name: 'LLM の文（調査の要約）' })
    view.rerender(tree(false))
    expect(listCalls()).toHaveLength(2)
    view.rerender(tree())
    expect(await screen.findByRole('link', { name: /件名3/ })).toBeInTheDocument()
    expect(button(/^文を閉じる.*件名2/)).toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'LLM の文（調査の要約）' })).toBeInTheDocument()
    expect(textCalls()).toHaveLength(1)
    expect(listCalls()).toHaveLength(3)
  })

  it('読み直しは、表示中の件数に届くまでページを続けて読む', async () => {
    lists = [page([4, 3], 'c1'), page([2, 1], 'c2'), page([4, 3], 'c1'), page([2, 1], 'c2')]
    render(tree())
    fireEvent.click(await screen.findByRole('button', { name: '続きを読み込む' }))
    await screen.findByRole('link', { name: /件名1/ })
    fireEvent.click(button('一覧を読み直す'))
    await waitFor(() => expect(listCalls().map(({ url }) => url.split('?')[1])).toEqual([undefined, 'cursor=c1', undefined, 'cursor=c1']))
    await waitFor(() => expect(button('一覧を読み直す')).not.toHaveAttribute('aria-disabled'))
    expect(screen.getAllByRole('link')).toHaveLength(4)
  })

  it('読み直しが失敗したら一覧と開いた文を残し、押したボタンのフォーカスも残す', async () => {
    lists = [page([1]), json({ detail: '落ちた' }, 500)]
    texts = [saved(1)]
    render(tree())
    fireEvent.click(await screen.findByRole('button', { name: /^文を開く/ }))
    await screen.findByRole('region', { name: 'LLM の文（調査の要約）' })
    const reload = button('一覧を読み直す')
    reload.focus()
    fireEvent.click(reload)
    expect(await screen.findByRole('alert')).toHaveTextContent('に取得したものです')
    expect(screen.getByRole('region', { name: 'LLM の文（調査の要約）' })).toBeInTheDocument()
    expect(reload).toHaveFocus()
  })

  it('外したら、一覧と本文の要求を取り消す', async () => {
    lists = [page([1], 'c1'), deferred().promise]
    texts = [deferred().promise]
    const view = render(tree())
    fireEvent.click(await screen.findByRole('button', { name: /^文を開く/ }))
    fireEvent.click(button('続きを読み込む'))
    view.unmount()
    expect(textCalls()[0].signal.aborted).toBe(true)
    expect(listCalls()[1].signal.aborted).toBe(true)
  })
})
