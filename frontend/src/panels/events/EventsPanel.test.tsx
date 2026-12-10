import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { EventsPanel } from './EventsPanel'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import { AT, INCIDENT_ID, INCIDENT_LIST, INCIDENT_TITLE } from '../../test/incidentFixtures'
import { apiGet, apiPatch, apiPost } from '../../api'
import { markExplicitNavigation } from '../../routing/quietHash'
import { ExplainInChatContext } from '../../components/explainInChatContext'
import type { ChatHandoff } from '../../hooks/chatHandoff'

vi.mock('../../api', () => ({ apiGet: vi.fn(), apiPost: vi.fn(), apiPut: vi.fn(), apiPatch: vi.fn(), apiDelete: vi.fn() }))
const autoRefresh = vi.hoisted(() => ({ enabled: false }))
vi.mock('../../preferences/useAutoRefreshPreferences', () => ({
  useAutoRefreshPreferences: () => ({ autoRefreshEnabled: autoRefresh.enabled, autoRefreshIntervalMinutes: 1 }),
}))

const VC = '11111111-1111-4111-8111-111111111111'
const VC2 = '22222222-2222-4222-8222-222222222222'

const base = {
  vcenter_id: VC, severity: 'warning', notable_score: 50, message: 'メッセージ',
  user_comment: null, notable_tags: [], user_name: null, entity_type: null,
}

function panel(onError = vi.fn(), active = true) {
  return (
    <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
      <EventsPanel onError={onError} active={active} />
    </TimeZoneContext.Provider>
  )
}

function show(onError = vi.fn()) {
  return render(panel(onError))
}

function linkParams(link: HTMLElement) {
  return new URLSearchParams(link.getAttribute('href')!.split('?')[1])
}

afterEach(() => {
  window.history.replaceState(null, '', '/')
  autoRefresh.enabled = false
  vi.useRealTimers()
})

beforeEach(() => {
  window.history.replaceState(null, '', '/')
  vi.clearAllMocks()
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    if (path.startsWith('/api/vcenters')) return []
    return {
      total: 2,
      items: [
        { ...base, id: 1, event_type: 'HostConnectionLostEvent', occurred_at: '2026-10-03T01:00:00Z', entity_name: 'esx01', entity_moid: 'host-10', entity_type: 'HostSystem' },
        { ...base, id: 2, vcenter_id: VC2, event_type: 'VmPoweredOffEvent', occurred_at: '2026-10-03T02:00:00Z', entity_name: null, entity_moid: 'vm-20' },
      ],
    }
  })
})

it('最小スコアの初期値は 10 で、一覧は min_score=10 で取得する', async () => {
  show()
  expect(screen.getByRole('spinbutton', { name: '最小スコア' })).toHaveValue(10)
  await screen.findByText('HostConnectionLostEvent')
  const eventPath = vi.mocked(apiGet).mock.calls
    .map(([path]) => path)
    .find((path) => path.startsWith('/api/events'))
  expect(eventPath).toContain('min_score=10')
})

it('重大度はタイムラインと同じ語で表示する（Issue #550）', async () => {
  show()
  const row = (await screen.findByText('HostConnectionLostEvent')).closest('tr')!
  expect(within(row).getByText('警告')).toHaveClass('badge', 'badge--warning')
  expect(within(row).queryByText('warning')).not.toBeInTheDocument()
})

it('重大度の絞り込みは表示の語でも使え、入力の文字はそのまま残す（Issue #550）', async () => {
  show()
  await screen.findByText('HostConnectionLostEvent')
  const input = screen.getByLabelText('重大度（含む）')
  expect(input).toHaveAttribute('placeholder', expect.stringMatching(/warning.*警告|警告.*warning/))
  fireEvent.change(input, { target: { value: '警告' } })
  await waitFor(() => {
    const path = vi.mocked(apiGet).mock.calls.map(([p]) => p).filter((p) => p.startsWith('/api/events')).at(-1)!
    expect(new URLSearchParams(path.split('?')[1]).get('severity_contains')).toBe('warning')
  })
  expect(input).toHaveValue('警告')
})

it('相関リンクで開き直すと最小スコアは 10 に戻る', async () => {
  show()
  const input = screen.getByRole('spinbutton', { name: '最小スコア' })
  fireEvent.change(input, { target: { value: '40' } })
  expect(input).toHaveValue(40)
  act(() => {
    window.history.replaceState(
      null,
      '',
      `/#/events?vcenter_id=${VC}&from=2026-10-03T00:00:00.000Z&to=2026-10-03T03:00:00.000Z`,
    )
    window.dispatchEvent(new HashChangeEvent('hashchange'))
  })
  expect(screen.getByRole('spinbutton', { name: '最小スコア' })).toHaveValue(10)
})

it('同じ条件の相関リンクで開き直しても、一覧を取り直す', async () => {
  // 前のテストが残したハッシュに頼らない
  window.history.replaceState(null, '', '/')
  // リンクを押したときと同じく hash を書き換える（hashchange は 1 回だけ届く。happy-dom は replaceState でも送るので、自分では送らない）
  const open = async () => {
    window.location.hash = '#/'
    await act(async () => {
      window.location.hash = `#/events?vcenter_id=${VC}&from=2026-10-03T00:00:00.000Z&to=2026-10-03T03:00:00.000Z`
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
  }
  const eventCalls = () => vi.mocked(apiGet).mock.calls.filter(([path]) => path.startsWith('/api/events'))
  const { unmount } = show()
  await screen.findByText('HostConnectionLostEvent')
  const initial = eventCalls().length
  await open()
  await waitFor(() => expect(eventCalls().length).toBe(initial + 1))
  await open()
  await waitFor(() => expect(eventCalls().length).toBe(initial + 2))
  expect(eventCalls().at(-1)![0]).toBe(eventCalls().at(-2)![0])
  // 遅れて届く hashchange と応答を、次のテストに持ち越さない
  unmount()
  window.history.replaceState(null, '', '/')
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 20))
  })
})

describe('横断検索のイベント種別のリンク（Issue #552）', () => {
  const lastEventParams = () => {
    const path = vi.mocked(apiGet).mock.calls.map(([p]) => p).filter((p) => p.startsWith('/api/events')).at(-1)!
    return new URLSearchParams(path.split('?')[1])
  }

  it('開いた URL の種別で、すべての vCenter・期間なし・最小スコア 0 で取得する', async () => {
    window.history.replaceState(null, '', '/#/events?event_type=HostConnectionLostEvent&min_score=0')
    show()
    await screen.findByText('HostConnectionLostEvent')
    const p = lastEventParams()
    expect(p.get('event_type_contains')).toBe('HostConnectionLostEvent')
    expect(p.get('min_score')).toBe('0')
    expect(p.has('vcenter_id')).toBe(false)
    expect(p.has('from')).toBe(false)
    expect(p.has('to')).toBe(false)
    expect(screen.getByLabelText('種別（含む）')).toHaveValue('HostConnectionLostEvent')
    expect(screen.getByRole('spinbutton', { name: '最小スコア' })).toHaveValue(0)
  })

  it('表示中に種別のリンクで開き直すと、ほかの絞り込みと vCenter・期間を外して種別だけにする', async () => {
    window.history.replaceState(
      null,
      '',
      `/#/events?vcenter_id=${VC}&from=2026-10-03T00:00:00.000Z&to=2026-10-03T03:00:00.000Z`,
    )
    show()
    await screen.findByText('HostConnectionLostEvent')
    fireEvent.change(screen.getByLabelText('対象（含む）'), { target: { value: 'esx' } })
    await act(async () => {
      window.location.hash = '#/events?event_type=VmPoweredOffEvent&min_score=0'
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    await waitFor(() => expect(lastEventParams().get('event_type_contains')).toBe('VmPoweredOffEvent'))
    const p = lastEventParams()
    expect(p.get('min_score')).toBe('0')
    expect(p.has('vcenter_id')).toBe(false)
    expect(p.has('from')).toBe(false)
    expect(p.has('entity_contains')).toBe(false)
    expect(screen.getByLabelText('対象（含む）')).toHaveValue('')
  })
})

describe('タイムラインで見る', () => {
  it('行の発生時刻・vCenter・対象（entity_name）で開くリンクを置く', async () => {
    show()
    const link = await screen.findByRole('link', { name: /^esx01（.*1:00:00.*）をタイムラインで見る$/ })
    const p = linkParams(link)
    expect(p.get('anchor')).toBe('2026-10-03T01:00:00.000Z')
    expect(p.get('from')).toBe('2026-10-03T00:30:00.000Z')
    expect(p.get('to')).toBe('2026-10-03T01:30:00.000Z')
    expect(p.get('vcenter_id')).toBe(VC)
    expect(p.get('entity')).toBe('esx01')
    expect(p.get('entity_moid')).toBe('host-10')
  })

  it('名前が無い行は moid を渡し、リンクの名前には event_type を使う', async () => {
    show()
    const link = await screen.findByRole('link', { name: /^VmPoweredOffEvent（.*2:00:00.*）をタイムラインで見る$/ })
    const p = linkParams(link)
    expect(p.get('anchor')).toBe('2026-10-03T02:00:00.000Z')
    expect(p.get('from')).toBe('2026-10-03T01:30:00.000Z')
    expect(p.get('vcenter_id')).toBe(VC2)
    expect(p.get('entity_moid')).toBe('vm-20')
    expect(p.has('entity')).toBe(false)
  })

  it('「前後5分のログ」のリンクの隣（同じ操作の場所）に置く', async () => {
    show()
    const row = (await screen.findByText('HostConnectionLostEvent')).closest('tr')!
    expect(within(row).getByRole('link', { name: /をタイムラインで見る$/ })).toBeInTheDocument()
    expect(within(row).getByRole('link', { name: '前後5分のログ' })).toBeInTheDocument()
  })
})

describe('対象の列（Issue #543）', () => {
  function withVcenters(vcenters: { id: string; name: string }[]) {
    const rowsImpl = vi.mocked(apiGet).getMockImplementation()!
    vi.mocked(apiGet).mockImplementation(async (path: string, signal?: AbortSignal) => {
      if (path.startsWith('/api/vcenters')) return vcenters
      return rowsImpl(path, signal)
    })
  }

  it('見出しの「対象」の列に、対象名と「—」を出す', async () => {
    show()
    await screen.findByText('HostConnectionLostEvent')
    const headers = screen.getAllByRole('columnheader').map((h) => h.textContent)
    // ガイドは種別の説明なので、種別の隣のままにする
    expect(headers).toEqual(['時刻', '種別', 'ガイド', '対象', '重大度', 'スコア', 'メッセージ', '運用メモ'])
    const named = screen.getByText('HostConnectionLostEvent').closest('tr')!
    const cellIndex = headers.indexOf('対象')
    expect(within(named).getAllByRole('cell')[cellIndex]).toHaveTextContent(/^esx01$/)
    const unnamed = screen.getByText('VmPoweredOffEvent').closest('tr')!
    expect(within(unnamed).getAllByRole('cell')[cellIndex]).toHaveTextContent(/^—$/)
  })

  it('対象名を押すと、その対象の詳細画面を開く。タイムラインは行の「タイムライン」から開く（Issue #553 の PR H）', async () => {
    show()
    const row = (await screen.findByText('HostConnectionLostEvent')).closest('tr')!
    const entityLink = within(row).getByRole('link', { name: 'esx01 の詳細を開く' })
    expect(entityLink.getAttribute('href')).toBe(`#/entity/${VC}/host-10`)
    // 行の「タイムライン」は時刻を起点にした名前のまま、1 つだけ
    expect(within(row).getAllByRole('link', { name: /をタイムラインで見る$/ })).toHaveLength(1)
  })

  it('vCenter が 1 台のときは vCenter 名を添えない', async () => {
    withVcenters([{ id: VC, name: 'vc-tokyo' }])
    show()
    await screen.findByText('HostConnectionLostEvent')
    // vCenter の一覧が描画に入ったこと（vCenter の選択肢に出る）を確かめてから、名前が無いことを見る
    await screen.findByRole('option', { name: 'vc-tokyo' })
    expect(document.querySelector('.event-entity-cell__vcenter')).toBeNull()
  })

  it('vCenter が 2 台以上のときは、対象の下に vCenter 名を添える（対象の無い行も）', async () => {
    withVcenters([{ id: VC, name: 'vc-tokyo' }, { id: VC2, name: 'vc-osaka' }])
    show()
    const named = (await screen.findByText('HostConnectionLostEvent')).closest('tr')!
    expect(await within(named).findByText('vc-tokyo', { selector: '.event-entity-cell__vcenter' })).toBeInTheDocument()
    expect(within(named).getByRole('link', { name: 'esx01（vCenter「vc-tokyo」）の詳細を開く' })).toBeInTheDocument()
    const unnamed = screen.getByText('VmPoweredOffEvent').closest('tr')!
    expect(within(unnamed).getByText('vc-osaka', { selector: '.event-entity-cell__vcenter' })).toBeInTheDocument()
  })

  it('vCenter が 2 台以上でも、1 台に絞っているときは vCenter 名を添えない', async () => {
    withVcenters([{ id: VC, name: 'vc-tokyo' }, { id: VC2, name: 'vc-osaka' }])
    show()
    await screen.findByText('HostConnectionLostEvent')
    await screen.findByText('vc-tokyo', { selector: '.event-entity-cell__vcenter' })
    fireEvent.change(screen.getByRole('combobox', { name: 'vCenter' }), { target: { value: VC } })
    await waitFor(() => expect(document.querySelector('.event-entity-cell__vcenter')).toBeNull())
    expect(screen.getByRole('link', { name: 'esx01 の詳細を開く' })).toBeInTheDocument()
  })

  it('運用メモを編集している行だけ、運用メモの列を広げるクラスを付ける', async () => {
    show()
    const row = (await screen.findByText('HostConnectionLostEvent')).closest('tr')!
    const cell = row.querySelector('td.event-comment-cell')!
    expect(cell).not.toHaveClass('event-comment-cell--editing')
    fireEvent.click(within(row).getByRole('button', { name: '編集' }))
    expect(row.querySelector('td.event-comment-cell')).toHaveClass('event-comment-cell--editing')
    const other = screen.getByText('VmPoweredOffEvent').closest('tr')!
    expect(other.querySelector('td.event-comment-cell')).not.toHaveClass('event-comment-cell--editing')
  })

  it('対象の欄を入力すると、1 ページ目から取り直す', async () => {
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path.startsWith('/api/vcenters')) return []
      return {
        total: 120,
        items: [{ ...base, id: 1, event_type: 'HostConnectionLostEvent', occurred_at: '2026-10-03T01:00:00Z', entity_name: 'esx01', entity_moid: 'host-10' }],
      }
    })
    const lastEventQuery = () => new URLSearchParams(
      vi.mocked(apiGet).mock.calls.map(([p]) => p).filter((p) => p.startsWith('/api/events')).at(-1)!.split('?')[1],
    )
    show()
    await screen.findByText('HostConnectionLostEvent')
    fireEvent.click(screen.getAllByRole('button', { name: '次へ' })[0])
    await waitFor(() => expect(lastEventQuery().get('offset')).toBe('50'))
    fireEvent.change(screen.getByRole('textbox', { name: '対象（含む）' }), { target: { value: 'esx' } })
    await waitFor(() => expect(lastEventQuery().get('entity_contains')).toBe('esx'))
    expect(lastEventQuery().get('offset')).toBe('0')
  })

  it('絞り込みの「対象（含む）」で entity_contains を送り、要約に出す', async () => {
    show()
    await screen.findByText('HostConnectionLostEvent')
    fireEvent.change(screen.getByRole('textbox', { name: '対象（含む）' }), { target: { value: ' esx0 ' } })
    await waitFor(() => {
      const last = vi.mocked(apiGet).mock.calls.map(([p]) => p).filter((p) => p.startsWith('/api/events')).at(-1)!
      expect(new URLSearchParams(last.split('?')[1]).get('entity_contains')).toBe('esx0')
    })
    expect(document.querySelector('.toolbar__filters-summary__preview')).toHaveTextContent('対象「esx0」')
  })

  it('相関リンクで開き直すと、対象の絞り込みは空に戻る（ほかのテキストの絞り込みと同じ）', async () => {
    show()
    await screen.findByText('HostConnectionLostEvent')
    const input = screen.getByRole('textbox', { name: '対象（含む）' })
    fireEvent.change(input, { target: { value: 'esx01' } })
    expect(input).toHaveValue('esx01')
    act(() => {
      window.history.replaceState(
        null,
        '',
        `/#/events?vcenter_id=${VC}&from=2026-10-03T00:00:00.000Z&to=2026-10-03T03:00:00.000Z`,
      )
      window.dispatchEvent(new HashChangeEvent('hashchange'))
    })
    expect(screen.getByRole('textbox', { name: '対象（含む）' })).toHaveValue('')
  })
})

describe('対象の moid の絞り込み（Issue #553 の対象の詳細画面から）', () => {
  const LINK = `/#/events?vcenter_id=${VC}&from=2026-10-03T00:00:00.000Z&to=2026-10-03T06:00:00.000Z&min_score=1&entity_moid=host-10`
  const lastEventQuery = () => new URLSearchParams(
    vi.mocked(apiGet).mock.calls.map(([p]) => p).filter((p) => p.startsWith('/api/events')).at(-1)!.split('?')[1],
  )
  const vcenters = [{ id: VC, name: 'vc A' }, { id: VC2, name: 'vc B' }]
  beforeEach(() => {
    const fallback = vi.mocked(apiGet).getMockImplementation()!
    vi.mocked(apiGet).mockImplementation(async (path: string) => path.startsWith('/api/vcenters') ? vcenters : fallback(path))
  })

  it('リンクの moid と期間（そのままの時刻）で取得し、絞っていることと外すボタンを出す', async () => {
    window.history.replaceState(null, '', LINK)
    show()
    await screen.findByText('HostConnectionLostEvent')
    const q = lastEventQuery()
    expect(q.get('entity_moid')).toBe('host-10')
    expect(q.get('vcenter_id')).toBe(VC)
    expect(q.get('min_score')).toBe('1')
    expect(q.get('from')).toBe('2026-10-03T00:00:00.000Z')
    expect(q.get('to')).toBe('2026-10-03T06:00:00.000Z')
    expect(screen.getByText(/対象を moid/)).toHaveTextContent('host-10')
    fireEvent.click(screen.getByRole('button', { name: '対象の絞り込みを外す' }))
    await waitFor(() => expect(lastEventQuery().has('entity_moid')).toBe(false))
    expect(screen.queryByRole('button', { name: '対象の絞り込みを外す' })).not.toBeInTheDocument()
  })

  it('moid の無い相関リンクで開き直すと、moid の絞り込みを外す', async () => {
    window.history.replaceState(null, '', LINK)
    show()
    await screen.findByText('HostConnectionLostEvent')
    act(() => {
      window.history.replaceState(null, '', `/#/events?vcenter_id=${VC}&from=2026-10-03T00:00:00.000Z&to=2026-10-03T03:00:00.000Z`)
      window.dispatchEvent(new HashChangeEvent('hashchange'))
    })
    await waitFor(() => expect(lastEventQuery().get('to')).toBe('2026-10-03T03:00:00.000Z'))
    expect(lastEventQuery().has('entity_moid')).toBe(false)
    expect(screen.queryByText(/対象を moid/)).not.toBeInTheDocument()
  })

  describe('対象の詳細画面との往復（PR H のレビュー）', () => {
    const ENTITY = `#/entity/${VC}/host-10`
    // リンクを押したときと同じく hash を書き換え、本物の hashchange（oldURL つき）を待つ
    const go = async (hash: string) => {
      await act(async () => {
        window.location.hash = hash
        await new Promise((resolve) => setTimeout(resolve, 0))
      })
    }
    const setup = async () => {
      window.history.replaceState(null, '', '/#/summary')
      await go(LINK.slice(1))
      show()
      await screen.findByText('HostConnectionLostEvent')
      fireEvent.change(screen.getByRole('textbox', { name: '対象（含む）' }), { target: { value: 'esx0' } })
      await waitFor(() => expect(lastEventQuery().get('entity_contains')).toBe('esx0'))
    }

    it('詳細画面から「戻る」（入る前の URL へ）で戻っても、URL の条件を取り込み直さず、あとから入れた絞り込みを残す', async () => {
      await setup()
      await go(ENTITY)
      // 詳細画面の中で別の対象へ移ってから戻っても同じ
      await go(`#/entity/${VC}/vm-1`)
      const calls = vi.mocked(apiGet).mock.calls.length
      await go(LINK.slice(1))
      expect(screen.getByRole('textbox', { name: '対象（含む）' })).toHaveValue('esx0')
      expect(lastEventQuery().get('entity_contains')).toBe('esx0')
      expect(vi.mocked(apiGet).mock.calls.filter(([p]) => p.startsWith('/api/events')).length)
        .toBe(vi.mocked(apiGet).mock.calls.slice(0, calls).filter(([p]) => p.startsWith('/api/events')).length)
    })

    it('詳細画面から別の条件のリンク（イベント一覧ですべて見る）で来たときは取り込む', async () => {
      await setup()
      await go(ENTITY)
      await go(`#/events?vcenter_id=${VC}&from=2026-10-03T00:00:00.000Z&to=2026-10-03T03:00:00.000Z`)
      expect(screen.getByRole('textbox', { name: '対象（含む）' })).toHaveValue('')
      await waitFor(() => expect(lastEventQuery().get('to')).toBe('2026-10-03T03:00:00.000Z'))
    })

    it('詳細画面からほかのタブを経て、同じ URL のリンクで来たときは取り込む', async () => {
      await setup()
      await go(ENTITY)
      await go('#/timeline')
      await go(LINK.slice(1))
      expect(screen.getByRole('textbox', { name: '対象（含む）' })).toHaveValue('')
    })

    it('詳細画面から横断検索で、入る前と同じ URL を選んだときは取り込む（選び直しは条件を開いたときに戻す）', async () => {
      await setup()
      await go(ENTITY)
      // App の navigateFromSearch と同じく、ハッシュを書き換えてから、明示的に選んだ URL として印を付ける
      await act(async () => {
        window.location.hash = LINK.slice(1)
        markExplicitNavigation(window.location.hash)
        await new Promise((resolve) => setTimeout(resolve, 0))
      })
      expect(screen.getByRole('textbox', { name: '対象（含む）' })).toHaveValue('')
      // 印は 1 回で消える。もう一度詳細画面へ入って戻ったときは、今までどおり戻りとして扱う
      fireEvent.change(screen.getByRole('textbox', { name: '対象（含む）' }), { target: { value: 'esx1' } })
      await go(ENTITY)
      await go(LINK.slice(1))
      expect(screen.getByRole('textbox', { name: '対象（含む）' })).toHaveValue('esx1')
    })
  })

  it('絞っている間の CSV は、同じ moid（と期間・vCenter・スコア）で全件を取る', async () => {
    window.history.replaceState(null, '', LINK)
    const createObjectURL = vi.fn(() => 'blob:x')
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() }))
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined)
    show()
    await screen.findByText('HostConnectionLostEvent')
    const before = vi.mocked(apiGet).mock.calls.length
    fireEvent.click(screen.getByRole('button', { name: 'CSV をダウンロード' }))
    await waitFor(() => expect(createObjectURL).toHaveBeenCalled())
    const exported = vi.mocked(apiGet).mock.calls.slice(before).map(([p]) => p).filter((p) => p.startsWith('/api/events?'))
    expect(exported.length).toBeGreaterThan(0)
    for (const path of exported) {
      const q = new URLSearchParams(path.split('?')[1])
      expect(q.get('entity_moid')).toBe('host-10')
      expect(q.get('vcenter_id')).toBe(VC)
      expect(q.get('min_score')).toBe('1')
      expect([q.get('from'), q.get('to')]).toEqual(['2026-10-03T00:00:00.000Z', '2026-10-03T06:00:00.000Z'])
    }
    click.mockRestore()
    vi.unstubAllGlobals()
  })

  it('対象の絞り込みを外しても URL は書き換えない（再読み込みすると、リンクの moid の絞り込みに戻る）', async () => {
    window.history.replaceState(null, '', LINK)
    show()
    await screen.findByText('HostConnectionLostEvent')
    fireEvent.click(screen.getByRole('button', { name: '対象の絞り込みを外す' }))
    await waitFor(() => expect(lastEventQuery().has('entity_moid')).toBe(false))
    expect(window.location.hash).toContain('entity_moid=host-10')
  })

  it('リンクに対象名（entity）があれば moid と一緒に送り、CSV も同じ条件で取る。vCenter を変えると両方外す', async () => {
    window.history.replaceState(null, '', `${LINK}&entity=esx01`)
    const createObjectURL = vi.fn(() => 'blob:x')
    vi.stubGlobal('URL', Object.assign(URL, { createObjectURL, revokeObjectURL: vi.fn() }))
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => undefined)
    show()
    await screen.findByText('HostConnectionLostEvent')
    expect(lastEventQuery().get('entity_moid')).toBe('host-10')
    expect(lastEventQuery().get('entity')).toBe('esx01')
    expect(lastEventQuery().has('entity_contains')).toBe(false)
    const before = vi.mocked(apiGet).mock.calls.length
    fireEvent.click(screen.getByRole('button', { name: 'CSV をダウンロード' }))
    await waitFor(() => expect(createObjectURL).toHaveBeenCalled())
    const exported = vi.mocked(apiGet).mock.calls.slice(before).map(([p]) => p).filter((p) => p.startsWith('/api/events?'))
    expect(exported.length).toBeGreaterThan(0)
    for (const path of exported) expect(new URLSearchParams(path.split('?')[1]).get('entity')).toBe('esx01')
    click.mockRestore()
    vi.unstubAllGlobals()
    await screen.findByRole('option', { name: 'vc B' })
    fireEvent.change(screen.getByRole('combobox', { name: 'vCenter' }), { target: { value: VC2 } })
    await waitFor(() => expect(lastEventQuery().get('vcenter_id')).toBe(VC2))
    expect(lastEventQuery().has('entity_moid')).toBe(false)
    expect(lastEventQuery().has('entity')).toBe(false)
  })

  it('moid の無いリンクの対象名（entity）は使わない（名前は moid の補いだけ）', async () => {
    window.history.replaceState(null, '', `/#/events?vcenter_id=${VC}&from=2026-10-03T00:00:00.000Z&to=2026-10-03T06:00:00.000Z&entity=esx01`)
    show()
    await screen.findByText('HostConnectionLostEvent')
    expect(lastEventQuery().has('entity')).toBe(false)
    expect(lastEventQuery().has('entity_moid')).toBe(false)
  })

  it('vCenter を変えると、moid の絞り込みを外す（moid は vCenter の中でしか一意でない）', async () => {
    window.history.replaceState(null, '', LINK)
    show()
    await screen.findByText('HostConnectionLostEvent')
    await screen.findByRole('option', { name: 'vc B' })
    fireEvent.change(screen.getByRole('combobox', { name: 'vCenter' }), { target: { value: VC2 } })
    await waitFor(() => expect(lastEventQuery().get('vcenter_id')).toBe(VC2))
    expect(lastEventQuery().has('entity_moid')).toBe(false)
    expect(screen.queryByText(/対象を moid/)).not.toBeInTheDocument()
  })
})

describe('行を低くする（Issue #508）', () => {
  function withRows(items: Record<string, unknown>[]) {
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path.startsWith('/api/vcenters')) return []
      return { total: items.length, items }
    })
  }

  it('種別は点の後で折り返せるようにし、文字そのものは変えない', async () => {
    withRows([{ ...base, id: 1, event_type: 'vim.event.HostConnectionLostEvent', occurred_at: '2026-10-03T01:00:00Z', entity_name: 'esx01', entity_moid: 'host-10' }])
    show()
    const cell = await waitFor(() => {
      const found = document.querySelector('td.event-type-cell')
      if (!found) throw new Error('not yet')
      return found
    })
    expect(cell.textContent).toBe('vim.event.HostConnectionLostEvent')
    expect(cell.querySelectorAll('wbr')).toHaveLength(2)
    expect(screen.getByText('vim.event.HostConnectionLostEvent')).toBe(cell)
  })

  it('メモが空の行だけ「編集」を文字の横に置き、メモがある行は下に積む。操作のリンクは「編集」より先にたどる', async () => {
    withRows([
      { ...base, id: 1, event_type: 'HostConnectionLostEvent', occurred_at: '2026-10-03T01:00:00Z', entity_name: 'esx01', entity_moid: 'host-10' },
      { ...base, id: 2, event_type: 'VmPoweredOffEvent', occurred_at: '2026-10-03T02:00:00Z', entity_name: 'vm01', entity_moid: 'vm-20', user_comment: '再起動で復旧' },
      { ...base, id: 3, event_type: 'VmMigratedEvent', occurred_at: '2026-10-03T03:00:00Z', entity_name: 'vm02', entity_moid: 'vm-30', user_comment: '   ' },
    ])
    show()
    const empty = (await screen.findByText('HostConnectionLostEvent')).closest('tr')!
    const filled = screen.getByText('VmPoweredOffEvent').closest('tr')!
    expect(empty.querySelector('.event-comment-view')).not.toHaveClass('event-comment-view--filled')
    expect(filled.querySelector('.event-comment-view')).toHaveClass('event-comment-view--filled')
    const blank = screen.getByText('VmMigratedEvent').closest('tr')!
    expect(blank.querySelector('.event-comment-view')).not.toHaveClass('event-comment-view--filled')
    expect(within(blank).getByText('—', { selector: '.event-comment-preview' })).toBeInTheDocument()

    const links = within(empty).getAllByRole('link')
    const edit = within(empty).getByRole('button', { name: '編集' })
    for (const link of links) {
      expect(link.compareDocumentPosition(edit) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    }
  })
})

it('イベントの追加に元の発生時刻を使う', async () => {
  vi.mocked(apiGet).mockImplementation(async (path: string) => {
    if (path.startsWith('/api/vcenters')) return []
    if (path.startsWith('/api/incidents')) return INCIDENT_LIST
    return { total: 1, items: [{ ...base, id: 42, event_type: 'HostConnectionLostEvent', occurred_at: AT }] }
  })
  vi.mocked(apiPost).mockResolvedValue({ results: [{ id: 42, result: 'added', link_id: 1 }], added: 1 })
  show()
  fireEvent.click(await screen.findByRole('button', { name: 'インシデントに追加' }))
  const dialog = within(screen.getByRole('dialog', { name: 'インシデントに追加' }))
  await dialog.findByRole('option', { name: INCIDENT_TITLE })
  fireEvent.change(dialog.getByRole('combobox', { name: '未解決のインシデント' }), { target: { value: INCIDENT_ID } })
  fireEvent.click(dialog.getByRole('button', { name: '追加' }))
  expect(await dialog.findByText('1 件を追加しました')).toBeVisible()
  expect(apiPost).toHaveBeenCalledWith(`/api/incidents/${INCIDENT_ID}/events`, { items: [{ id: 42, occurred_at: AT }] })
})

describe('一覧の読み込み中と取得の失敗（Issue #500・#501）', () => {
  const page = (id: number, eventType: string) => ({
    total: 1,
    items: [{ ...base, id, event_type: eventType, occurred_at: '2026-10-03T01:00:00Z', entity_name: null, entity_moid: null }],
  })
  const eventCalls = () => vi.mocked(apiGet).mock.calls.filter(([path]) => path.startsWith('/api/events'))
  /** 呼ばれるたびに次の応答を返す。関数なら呼んだ結果（Promise）を返す。 */
  const respondEvents = (...responses: Array<() => Promise<unknown>>) => {
    let i = 0
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path.startsWith('/api/vcenters')) return []
      const next = responses[Math.min(i, responses.length - 1)]
      i += 1
      return next()
    })
  }
  const deferred = () => {
    let resolve!: (value: unknown) => void
    let reject!: (reason: unknown) => void
    const promise = new Promise<unknown>((res, rej) => { resolve = res; reject = rej })
    return { promise, resolve, reject }
  }
  const list = (container: HTMLElement) => container.querySelector('.events-list')!

  it('取得中は「読み込み中…」と aria-busy を出し、「全 0 件」と空の文言を出さない。完了で aria-busy を外す', async () => {
    const pending = deferred()
    respondEvents(() => pending.promise)
    const { container } = show()

    expect(await screen.findByRole('status')).toHaveTextContent('読み込み中…')
    expect(list(container)).toHaveAttribute('aria-busy', 'true')
    expect(screen.queryByText('全 0 件')).not.toBeInTheDocument()
    expect(screen.queryByText('条件に一致するイベントはありません')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'CSV をダウンロード' })).toBeDisabled()

    await act(async () => { pending.resolve(page(1, 'HostConnectionLostEvent')) })
    expect(await screen.findByText('HostConnectionLostEvent')).toBeInTheDocument()
    expect(list(container)).not.toHaveAttribute('aria-busy')
    expect(screen.getAllByRole('status')[0]).toHaveTextContent('全 1 件中 1–1 件を表示')
  })

  it('失敗すると一覧の位置に理由と「再試行」を出し、件数は「—」。再試行で回復する（上の帯には重ねない）', async () => {
    const onError = vi.fn()
    respondEvents(
      () => Promise.reject(new Error('リクエストに失敗しました。時間をおいて再度お試しください。')),
      async () => page(1, 'HostConnectionLostEvent'),
    )
    show(onError)

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('イベントを取得できませんでした。リクエストに失敗しました。時間をおいて再度お試しください。')
    expect(screen.getAllByRole('status')[0]).toHaveTextContent('全 — 件')
    expect(screen.queryByText('全 0 件')).not.toBeInTheDocument()
    expect(screen.queryByText('条件に一致するイベントはありません')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'CSV をダウンロード' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '次へ' })).toBeDisabled()
    expect(onError.mock.calls.filter(([message]) => message !== null)).toHaveLength(0)

    const retryButton = within(alert).getByRole('button', { name: '再試行' })
    retryButton.focus()
    fireEvent.click(retryButton)
    expect(await screen.findByText('HostConnectionLostEvent')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(eventCalls()).toHaveLength(2)
    // 消えたボタンの代わりに一覧へフォーカスを移す。「再試行中」は一覧を出した描画の後に解けるので、移るのを待つ
    await waitFor(() => expect(document.activeElement).toHaveClass('events-list'))
  })

  it('再試行の間も失敗の欄とボタンを残し（「再試行中…」）、また失敗してもボタンにフォーカスが残る', async () => {
    const retried = deferred()
    respondEvents(() => Promise.reject(new Error('失敗')), () => retried.promise)
    show()
    const alert = await screen.findByRole('alert')
    const retryButton = within(alert).getByRole('button', { name: '再試行' })
    retryButton.focus()
    fireEvent.click(retryButton)

    expect(retryButton).toHaveTextContent('再試行中…')
    expect(retryButton).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByRole('alert')).toBe(alert)
    expect(screen.queryByText('読み込み中…')).not.toBeInTheDocument()
    fireEvent.click(retryButton)
    expect(eventCalls()).toHaveLength(2)

    await act(async () => { retried.reject(new Error('また失敗')) })
    expect(await screen.findByRole('alert')).toHaveTextContent('イベントを取得できませんでした。また失敗')
    expect(retryButton).toHaveTextContent(/^再試行$/)
    expect(retryButton).not.toHaveAttribute('aria-disabled')
    expect(retryButton).toHaveFocus()
  })

  it('再試行の応答を待つ間に条件を変えたら「再試行中…」を解き、新しい条件の失敗で再試行できる', async () => {
    const retried = deferred()
    respondEvents(
      () => Promise.reject(new Error('失敗')),
      () => retried.promise,
      () => Promise.reject(new Error('新しい条件でも失敗')),
    )
    show()
    fireEvent.click(within(await screen.findByRole('alert')).getByRole('button', { name: '再試行' }))
    expect(screen.getByRole('button', { name: '再試行中…' })).toBeInTheDocument()

    fireEvent.change(screen.getByLabelText('表示件数'), { target: { value: '100' } })
    const alert = await screen.findByText(/新しい条件でも失敗/)
    const button = within(alert.closest('[role="alert"]') as HTMLElement).getByRole('button')
    expect(button).toHaveTextContent(/^再試行$/)
    expect(button).not.toHaveAttribute('aria-disabled')
    expect(eventCalls()).toHaveLength(3)

    // 古い再試行の応答が後から届いても、新しい条件の表示は変わらない
    await act(async () => { retried.resolve(page(1, 'OlderEvent')) })
    expect(screen.queryByText('OlderEvent')).not.toBeInTheDocument()
    expect(button).toHaveTextContent(/^再試行$/)
  })

  it('再試行の応答で件数が減ってページを補正したときも、補正後の取得が終わるまで再試行を続け、回復したら一覧へフォーカスを移す', async () => {
    const corrected = deferred()
    respondEvents(
      () => Promise.resolve({ ...page(1, 'FirstPageEvent'), total: 120 }),
      () => Promise.reject(new Error('失敗')),
      () => Promise.resolve({ ...page(9, 'StaleEvent'), total: 10 }),
      () => corrected.promise,
    )
    show()
    await screen.findByText('FirstPageEvent')
    fireEvent.click(screen.getAllByRole('button', { name: '次へ' })[0])
    const retryButton = within(await screen.findByRole('alert')).getByRole('button', { name: '再試行' })
    retryButton.focus()
    fireEvent.click(retryButton)

    await waitFor(() => expect(eventCalls()).toHaveLength(4))
    expect(eventCalls()[3][0]).toContain('offset=0')
    expect(screen.queryByText('StaleEvent')).not.toBeInTheDocument()

    await act(async () => { corrected.resolve({ ...page(1, 'CorrectedEvent'), total: 10 }) })
    expect(await screen.findByText('CorrectedEvent')).toBeInTheDocument()
    await waitFor(() => expect(document.activeElement).toHaveClass('events-list'))
  })

  it('最初から失敗しているとき、自動更新は失敗の欄を消さず、上の帯の知らせも消さない', async () => {
    autoRefresh.enabled = true
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const onError = vi.fn()
    const refresh = deferred()
    respondEvents(() => Promise.reject(new Error('失敗')), () => refresh.promise)
    show(onError)
    const alert = await screen.findByRole('alert')
    const before = onError.mock.calls.length

    await act(async () => { vi.advanceTimersByTime(60_000) })
    expect(eventCalls()).toHaveLength(2)
    expect(screen.getByRole('alert')).toBe(alert)
    expect(screen.queryByText('読み込み中…')).not.toBeInTheDocument()
    expect(onError.mock.calls.length).toBe(before)

    await act(async () => { refresh.reject(new Error('失敗')) })
    expect(screen.getByRole('alert')).toBe(alert)
  })

  it('応答が自動更新の間隔より遅くても、同じ条件の要求を重ねず、届いた応答を表示する', async () => {
    autoRefresh.enabled = true
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const first = deferred()
    respondEvents(() => first.promise)
    show()
    expect(eventCalls()).toHaveLength(1)

    await act(async () => { vi.advanceTimersByTime(60_000) })
    await act(async () => { vi.advanceTimersByTime(60_000) })
    expect(eventCalls()).toHaveLength(1)
    expect(screen.getAllByRole('status')[0]).toHaveTextContent('読み込み中…')

    await act(async () => { first.resolve(page(1, 'HostConnectionLostEvent')) })
    expect(await screen.findByText('HostConnectionLostEvent')).toBeInTheDocument()
    expect(screen.queryByText('読み込み中…')).not.toBeInTheDocument()
  })

  it('運用メモを保存した後に、保存より前に始まった自動更新の応答が届いても、保存したメモを古い値で上書きしない', async () => {
    autoRefresh.enabled = true
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const refresh = deferred()
    const later = deferred()
    respondEvents(() => Promise.resolve(page(7, 'HostConnectionLostEvent')), () => refresh.promise, () => later.promise)
    vi.mocked(apiPatch).mockImplementation(async (_path, body) => ({
      ...page(7, 'HostConnectionLostEvent').items[0],
      user_comment: (body as { user_comment: string }).user_comment,
    }))
    show()
    await screen.findByText('HostConnectionLostEvent')

    // 自動更新の取得が始まる（応答は保存の前の値）
    await act(async () => { vi.advanceTimersByTime(60_000) })
    expect(eventCalls()).toHaveLength(2)

    fireEvent.click(screen.getByRole('button', { name: '編集' }))
    fireEvent.change(screen.getByLabelText('運用メモ'), { target: { value: '再起動で復旧' } })
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    expect(await screen.findByText('再起動で復旧')).toBeInTheDocument()

    await act(async () => { refresh.resolve(page(7, 'HostConnectionLostEvent')) })
    expect(screen.getByText('再起動で復旧')).toBeInTheDocument()

    // 保存の後に始まった取得の応答は、サーバの値をそのまま使う（ほかの人が書き換えた値も反映する）
    await act(async () => { vi.advanceTimersByTime(60_000) })
    expect(eventCalls()).toHaveLength(3)
    await act(async () => {
      later.resolve({ ...page(7, 'HostConnectionLostEvent'), items: [{ ...page(7, 'HostConnectionLostEvent').items[0], user_comment: '別の人のメモ' }] })
    })
    expect(await screen.findByText('別の人のメモ')).toBeInTheDocument()
    expect(screen.queryByText('再起動で復旧')).not.toBeInTheDocument()
  })

  it('保存の後に自動更新が進行中の取得に合流しても、要求を増やさず、保存したメモを保つ', async () => {
    autoRefresh.enabled = true
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const refresh = deferred()
    respondEvents(() => Promise.resolve(page(7, 'HostConnectionLostEvent')), () => refresh.promise)
    vi.mocked(apiPatch).mockResolvedValue({ ...page(7, 'HostConnectionLostEvent').items[0], user_comment: '再起動で復旧' })
    show()
    await screen.findByText('HostConnectionLostEvent')
    await act(async () => { vi.advanceTimersByTime(60_000) })

    fireEvent.click(screen.getByRole('button', { name: '編集' }))
    fireEvent.change(screen.getByLabelText('運用メモ'), { target: { value: '再起動で復旧' } })
    fireEvent.click(screen.getByRole('button', { name: '保存' }))
    expect(await screen.findByText('再起動で復旧')).toBeInTheDocument()

    // 次の自動更新は、保存より前に始まった進行中の取得に合流する
    await act(async () => { vi.advanceTimersByTime(60_000) })
    expect(eventCalls()).toHaveLength(2)
    await act(async () => { refresh.resolve(page(7, 'HostConnectionLostEvent')) })
    expect(screen.getByText('再起動で復旧')).toBeInTheDocument()
  })

  it('運用メモの保存中は「保存中…」にして、もう一度押しても保存を重ねない', async () => {
    const saving = deferred()
    respondEvents(() => Promise.resolve(page(7, 'HostConnectionLostEvent')))
    vi.mocked(apiPatch).mockImplementation(() => saving.promise as Promise<never>)
    show()
    await screen.findByText('HostConnectionLostEvent')
    fireEvent.click(screen.getByRole('button', { name: '編集' }))
    fireEvent.change(screen.getByLabelText('運用メモ'), { target: { value: 'A' } })
    fireEvent.click(screen.getByRole('button', { name: '保存' }))

    const button = screen.getByRole('button', { name: '保存中…' })
    expect(button).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(button)
    expect(apiPatch).toHaveBeenCalledTimes(1)

    await act(async () => { saving.reject(new Error('保存に失敗')) })
    expect(screen.getByRole('button', { name: '保存' })).not.toHaveAttribute('aria-disabled')
  })

  it('期間の入力が誤っているときは、取得せずに「期間を直すと一覧を表示します。」を出し、0 件とも失敗とも出さない', async () => {
    const onError = vi.fn()
    respondEvents(() => Promise.reject(new Error('失敗')))
    show(onError)
    await screen.findByRole('alert')

    fireEvent.click(screen.getByText('絞り込み条件'))
    fireEvent.change(screen.getByLabelText('開始日'), { target: { value: '2025-01-10' } })
    fireEvent.change(screen.getByLabelText('終了日'), { target: { value: '2025-01-05' } })

    expect(await screen.findByText('期間を直すと一覧を表示します。')).toBeInTheDocument()
    const calls = eventCalls().length
    expect(onError).toHaveBeenLastCalledWith('開始は終了より前の時刻にしてください。')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
    expect(screen.queryByText('全 0 件')).not.toBeInTheDocument()
    expect(screen.queryByText('条件に一致するイベントはありません')).not.toBeInTheDocument()
    expect(screen.getAllByRole('status')[0]).toHaveTextContent('全 — 件')
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 50)) })
    expect(eventCalls()).toHaveLength(calls)
  })

  it('遅れて届いた古い応答で、新しい条件の一覧を上書きしない', async () => {
    const first = deferred()
    const second = deferred()
    respondEvents(() => first.promise, () => second.promise)
    show()
    await waitFor(() => expect(eventCalls()).toHaveLength(1))
    fireEvent.change(screen.getByRole('combobox', { name: '表示件数' }), { target: { value: '100' } })
    await waitFor(() => expect(eventCalls()).toHaveLength(2))

    await act(async () => { second.resolve(page(2, 'NewerEvent')) })
    await act(async () => { first.resolve(page(1, 'OlderEvent')) })
    expect(screen.getByText('NewerEvent')).toBeInTheDocument()
    expect(screen.queryByText('OlderEvent')).not.toBeInTheDocument()
  })

  it('自動更新は一覧を残したまま取り直し、読み込み中を出さない。失敗したら同じ条件の一覧を残して取得時刻を示す', async () => {
    autoRefresh.enabled = true
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const refresh = deferred()
    respondEvents(async () => page(1, 'HostConnectionLostEvent'), () => refresh.promise)
    const { container } = show()
    expect(await screen.findByText('HostConnectionLostEvent')).toBeInTheDocument()

    await act(async () => { vi.advanceTimersByTime(60_000) })
    expect(eventCalls()).toHaveLength(2)
    expect(screen.queryByText('読み込み中…')).not.toBeInTheDocument()
    expect(list(container)).not.toHaveAttribute('aria-busy')
    expect(screen.getByText('HostConnectionLostEvent')).toBeInTheDocument()

    await act(async () => { refresh.reject(new Error('サーバーと通信できませんでした。')) })
    expect(await screen.findByRole('alert')).toHaveTextContent(/表示中の一覧は .+ に取得したものです。/)
    expect(screen.getByText('HostConnectionLostEvent')).toBeInTheDocument()
  })

  it('別の条件の取得に失敗したら、前の条件の一覧は残さない', async () => {
    respondEvents(async () => page(1, 'HostConnectionLostEvent'), () => Promise.reject(new Error('失敗')))
    show()
    expect(await screen.findByText('HostConnectionLostEvent')).toBeInTheDocument()
    fireEvent.change(screen.getByRole('combobox', { name: '表示件数' }), { target: { value: '100' } })
    expect(await screen.findByRole('alert')).toHaveTextContent('イベントを取得できませんでした。失敗')
    expect(screen.queryByText('HostConnectionLostEvent')).not.toBeInTheDocument()
    expect(screen.getByRole('alert')).not.toHaveTextContent('取得したものです')
  })

  it('失敗したままタブを開き直すと 1 回だけ取り直す。失敗していなければ取り直さない', async () => {
    respondEvents(() => Promise.reject(new Error('失敗')), async () => page(1, 'HostConnectionLostEvent'))
    // アプリは PanelShell の setState（同一の関数）を渡すので、テストでも同じ onError を使い続ける
    const onError = vi.fn()
    const { rerender } = render(panel(onError))
    await screen.findByRole('alert')
    expect(eventCalls()).toHaveLength(1)

    rerender(panel(onError, false))
    expect(eventCalls()).toHaveLength(1)
    rerender(panel(onError, true))
    expect(await screen.findByText('HostConnectionLostEvent')).toBeInTheDocument()
    expect(eventCalls()).toHaveLength(2)

    rerender(panel(onError, false))
    rerender(panel(onError, true))
    expect(eventCalls()).toHaveLength(2)
  })
})

describe('この出来事を説明させる（Issue #557）', () => {
  function showWithChat(open: ((h: ChatHandoff) => void) | null) {
    return render(
      <ExplainInChatContext.Provider value={open}>{panel()}</ExplainInChatContext.Provider>,
    )
  }

  it('行の操作の並びにあり、1 回押すと種別・対象・前後 30 分の期間・vCenter が入った下書きでチャットを開く', async () => {
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path.startsWith('/api/vcenters')) return []
      return {
        total: 1,
        items: [{
          ...base, id: 1, event_type: 'HostConnectionLostEvent', occurred_at: '2026-10-03T01:00:00Z',
          entity_name: 'esx01', entity_moid: 'host-10', entity_type: 'HostSystem',
          message: '本文のメッセージ', user_comment: '運用メモの本文', user_name: 'admin@vsphere.local',
        }],
      }
    })
    const open = vi.fn()
    showWithChat(open)
    const row = (await screen.findByText('HostConnectionLostEvent')).closest('tr')!
    const links = row.querySelector('.event-correlation-links') as HTMLElement
    const button = within(links).getByRole('button', { name: /HostConnectionLostEvent・esx01（.+）をチャットで説明させる/ })
    // 行の高さを変えないよう、見える文は短い。障害パターンのカードの「説明」（説明文を開く）と別の語にする
    expect(button).toHaveTextContent(/^解説$/)
    // ボタンが出るときだけ、メッセージの列にボタンの分の幅を確保する
    expect(row.closest('table')).toHaveClass('event-table--explain')
    fireEvent.click(button)
    expect(open).toHaveBeenCalledTimes(1)
    const handoff = open.mock.calls[0][0] as ChatHandoff
    expect(handoff).toMatchObject({
      from: '2026-10-03T00:30:00.000Z', to: '2026-10-03T01:30:00.000Z', vcenterId: VC, origin: 'explain',
    })
    expect(handoff.draft).toContain('- 種別: HostConnectionLostEvent')
    expect(handoff.draft).toContain('- 対象: esx01')
    expect(handoff.draft).toContain('（UTC）')
    // 画面に出ている種別・対象・時刻だけを入れ、メッセージ・運用メモ・ユーザー名は入れない
    expect(handoff.draft).not.toContain('本文のメッセージ')
    expect(handoff.draft).not.toContain('運用メモの本文')
    expect(handoff.draft).not.toContain('admin@vsphere.local')
  })

  it.each([
    ['登録の上限のときの下書き', 'MARK-e1.example.local', 'draftWithoutEntity'],
    ['サーバーが断る名前のときの下書き', 'MARK-e1__LM_ENTITY_001__', 'draft'],
  ] as const)('対象の名前を入れられないとき、%sのどの欄にも名前が残らない', async (_label, name, key) => {
    vi.mocked(apiGet).mockImplementation(async (path: string) => {
      if (path.startsWith('/api/vcenters')) return []
      return {
        total: 1,
        items: [{
          ...base, id: 1, event_type: 'HostConnectionLostEvent', occurred_at: '2026-10-03T01:00:00Z',
          entity_name: name, entity_moid: 'host-10', entity_type: 'HostSystem', message: `${name} is not responding`,
        }],
      }
    })
    const open = vi.fn()
    showWithChat(open)
    const row = (await screen.findByText('HostConnectionLostEvent')).closest('tr')!
    fireEvent.click(within(row).getByRole('button', { name: /をチャットで説明させる$/ }))
    const handoff = open.mock.calls[0][0] as ChatHandoff
    expect(handoff[key]).toBeDefined()
    expect(handoff[key]).not.toContain('MARK-e1')
  })

  it('チャットを使えない利用者（チャットの条件が無い）には出さない', async () => {
    showWithChat(null)
    const row = (await screen.findByText('HostConnectionLostEvent')).closest('tr')!
    expect(within(row).getByRole('link', { name: /タイムラインで見る/ })).toBeInTheDocument()
    expect(within(row).queryByRole('button', { name: /説明させる/ })).not.toBeInTheDocument()
    expect(row.closest('table')).not.toHaveClass('event-table--explain')
  })
})
