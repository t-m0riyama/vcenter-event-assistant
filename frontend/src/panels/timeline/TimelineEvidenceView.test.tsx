import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiError, apiGet } from '../../api'
import { TASK_ROW_LIMIT, TimelineEvidenceView } from './TimelineEvidenceView'

vi.mock('../../api', async (importOriginal) => ({ ...(await importOriginal<typeof import('../../api')>()), apiGet: vi.fn() }))

const SNAP = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
const AS_OF = '2026-03-01T00:05:00+00:00'
const view = (extra: Record<string, unknown> = {}) => ({
  snapshot_id: SNAP, capture_status: 'complete', capture_error: null,
  fired_at: '2026-03-01T00:00:00Z', captured_at: '2026-03-01T00:05:00Z',
  timeline_collected: true, narrowed: false, has_result: true, has_material: true,
  lines: ['- 材料の状態: 材料とタイムラインを集めました。', '- 対象の今の状態: `` a`b `` を含む 1 件'],
  running_tasks: {
    status: 'collected', as_of: AS_OF,
    data: { vcenter: {}, items: [{ operation: 'vMotion', state: 'running', entity_name: 'vm-01', entity_moid: 'vm-1', entity_type: 'VirtualMachine', started_at: '2026-03-01T00:01:00Z', progress: 40 }] },
  },
  entity_states: {
    status: 'collected', as_of: AS_OF,
    data: { items: [{ key: 'host.certificate', key_label: '証明書', element: '', value: { not_after: '2026-03-11T00:05:00Z' } }] },
  },
  ...extra,
})

function show(props: Partial<Parameters<typeof TimelineEvidenceView>[0]> = {}) {
  return render(<TimelineEvidenceView snapshotId={SNAP} item={undefined} timeZone="Asia/Tokyo" {...props} />)
}

beforeEach(() => vi.clearAllMocks())
afterEach(() => vi.useRealTimers())

describe('TimelineEvidenceView', () => {
  it('時間帯を付けて読み、報告書と同じ行・発火時の 2 つの表を、報告書と同じ時刻の書き方で出す', async () => {
    vi.mocked(apiGet).mockResolvedValue(view())
    show()
    // 一覧に無く呼び名の無いときは、発火の時刻で持ち主を示す
    const region = await screen.findByRole('region', { name: '発火時の材料（発火 2026/03/01 09:00:00 +09:00）' })
    // 区画は読み込み中から出る（負荷が高いと、出た直後はまだ読み込み中）
    await waitFor(() => expect(region).toHaveAttribute('aria-busy', 'false'))
    expect(vi.mocked(apiGet).mock.calls[0][0]).toBe(`/api/incident-timeline/snapshots/manual/${SNAP}/evidence?time_zone=Asia%2FTokyo`)
    const items = within(region).getAllByRole('listitem')
    expect(items[0]).toHaveTextContent(/^材料の状態: 材料とタイムラインを集めました。$/)
    // コードスパンは <code> にし、区切りの記号と前後の空白は出さない
    expect(items[1].querySelector('code')?.textContent).toBe('a`b')
    expect(items[1]).toHaveTextContent(/^対象の今の状態: a`b を含む 1 件$/)
    const tasks = within(region).getByRole('table', { name: /実行中のタスク/ })
    expect(tasks).toHaveAccessibleName('発火時の実行中のタスク（2026/03/01 09:05:00 +09:00 の値。今の値ではありません）')
    expect(tasks).toHaveTextContent('2026/03/01 09:01:00 +09:00')
    expect(tasks).toHaveTextContent('vMotion')
    expect(tasks).toHaveTextContent('vm-01 (VirtualMachine, vm-1)')
    expect(tasks).toHaveTextContent('40%')
    const states = within(region).getByRole('table', { name: /対象の状態/ })
    expect(states).toHaveAccessibleName('発火時の対象の状態（2026/03/01 09:05:00 +09:00 の値。今の値ではありません）')
    expect(states).toHaveTextContent('期限 2026/03/11 09:05:00 +09:00')
    // 期限までの日数は、今ではなく集めた時点から数える
    expect(states).toHaveTextContent('証明書')
    expect(states).toHaveTextContent('（あと 10 日）')
  })

  it('集めていない節・読めない節は表を出さず、読めない節だけ注記する', async () => {
    vi.mocked(apiGet).mockResolvedValue(view({
      running_tasks: { status: 'not_collected', reason: 'x' },
      entity_states: { status: 'collected', as_of: AS_OF, data: { items: 'broken' } },
    }))
    show()
    const region = await screen.findByRole('region', { name: /発火時の材料/ })
    // 区画は読み込み中から出る（負荷が高いと、出た直後はまだ読み込み中）
    await waitFor(() => expect(region).toHaveAttribute('aria-busy', 'false'))
    expect(within(region).queryByRole('table')).toBeNull()
    expect(region).toHaveTextContent('発火時の対象の状態は、形式が想定と違うため表にできませんでした。')
    expect(region).not.toHaveTextContent('発火時の実行中のタスクは')
  })

  // 集めた時刻の無い行の状態は、見出しで決めつけず、サーバーの行（材料の状態・時刻）に任せる
  it.each([
    ['保持で材料を消した complete', { capture_status: 'complete', has_material: false }],
    ['集めなかった skipped', { capture_status: 'skipped', capture_error: '対象の外です' }],
    ['形式の読めない材料', { capture_status: 'complete', lines: ['- 材料の状態: 形式が想定と違うため読めませんでした。'] }],
    ['材料の無い failed', { capture_status: 'failed', has_material: false }],
  ])('%s でも「まだ集めていません」と書かず、サーバーの行だけを出す', async (_name, extra) => {
    vi.mocked(apiGet).mockResolvedValue(view({
      captured_at: null, running_tasks: null, entity_states: null, lines: ['- 材料の状態: サーバーの文'], ...extra,
    }))
    show()
    const region = await screen.findByRole('region', { name: /発火時の材料/ })
    await within(region).findAllByRole('listitem')
    expect(region).not.toHaveTextContent('まだ集めていません')
    expect(region).not.toHaveTextContent(/集めた時刻 \d/)
  })

  it('持ち越した値の行には、最後に確かめた時刻を報告書の書き方で添える', async () => {
    vi.mocked(apiGet).mockResolvedValue(view({
      entity_states: {
        status: 'collected', as_of: AS_OF,
        data: { items: [
          { key: 'vm.power', key_label: '電源', value: { power_state: 'poweredOn' }, carried_over: true, verified_at: '2026-02-28T23:00:00Z' },
          { key: 'host.maintenance', key_label: 'メンテナンス', value: { in_maintenance: false }, carried_over: false, verified_at: AS_OF },
        ] },
      },
    }))
    show()
    const states = await screen.findByRole('table', { name: /対象の状態/ })
    const rows = within(states).getAllByRole('row')
    expect(rows[0]).toHaveTextContent('前回の値（今回は読めませんでした。最後に確かめた時刻: 2026/03/01 08:00:00 +09:00）')
    expect(rows[1]).not.toHaveTextContent('前回の値')
  })

  it(`実行中のタスクは ${TASK_ROW_LIMIT} 行までにし、残りは押して出す`, async () => {
    const task = { operation: 'op', state: 'queued', queued_at: '2026-03-01T00:01:00Z' }
    vi.mocked(apiGet).mockResolvedValue(view({
      running_tasks: { status: 'collected', as_of: AS_OF, data: { items: Array.from({ length: TASK_ROW_LIMIT + 5 }, () => task) } },
    }))
    show()
    const tasks = await screen.findByRole('table', { name: /実行中のタスク/ })
    expect(within(tasks).getAllByRole('row')).toHaveLength(TASK_ROW_LIMIT + 1)
    const more = screen.getByRole('button', { name: 'ほか 5 件を表示' })
    more.focus()
    fireEvent.click(more)
    expect(within(tasks).getAllByRole('row')).toHaveLength(TASK_ROW_LIMIT + 6)
    expect(screen.queryByRole('button', { name: /ほか/ })).toBeNull()
    // 押したボタンは消えるので、新しく出た最初の行（見出しの行を除いて TASK_ROW_LIMIT + 1 行目）へフォーカスを移す
    await waitFor(() => expect(within(tasks).getAllByRole('row')[TASK_ROW_LIMIT + 1]).toHaveFocus())
  })

  it('「読み直す」は読み込み中も同じボタンを残し（押せないと示す）、押した後もフォーカスを保つ', async () => {
    let finish: (value: unknown) => void = () => {}
    vi.mocked(apiGet).mockResolvedValueOnce(view()).mockImplementationOnce(() => new Promise((resolve) => { finish = resolve }))
    show()
    const region = await screen.findByRole('region', { name: /発火時の材料/ })
    await within(region).findAllByRole('listitem')
    const reload = within(region).getByRole('button', { name: '読み直す' })
    reload.focus()
    fireEvent.click(reload)
    await waitFor(() => expect(region).toHaveTextContent('読み込み中…'))
    expect(region).toHaveAttribute('aria-busy', 'true')
    expect(reload).toBeInTheDocument()
    expect(reload).toHaveAttribute('aria-disabled', 'true')
    expect(reload).toHaveTextContent('読み込み中…')
    expect(reload).toHaveFocus()
    // 読み込み中に押しても、もう 1 回は読まない
    fireEvent.click(reload)
    expect(apiGet).toHaveBeenCalledTimes(2)
    finish(view({ lines: ['- 読み直した'] }))
    await waitFor(() => expect(region).toHaveTextContent('読み直した'))
    expect(region).toHaveAttribute('aria-busy', 'false')
    expect(reload).not.toHaveAttribute('aria-disabled')
    expect(reload).toHaveTextContent('読み直す')
    expect(reload).toHaveFocus()
  })

  it('一覧で材料の行が無いと分かっているスナップショットは読まない', async () => {
    show({ item: { capture_status: null } })
    await Promise.resolve()
    expect(apiGet).not.toHaveBeenCalled()
    expect(screen.queryByRole('region')).toBeNull()
  })

  it('材料の行が無い（404）ときは何も出さない', async () => {
    vi.mocked(apiGet).mockRejectedValue(new ApiError('not found', 404, 'snapshot_evidence_missing'))
    show()
    await waitFor(() => expect(apiGet).toHaveBeenCalledTimes(1))
    // 読むあいだは区画（読み込み中…）を出し、材料の行が無いと分かったら消す
    await waitFor(() => expect(screen.queryByRole('region')).toBeNull())
  })

  it.each([
    ['スナップショットが消えた（コードの無い 404）', new ApiError('not found', 404, null), 'このスナップショットはもうありません（削除されたか、保存の期間を過ぎた可能性があります）。'],
    ['サーバーの失敗（500）', new ApiError('boom', 500, null), '発火時の材料を読み込めませんでした。通信かサーバーの失敗です。「読み直す」で読み直せます。'],
    ['通信の失敗', new TypeError('Failed to fetch'), '発火時の材料を読み込めませんでした。通信かサーバーの失敗です。「読み直す」で読み直せます。'],
  ])('%s は分けて書き、「読み直す」で読み直せる', async (_name, error, text) => {
    vi.mocked(apiGet).mockRejectedValueOnce(error).mockResolvedValueOnce(view())
    show()
    const region = await screen.findByRole('region', { name: /発火時の材料/ })
    await waitFor(() => expect(region).toHaveTextContent(text))
    fireEvent.click(within(region).getByRole('button', { name: '読み直す' }))
    await waitFor(() => expect(region).toHaveTextContent('材料とタイムラインを集めました。'))
    expect(apiGet).toHaveBeenCalledTimes(2)
  })

  it('一覧の収集の状態が進んだら読み直し、読んだ時刻を出す', async () => {
    vi.useFakeTimers({ toFake: ['Date'] })
    vi.setSystemTime(new Date('2026-03-01T01:00:00Z'))
    vi.mocked(apiGet).mockResolvedValueOnce(view({ capture_status: 'partial', lines: ['- 1 段目'] })).mockResolvedValueOnce(view({ lines: ['- 2 段目'] }))
    const { rerender } = show({ item: { capture_status: 'partial', evidence_saved: true } })
    const region = await screen.findByRole('region', { name: /発火時の材料/ })
    await waitFor(() => expect(region).toHaveTextContent('1 段目'))
    expect(region).toHaveTextContent('読んだ時刻 2026/03/01 10:00:00 +09:00')
    vi.setSystemTime(new Date('2026-03-01T01:02:00Z'))
    rerender(<TimelineEvidenceView snapshotId={SNAP} item={{ capture_status: 'complete', evidence_saved: true }} timeZone="Asia/Tokyo" />)
    await waitFor(() => expect(region).toHaveTextContent('2 段目'))
    expect(region).toHaveTextContent('読んだ時刻 2026/03/01 10:02:00 +09:00')
    expect(apiGet).toHaveBeenCalledTimes(2)
  })

  it('一覧から選んだ区画はフォーカスを動かさず、閉じる操作を出す', async () => {
    const scroll = vi.fn()
    Element.prototype.scrollIntoView = scroll
    const close = vi.fn()
    vi.mocked(apiGet).mockResolvedValue(view())
    show({ onClose: { label: '閉じる', run: close } })
    const region = await screen.findByRole('region', { name: /発火時の材料/ })
    await within(region).findAllByRole('listitem')
    expect(scroll).not.toHaveBeenCalled()
    expect(within(region).getByRole('heading')).not.toHaveFocus()
    fireEvent.click(within(region).getByRole('button', { name: '閉じる' }))
    expect(close).toHaveBeenCalledTimes(1)
  })

  it('選び直したら前の応答は出さず、時間帯を変えたら読み直す', async () => {
    let first: (value: unknown) => void = () => {}
    vi.mocked(apiGet).mockImplementationOnce(() => new Promise((resolve) => { first = resolve }))
    vi.mocked(apiGet).mockResolvedValueOnce(view({ lines: ['- 2 件目'] }))
    const { rerender } = show()
    rerender(<TimelineEvidenceView snapshotId="second" item={undefined} timeZone="Asia/Tokyo" />)
    const region = await screen.findByRole('region', { name: /発火時の材料/ })
    first(view({ lines: ['- 1 件目'] }))
    await Promise.resolve()
    expect(region).toHaveTextContent('2 件目')
    expect(region).not.toHaveTextContent('1 件目')
    vi.mocked(apiGet).mockImplementationOnce(() => new Promise(() => {}))
    rerender(<TimelineEvidenceView snapshotId="second" item={undefined} timeZone="UTC" />)
    // 前の時間帯で書いた行は、読み直すあいだ出さない
    expect(screen.getByRole('region', { name: /発火時の材料/ })).toHaveTextContent('読み込み中…')
    await waitFor(() => expect(apiGet).toHaveBeenLastCalledWith('/api/incident-timeline/snapshots/manual/second/evidence?time_zone=UTC', expect.anything()))
  })

  it('通知履歴から開いたら見出しへフォーカスを移し、同じ頼みのあいだは奪い直さない。開き直したらまた移す', async () => {
    vi.mocked(apiGet).mockResolvedValue(view())
    const props = { snapshotId: SNAP, item: undefined, timeZone: 'Asia/Tokyo', fromAlertHistory: true }
    const { rerender } = render(<TimelineEvidenceView {...props} opened={1} />)
    const heading = screen.getByRole('heading', { name: /発火時の材料/ })
    expect(heading).toHaveFocus()
    await screen.findAllByRole('listitem')
    expect(heading).toHaveFocus()
    const reload = screen.getByRole('button', { name: '読み直す' })
    reload.focus()
    fireEvent.click(reload)
    rerender(<TimelineEvidenceView {...props} timeZone="UTC" opened={1} />)
    await screen.findAllByRole('listitem')
    expect(reload).toHaveFocus()
    rerender(<TimelineEvidenceView {...props} opened={2} />)
    expect(heading).toHaveFocus()
  })

  describe('通知履歴から開いた見出しの位置', () => {
    let resized: () => void
    let disconnect: ReturnType<typeof vi.fn>
    beforeEach(() => {
      disconnect = vi.fn()
      vi.stubGlobal('ResizeObserver', class {
        constructor(callback: () => void) { resized = callback }
        observe() {}
        disconnect = disconnect
      })
      vi.mocked(apiGet).mockReturnValue(new Promise(() => {}))
    })
    afterEach(() => {
      vi.unstubAllGlobals()
      vi.restoreAllMocks()
    })

    const open = () => {
      const scroll = vi.fn()
      Element.prototype.scrollIntoView = scroll
      const rect = vi.spyOn(HTMLHeadingElement.prototype, 'getBoundingClientRect')
      const at = (top: number) => rect.mockReturnValue({ top, bottom: top + 20 } as DOMRect)
      at(847)
      const view = show({ fromAlertHistory: true, opened: 1 })
      const heading = screen.getByRole('heading', { name: /発火時の材料/ })
      heading.style.scrollMarginTop = '105px'
      return { ...view, scroll, at, heading }
    }

    it('開いたら、見えていても画面の上へ出し、上の欄の読み込みで動いたら（固定の見出しの裏も）その位置へ戻す', () => {
      const { scroll, at } = open()
      expect(scroll).toHaveBeenCalledExactlyOnceWith({ block: 'start' })
      at(105)
      resized()
      expect(scroll).toHaveBeenCalledTimes(1)
      for (const top of [5000, 600, 60]) {
        scroll.mockClear()
        at(top)
        resized()
        expect(scroll).toHaveBeenCalledExactlyOnceWith({ block: 'start' })
      }
    })

    it.each(['wheel', 'touchmove', 'pointerdown', 'keydown'])('利用者が操作したら（%s）、後は戻さない', (type) => {
      open()
      expect(disconnect).not.toHaveBeenCalled()
      fireEvent(document.body, new Event(type, { bubbles: true }))
      expect(disconnect).toHaveBeenCalled()
    })

    it('フォーカスが見出しから離れていたら、戻さずにやめる', () => {
      const { scroll, at } = open()
      scroll.mockClear()
      act(() => screen.getByRole('button', { name: '読み込み中…' }).focus())
      at(5000)
      resized()
      expect(scroll).not.toHaveBeenCalled()
      expect(disconnect).toHaveBeenCalled()
    })

    it('区画を外したらやめる', () => {
      const { unmount } = open()
      unmount()
      expect(disconnect).toHaveBeenCalled()
    })
  })

  it('通知履歴から開いたときは、材料の行が無い（404・一覧で無いと分かっている）こともそうと書く', async () => {
    vi.mocked(apiGet).mockRejectedValue(new ApiError('not found', 404, 'snapshot_evidence_missing'))
    const back = vi.fn()
    show({ fromAlertHistory: true, opened: 1, item: { capture_status: null }, onClose: { label: '通知履歴に戻る', run: back } })
    expect(await screen.findByText('このスナップショットには、発火時の材料の記録がありません。')).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '通知履歴に戻る' }))
    expect(back).toHaveBeenCalledOnce()
  })
})
