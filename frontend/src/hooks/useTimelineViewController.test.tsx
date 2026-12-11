import { act, renderHook, waitFor } from '@testing-library/react'
import { StrictMode, type ReactNode } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { TimeZoneProvider } from '../datetime/TimeZoneProvider'
import { buildTimelineHash } from '../routing/timelineHash'
import {
  emptyViewResponse,
  installTimelineFetchMock,
  jsonResponse,
  VIEW_RESPONSE_EXAMPLE,
} from '../test/timelineViewFixtures'
import {
  TIMELINE_ENTITY_DEBOUNCE_MS,
  TIMELINE_SORT_ORDER_STORAGE_KEY,
  useTimelineViewController,
} from './useTimelineViewController'

type Ctl = ReturnType<typeof useTimelineViewController>

function wrapper({ children }: { children: ReactNode }) {
  return <TimeZoneProvider>{children}</TimeZoneProvider>
}

function strictWrapper({ children }: { children: ReactNode }) {
  return (
    <StrictMode>
      <TimeZoneProvider>{children}</TimeZoneProvider>
    </StrictMode>
  )
}

/** 呼び出しごとに作り直すと vCenter 一覧の effect が再実行され続けるので、安定した関数を渡す。 */
const onError = vi.fn()
const VC_A = '11111111-1111-4111-8111-11111111111a'
const VC_B = '11111111-1111-4111-8111-11111111111b'
const VC_C = '11111111-1111-4111-8111-11111111111c'
const T0 = Date.parse('2026-03-22T01:00:00Z')

describe('useTimelineViewController', () => {
  let harness: ReturnType<typeof installTimelineFetchMock>

  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true, now: T0 })
    localStorage.clear()
    window.history.replaceState(null, '', '/#/timeline')
    harness = installTimelineFetchMock()
    vi.stubGlobal('fetch', vi.fn(harness.fetchMock))
  })
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  const answer = async (index: number, data: unknown = emptyViewResponse()) => {
    await waitFor(() => expect(harness.calls.length).toBeGreaterThan(index))
    await act(async () => {
      harness.calls[index].resolve(jsonResponse(data))
    })
  }

  it('開いたときに直近 1 時間を自動で読み込み、URL を range=1h にする', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    expect(harness.calls[0].body).toMatchObject({
      from: '2026-03-22T00:00:00.000Z',
      to: '2026-03-22T01:00:00.000Z',
      sources: ['event', 'alert', 'metric', 'log'],
      metric_threshold_cpu_pct: 80,
      metric_threshold_memory_pct: 85,
    })
    expect(result.current.loading).toBe(true)
    await answer(0, VIEW_RESPONSE_EXAMPLE)
    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(result.current.data?.items).toHaveLength(2)
    expect(window.location.hash).toBe('#/timeline?range=1h')
  })

  it('URL の固定の期間・起点・対象を復元して、その条件で読み込む', async () => {
    window.history.replaceState(
      null,
      '',
      `/#/timeline?from=2026-03-20T00:00:00.000Z&to=2026-03-20T06:00:00.000Z&anchor=2026-03-20T03:00:00.000Z&vcenter_id=${VC_A}&entity=esx01`,
    )
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    expect(harness.calls[0].body).toMatchObject({
      from: '2026-03-20T00:00:00.000Z',
      to: '2026-03-20T06:00:00.000Z',
      anchor: '2026-03-20T03:00:00.000Z',
      vcenter_id: VC_A,
      entity: 'esx01',
    })
    expect(result.current.conditions.range.mode).toBe('fixed')
  })

  it('条件を変えると読み直し、URL が追従する（プリセットは range、固定は from/to、履歴は増えない）', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    const historyLength = window.history.length
    act(() => { result.current.selectRollingPreset(6 * 3_600_000); result.current.commitDraft() })
    await waitFor(() => expect(window.location.hash).toBe('#/timeline?range=6h'))
    await answer(1)
    // 時計は shouldAdvanceTime で少し進むので、6 時間前の近くであることを確かめる
    expect(Math.abs(Date.parse(String(harness.calls[1].body.from)) - (T0 - 6 * 3_600_000))).toBeLessThan(2000)
    act(() => { result.current.setFixedRange({ from: '2026-03-21T10:00:00.000Z', to: '2026-03-21T11:00:00.000Z' }); result.current.commitDraft() })
    await waitFor(() => expect(window.location.hash).toContain('from=2026-03-21T10%3A00%3A00.000Z'))
    expect(window.location.hash).not.toContain('range=')
    await answer(2)
    expect(window.history.length).toBe(historyLength)
  })

  it('読み込み中に条件が変わったら、古い応答では表示を上書きしない（1 本ずつ送る）', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    act(() => { result.current.setVcenterId(VC_B); result.current.commitDraft() })
    act(() => { result.current.setVcenterId(VC_C); result.current.commitDraft() })
    // 古い要求が終わるまで、次は送らない（サーバの同時実行数は 1）
    expect(harness.calls).toHaveLength(1)
    await answer(0, emptyViewResponse({ total_items: 111 }))
    expect(result.current.data).toBeNull()
    // 途中の vc-b は飛ばして、最新の条件だけを送る
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    expect(harness.calls[1].body.vcenter_id).toBe(VC_C)
    await answer(1, emptyViewResponse({ total_items: 222 }))
    await waitFor(() => expect(result.current.data?.total_items).toBe(222))
    expect(result.current.loading).toBe(false)
  })

  it('対象の検索欄は入力が止まってから下書きに書き、確定で 1 回だけ読み込む', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    act(() => result.current.setEntityInput('e'))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200)
    })
    act(() => result.current.setEntityInput('esx'))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(TIMELINE_ENTITY_DEBOUNCE_MS - 100)
    })
    expect(harness.calls).toHaveLength(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200)
    })
    // 待ち時間のあとは下書きに入るだけで、読み込みは「この条件で読み込む」まで待つ。
    expect(result.current.draft.target).toEqual({ entity: 'esx', entityMoid: null })
    expect(harness.calls).toHaveLength(1)
    act(() => { result.current.commitDraft() })
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    expect(harness.calls[1].body.entity).toBe('esx')
    expect(window.location.hash).toContain('entity=esx')
  })

  it('対象で絞る操作は待たずに反映し、vCenter も絞る', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    act(() => result.current.filterByEntity('vm-a', VC_A))
    await answer(1)
    expect(harness.calls[1].body).toMatchObject({ entity: 'vm-a', vcenter_id: VC_A })
    expect(result.current.entityInput).toBe('vm-a')
  })

  it.each(['vm-b', 'vm-a'])('対象欄を編集して %s にすると、待ち時間のあとに名前だけの下書きになり、確定で読み込む', async (name) => {
    window.history.replaceState(null, '', `/#/timeline?range=1h&vcenter_id=${VC_A}&entity=vm-a&entity_moid=vm-10`)
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    expect(harness.calls[0].body.entity_moid).toBe('vm-10')
    act(() => result.current.setEntityInput('vm-'))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200)
    })
    act(() => result.current.setEntityInput(name))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(TIMELINE_ENTITY_DEBOUNCE_MS - 100)
    })
    expect(harness.calls).toHaveLength(1)
    expect(window.location.hash).toContain('entity_moid=vm-10')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200)
    })
    act(() => { result.current.commitDraft() })
    await answer(1)
    expect(harness.calls[1].body).toMatchObject({ entity: name, vcenter_id: VC_A })
    expect(harness.calls[1].body).not.toHaveProperty('entity_moid')
    expect(window.location.hash).not.toContain('entity_moid')
    expect(harness.calls).toHaveLength(2)
  })

  it('対象欄の入力待ち中に moid 付きの対象を選ぶと、クリックの条件で 1 回だけ読み込む', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    act(() => result.current.setEntityInput('入力途中'))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200)
    })
    act(() => result.current.filterByEntity('vm-a', VC_A, 'vm-10'))
    await answer(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500)
    })

    expect(harness.calls).toHaveLength(2)
    expect(harness.calls[1].body).toMatchObject({ entity: 'vm-a', entity_moid: 'vm-10', vcenter_id: VC_A })
    expect(window.location.hash).toContain('entity_moid=vm-10')
    expect(result.current.entityInput).toBe('vm-a')
    expect(result.current.entityInputEdited).toBe(false)
  })

  it('戻る・進むで moid のある条件と名前だけの条件を切り替え、入力待ちの編集を捨てる', async () => {
    const moidHash = `/#/timeline?range=1h&vcenter_id=${VC_A}&entity=vm-a&entity_moid=vm-10`
    const nameHash = `/#/timeline?range=1h&vcenter_id=${VC_A}&entity=vm-a`
    window.history.replaceState(null, '', nameHash)
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    expect(harness.calls[0].body).not.toHaveProperty('entity_moid')

    const navigateWhileEditing = async (hash: string, callIndex: number) => {
      act(() => result.current.setEntityInput('入力途中'))
      expect(result.current.entityInputEdited).toBe(true)
      act(() => {
        window.history.replaceState(null, '', hash)
        window.dispatchEvent(new HashChangeEvent('hashchange'))
      })
      await answer(callIndex)
      await act(async () => {
        await vi.advanceTimersByTimeAsync(500)
      })
      expect(harness.calls).toHaveLength(callIndex + 1)
      expect(result.current.entityInput).toBe('vm-a')
      expect(result.current.entityInputEdited).toBe(false)
    }

    await navigateWhileEditing(moidHash, 1)
    expect(result.current.conditions).toMatchObject({ entity: 'vm-a', entityMoid: 'vm-10' })
    expect(harness.calls[1].body).toMatchObject({ entity: 'vm-a', entity_moid: 'vm-10', vcenter_id: VC_A })

    await navigateWhileEditing(nameHash, 2)
    expect(result.current.conditions).toMatchObject({ entity: 'vm-a', entityMoid: null })
    expect(harness.calls[2].body).toMatchObject({ entity: 'vm-a', vcenter_id: VC_A })
    expect(harness.calls[2].body).not.toHaveProperty('entity_moid')
  })

  it.each(['vCenter の変更', '対象の解除'])('%s で moid を外す', async (operation) => {
    window.history.replaceState(null, '', `/#/timeline?range=1h&vcenter_id=${VC_A}&entity=vm-a&entity_moid=vm-10`)
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    expect(harness.calls[0].body.entity_moid).toBe('vm-10')
    if (operation === 'vCenter の変更') {
      act(() => { result.current.setVcenterId(VC_B); result.current.commitDraft() })
    } else {
      act(() => { result.current.clearEntity(); result.current.commitDraft() })
    }
    await answer(1)
    expect(harness.calls[1].body.vcenter_id).toBe(operation === 'vCenter の変更' ? VC_B : VC_A)
    expect(harness.calls[1].body.entity).toBe(operation === 'vCenter の変更' ? 'vm-a' : undefined)
    expect(harness.calls[1].body).not.toHaveProperty('entity_moid')
    expect(window.location.hash).not.toContain('entity_moid')
  })

  it('503 は待って 1 回だけ自動で再試行し、成功すれば表示する', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    await act(async () => {
      harness.calls[0].resolve(jsonResponse({ detail: 'busy' }, 503, { 'Retry-After': '2' }))
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(2100)
    })
    await answer(1, emptyViewResponse({ total_items: 7 }))
    await waitFor(() => expect(result.current.data?.total_items).toBe(7))
    expect(result.current.error).toBeNull()
  })

  it('503 が再試行でも続けば「混み合っています」のエラーにする', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    await act(async () => {
      harness.calls[0].resolve(jsonResponse({}, 503))
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(3100)
    })
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    await act(async () => {
      harness.calls[1].resolve(jsonResponse({}, 503))
    })
    await waitFor(() => expect(result.current.error?.kind).toBe('busy'))
    expect(result.current.error?.message).toContain('混み合って')
  })

  it('429 は自動で再試行せず、レート制限の専用の文言にする', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    await act(async () => {
      harness.calls[0].resolve(jsonResponse({ detail: 'Too many requests' }, 429))
    })
    await waitFor(() => expect(result.current.error?.kind).toBe('rate_limited'))
    expect(result.current.error?.message).toContain('短時間に操作が多すぎます')
    await act(async () => {
      await vi.advanceTimersByTimeAsync(11_000)
    })
    expect(harness.calls).toHaveLength(1)
  })

  it('503 の再試行を待っている間に条件が変わったら、待たずに新しい条件を送る', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    await act(async () => {
      harness.calls[0].resolve(jsonResponse({}, 503, { 'Retry-After': '9' }))
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500)
    })
    act(() => { result.current.setVcenterId(VC_B); result.current.commitDraft() })
    // 9 秒を待たずに新しい条件の要求が出る（古い条件の再試行は出ない）
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    expect(harness.calls[1].body.vcenter_id).toBe(VC_B)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(10_000)
    })
    expect(harness.calls).toHaveLength(2)
  })

  it('エラーの後に条件を変えたら、次の要求を予約した時点で前のエラーを消す', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    await act(async () => {
      harness.calls[0].resolve(jsonResponse({ detail: '集計できません' }, 422))
    })
    await waitFor(() => expect(result.current.error).not.toBeNull())
    act(() => { result.current.setVcenterId(VC_B); result.current.commitDraft() })
    expect(result.current.error).toBeNull()
    await waitFor(() => expect(harness.calls).toHaveLength(2))
  })

  it('422 はサーバの detail をそのまま出す', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    await act(async () => {
      harness.calls[0].resolve(
        jsonResponse({ detail: 'イベントの種類が多すぎて集計できません。vCenter を指定して絞り込んでください。' }, 422),
      )
    })
    await waitFor(() => expect(result.current.error).not.toBeNull())
    // 422 は読み直しても同じ結果なので、読み直しを出さない種類（invalid）にする
    expect(result.current.error).toEqual({
      kind: 'invalid',
      message: 'イベントの種類が多すぎて集計できません。vCenter を指定して絞り込んでください。',
    })
  })

  it('期間が不正なら API を呼ばずに理由を出す', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    act(() => { result.current.setFixedRange({ from: '2026-03-22T01:00:00.000Z', to: '2026-03-22T01:00:00.500Z' }); result.current.commitDraft() })
    await waitFor(() => expect(result.current.error?.kind).toBe('invalid'))
    expect(harness.calls).toHaveLength(1)
  })

  it('StrictMode の二重実行でも最初の読み込みは 1 回', async () => {
    renderHook(() => useTimelineViewController(onError), { wrapper: strictWrapper })
    await waitFor(() => expect(harness.calls.length).toBeGreaterThan(0))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(50)
    })
    expect(harness.calls).toHaveLength(1)
  })

  it('更新は同じ条件でも読み直す', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    act(() => result.current.refresh())
    await waitFor(() => expect(harness.calls).toHaveLength(2))
  })

  it('絞り込み（件数の推移からの期間指定）を元に戻せる', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    expect(result.current.canUndoZoom).toBe(false)
    act(() => result.current.zoomTo({ from: '2026-03-22T00:10:00.000Z', to: '2026-03-22T00:11:00.000Z' }))
    await answer(1)
    expect(result.current.canUndoZoom).toBe(true)
    expect(window.location.hash).toContain('from=')
    act(() => result.current.undoZoom())
    await waitFor(() => expect(window.location.hash).toBe('#/timeline?range=1h'))
    expect(result.current.canUndoZoom).toBe(false)
  })

  it('タブが表示中でないときは URL を書かず、読み込みもしない。戻ったら URL を書き直して読み直す', async () => {
    window.history.replaceState(null, '', '/#/events?vcenter_id=x&from=a&to=b')
    const { rerender } = renderHook(({ active }) => useTimelineViewController(onError, { active }), {
      wrapper,
      initialProps: { active: false },
    })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(100)
    })
    expect(harness.calls).toHaveLength(0)
    expect(window.location.hash).toBe('#/events?vcenter_id=x&from=a&to=b')
    // タブを開き直すと App は `#/timeline` に置き換える
    window.history.replaceState(null, '', '/#/timeline')
    rerender({ active: true })
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    expect(window.location.hash).toBe('#/timeline?range=1h')
  })

  it('他のタブからの入口リンク（hashchange）の条件を取り込んで読み込む', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    const hash = buildTimelineHash({
      ...result.current.conditions,
      range: { mode: 'fixed', from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T00:30:00.000Z' },
      anchor: '2026-03-22T00:15:00.000Z',
      entity: 'vm-z',
    })
    act(() => {
      window.history.replaceState(null, '', `/${hash}`)
      window.dispatchEvent(new HashChangeEvent('hashchange'))
    })
    await answer(1)
    expect(harness.calls[1].body).toMatchObject({ entity: 'vm-z', anchor: '2026-03-22T00:15:00.000Z' })
    expect(result.current.entityInput).toBe('vm-z')
  })

  describe('症状の id（Issue #554）', () => {
    const symptomHash = buildTimelineHash({
      range: { mode: 'rolling', durationMs: 6 * 3_600_000 },
      anchor: null, vcenterId: '', entity: '', entityMoid: null, minScore: 1,
      sources: ['event', 'alert'], cpuThresholdPct: 80, memoryThresholdPct: 85,
    }, 'task-failed')

    it('URL の症状を読み、条件を変えても URL に残す。閉じると URL から消し、読み直さない', async () => {
      window.history.replaceState(null, '', `/${symptomHash}`)
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      expect(result.current.symptom).toBe('task-failed')
      expect(harness.calls[0].body).toMatchObject({ sources: ['event', 'alert'] })
      act(() => result.current.widen())
      await answer(1)
      expect(window.location.hash).toContain('symptom=task-failed')
      act(() => result.current.clearSymptom())
      expect(result.current.symptom).toBeNull()
      await waitFor(() => expect(window.location.hash).not.toContain('symptom'))
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100)
      })
      expect(harness.calls).toHaveLength(2)
    })

    it('同じ条件に症状だけを足した URL を開くと、読み直さずに症状を取り込み、入口の回数を増やす', async () => {
      const plain = symptomHash.replace('&symptom=task-failed', '')
      window.history.replaceState(null, '', `/${plain}`)
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      expect(result.current.symptom).toBeNull()
      const before = result.current.symptomNonce
      act(() => {
        window.history.replaceState(null, '', `/${symptomHash}`)
        window.dispatchEvent(new HashChangeEvent('hashchange'))
      })
      expect(result.current.symptom).toBe('task-failed')
      expect(result.current.symptomNonce).toBe(before + 1)
      await act(async () => {
        await vi.advanceTimersByTimeAsync(100)
      })
      expect(harness.calls).toHaveLength(1)
    })

    it('症状の無いほかの入口のリンクで開き直すと、症状を外す', async () => {
      window.history.replaceState(null, '', `/${symptomHash}`)
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => {
        window.history.replaceState(null, '', `/${buildTimelineHash({ ...result.current.conditions, entity: 'vm-z' })}`)
        window.dispatchEvent(new HashChangeEvent('hashchange'))
      })
      await answer(1)
      expect(result.current.symptom).toBeNull()
    })
  })

  it('並び順は localStorage に覚える（キーは旧画面と同じ）', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    expect(result.current.sortOrder).toBe('desc')
    act(() => result.current.setSortOrder('asc'))
    expect(localStorage.getItem(TIMELINE_SORT_ORDER_STORAGE_KEY)).toBe('asc')
    expect(TIMELINE_SORT_ORDER_STORAGE_KEY).toBe('vea.timeline.sort_order')
  })

  it('最後の 1 つの種別は外せない', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    for (const kind of ['alert', 'metric', 'log'] as const) act(() => result.current.toggleSource(kind))
    expect(result.current.draftConditions.sources).toEqual(['event'])
    act(() => result.current.toggleSource('event'))
    expect(result.current.draftConditions.sources).toEqual(['event'])
  })

  it('種別の切り替えは要求の本文と URL に反映され、既定（4 種類）に戻すと URL から消える', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0, VIEW_RESPONSE_EXAMPLE)
    act(() => {
      result.current.toggleSource('event')
      result.current.toggleSource('alert')
      result.current.commitDraft()
    })
    await waitFor(() => expect(window.location.hash).toBe('#/timeline?range=1h&sources=metric%2Clog'))
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    expect(harness.calls[1].body.sources).toEqual(['metric', 'log'])
    await answer(1, VIEW_RESPONSE_EXAMPLE)
    act(() => {
      result.current.toggleSource('alert')
      result.current.toggleSource('event')
      result.current.commitDraft()
    })
    await waitFor(() => expect(window.location.hash).toBe('#/timeline?range=1h'))
  })

  it('メトリクスのしきい値は要求の本文と URL に反映され、既定に戻すと URL から消える', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0, VIEW_RESPONSE_EXAMPLE)
    act(() => {
      result.current.setCpuThreshold(90)
      result.current.setMemoryThreshold(70.5)
      result.current.commitDraft()
    })
    await waitFor(() =>
      expect(window.location.hash).toBe('#/timeline?range=1h&cpu_threshold=90&memory_threshold=70.5'),
    )
    await waitFor(() => expect(harness.calls).toHaveLength(2))
    expect(harness.calls[1].body).toMatchObject({ metric_threshold_cpu_pct: 90, metric_threshold_memory_pct: 70.5 })
    await answer(1, VIEW_RESPONSE_EXAMPLE)
    act(() => {
      result.current.setCpuThreshold(80)
      result.current.setMemoryThreshold(85)
      result.current.commitDraft()
    })
    await waitFor(() => expect(window.location.hash).toBe('#/timeline?range=1h'))
  })

  it('URL の種別としきい値を復元して、その条件で読み込む', async () => {
    window.history.replaceState(null, '', '/#/timeline?range=1h&sources=metric,log&cpu_threshold=95')
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    expect(harness.calls[0].body).toMatchObject({
      sources: ['metric', 'log'],
      metric_threshold_cpu_pct: 95,
      metric_threshold_memory_pct: 85,
    })
    expect(result.current.conditions.cpuThresholdPct).toBe(95)
  })

  it.each([
    ['逆順の期間', '#/timeline?from=2026-03-22T02:00:00Z&to=2026-03-22T01:00:00Z', '開始'],
    ['片方だけの期間', '#/timeline?from=2026-03-22T02:00:00Z', '両方'],
    ['UUID でない vcenter_id', '#/timeline?range=1h&vcenter_id=abc', 'UUID'],
  ])('URL が不正（%s）なら API を呼ばずに理由を出し、URL を書き換えない', async (_name, hash, reason) => {
    window.history.replaceState(null, '', `/${hash}`)
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await waitFor(() => expect(result.current.error?.kind).toBe('invalid'))
    expect(result.current.error?.message).toContain(reason)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(100)
    })
    expect(harness.calls).toHaveLength(0)
    expect(window.location.hash).toBe(hash)
    // 利用者が条件を変えると、その条件で読み込み、URL も書き直す
    act(() => { result.current.selectRollingPreset(6 * 3_600_000); result.current.commitDraft() })
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    expect(result.current.error).toBeNull()
    expect(window.location.hash).toBe('#/timeline?range=6h')
  })

  it('Z の無い URL の時刻は UTC として読み込む', async () => {
    window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00&to=2026-03-22T01:00:00')
    renderHook(() => useTimelineViewController(onError), { wrapper })
    await waitFor(() => expect(harness.calls).toHaveLength(1))
    expect(harness.calls[0].body).toMatchObject({ from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T01:00:00.000Z' })
  })

  it('不正な URL が hashchange で来ても、読み込まず URL を書き換えない', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    const bad = '#/timeline?from=2026-03-22T02:00:00Z&to=2026-03-22T01:00:00Z'
    act(() => {
      window.history.replaceState(null, '', `/${bad}`)
      window.dispatchEvent(new HashChangeEvent('hashchange'))
    })
    await waitFor(() => expect(result.current.error?.kind).toBe('invalid'))
    expect(window.location.hash).toBe(bad)
    expect(harness.calls).toHaveLength(1)
  })

  it('入口リンク（hashchange）で条件を取り込んだときの読み込みは 1 回だけ', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    act(() => {
      window.history.replaceState(
        null,
        '',
        '/#/timeline?from=2026-03-22T00:00:00.000Z&to=2026-03-22T00:30:00.000Z&entity=vm-z',
      )
      window.dispatchEvent(new HashChangeEvent('hashchange'))
    })
    await answer(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200)
    })
    expect(harness.calls).toHaveLength(2)
    expect(result.current.conditions.entity).toBe('vm-z')
  })

  it('タブに戻ったときの読み直しは直近 N 時間のときだけ（固定の期間では読み直さない）', async () => {
    window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00.000Z&to=2026-03-22T01:00:00.000Z')
    const { rerender } = renderHook(({ active }) => useTimelineViewController(onError, { active }), {
      wrapper,
      initialProps: { active: true },
    })
    await answer(0)
    rerender({ active: false })
    window.history.replaceState(null, '', '/#/timeline')
    rerender({ active: true })
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200)
    })
    expect(harness.calls).toHaveLength(1)
    expect(window.location.hash).toContain('from=2026-03-22T00%3A00%3A00.000Z')
  })

  it('タブが非表示のあいだに入口リンクが来て、戻ったときは新しい条件で 1 回だけ読み込む', async () => {
    const { rerender } = renderHook(({ active }) => useTimelineViewController(onError, { active }), {
      wrapper,
      initialProps: { active: true },
    })
    await answer(0)
    rerender({ active: false })
    act(() => {
      window.history.replaceState(null, '', '/#/timeline?range=1h&entity=vm-q')
      window.dispatchEvent(new HashChangeEvent('hashchange'))
    })
    rerender({ active: true })
    await answer(1)
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200)
    })
    expect(harness.calls).toHaveLength(2)
    expect(harness.calls[1].body.entity).toBe('vm-q')
  })

  it('タブの表示が先に切り替わっても（hashchange の取り込みより前でも）、入口リンクの条件を URL から消さない', async () => {
    const { rerender, result } = renderHook(({ active }) => useTimelineViewController(onError, { active }), {
      wrapper,
      initialProps: { active: true },
    })
    await answer(0)
    rerender({ active: false })
    // hashchange を配る前に、アプリがタブを表示に切り替える順序
    window.history.replaceState(null, '', '/#/timeline?range=1h&entity=vm-q')
    rerender({ active: true })
    expect(window.location.hash).toContain('entity=vm-q')
    await answer(1)
    expect(harness.calls[1].body.entity).toBe('vm-q')
    expect(result.current.conditions.entity).toBe('vm-q')
    // 読み込みが重複していない（最初の 1 回と、入口リンクの条件での 1 回だけ）
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500)
    })
    expect(harness.calls).toHaveLength(2)
  })

  it('期間の入力欄は「この期間にする」と「この条件で読み込む」まで確定せず、編集していない側の秒を落とさない', async () => {
    window.history.replaceState(
      null,
      '',
      '/#/timeline?from=2026-03-22T00:00:30.000Z&to=2026-03-22T01:00:45.000Z',
    )
    localStorage.setItem('vea.displayTimeZone', 'UTC')
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    act(() => result.current.setRangeParts({ ...result.current.rangeParts, toTime: '02:00' }))
    await act(async () => {
      await vi.advanceTimersByTimeAsync(200)
    })
    expect(harness.calls).toHaveLength(1) // 入力しただけでは読み込まない
    act(() => { result.current.applyRangeParts(); result.current.commitDraft() })
    await answer(1)
    expect(harness.calls[1].body.from).toBe('2026-03-22T00:00:30.000Z') // 触っていない側の秒は保つ
    expect(harness.calls[1].body.to).toBe('2026-03-22T02:00:59.000Z') // 編集した側は分の末尾まで
  })

  describe('夏時間の戻りをまたぐ期間（America/New_York、05:50Z〜06:10Z は入力欄では 01:50〜01:10）', () => {
    const open = async () => {
      window.history.replaceState(null, '', '/#/timeline?from=2026-11-01T05:50:00.000Z&to=2026-11-01T06:10:00.000Z')
      localStorage.setItem('vea.displayTimeZone', 'America/New_York')
      const hook = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      return hook
    }

    it('開始だけを編集して「この期間にする」で確定すると、終了は今の値（06:10Z）のまま、開始は編集した値になる', async () => {
      const { result } = await open()
      expect(result.current.rangeParts).toMatchObject({ fromTime: '01:50', toTime: '01:10' })
      act(() => result.current.setRangeParts({ ...result.current.rangeParts, fromTime: '01:45' }))
      act(() => { result.current.applyRangeParts(); result.current.commitDraft() })
      expect(result.current.rangeInputError).toBeNull()
      await answer(1)
      expect(harness.calls[1].body.from).toBe('2026-11-01T05:45:00.000Z') // 1 回目の出現
      expect(harness.calls[1].body.to).toBe('2026-11-01T06:10:00.000Z')
    })

    it('何も編集せずに適用しても、エラーにならず期間は変わらない', async () => {
      const { result } = await open()
      act(() => { result.current.applyRangeParts(); result.current.commitDraft() })
      expect(result.current.rangeInputError).toBeNull()
      expect(result.current.resolvedRange).toEqual({ from: '2026-11-01T05:50:00.000Z', to: '2026-11-01T06:10:00.000Z' })
    })

    it('編集した側の不正（順序の逆転・存在しない時刻・90 日超）は従来どおりエラーにする', async () => {
      const { result } = await open()
      act(() => result.current.setRangeParts({ ...result.current.rangeParts, toTime: '00:30' }))
      act(() => result.current.applyRangeParts())
      expect(result.current.rangeInputError).toContain('前')
      act(() => result.current.setRangeParts({ ...result.current.rangeParts, toDate: '2026-03-08', toTime: '02:30' }))
      act(() => result.current.applyRangeParts())
      expect(result.current.rangeInputError).toContain('存在しません')
      act(() => result.current.setRangeParts({ ...result.current.rangeParts, fromDate: '2026-06-01', fromTime: '12:00', toDate: '2026-11-01', toTime: '12:00' }))
      act(() => result.current.applyRangeParts())
      expect(result.current.rangeInputError).toContain('90')
      expect(harness.calls).toHaveLength(1)
    })
  })

  it('期間の入力が片方だけのときは適用せず理由を出す。絞り込みを戻しても入力と理由は残し、取り消しで消える', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    act(() => result.current.setRangeParts({ fromDate: '', fromTime: '', toDate: '', toTime: '' }))
    act(() => result.current.applyRangeParts())
    expect(result.current.rangeInputError).toContain('両方')
    expect(harness.calls).toHaveLength(1)
    act(() => result.current.zoomTo({ from: '2026-03-22T00:10:00.000Z', to: '2026-03-22T00:11:00.000Z' }))
    await answer(1)
    act(() => result.current.setRangeParts({ fromDate: '', fromTime: '', toDate: '', toTime: '' }))
    act(() => result.current.applyRangeParts())
    expect(result.current.rangeInputError).not.toBeNull()
    // 入力したまま戻しても、誤った入力は黙って捨てずに残す（確定は直すまで止まる）。
    act(() => result.current.undoZoom())
    expect(result.current.rangeInputError).toContain('両方')
    expect(result.current.rangeParts).toEqual({ fromDate: '', fromTime: '', toDate: '', toTime: '' })
    act(() => result.current.discardDraft())
    expect(result.current.rangeInputError).toBeNull()
    expect(result.current.rangeParts.fromDate).not.toBe('')
  })

  describe('入口（entry と entryNonce）', () => {
    const ANCHOR = '2026-03-22T00:15:00.000Z'
    const RANGE = { from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T00:30:00.000Z' }
    const navigateTo = (hash: string) => act(() => {
      window.history.replaceState(null, '', `/${hash}`)
      window.dispatchEvent(new HashChangeEvent('hashchange'))
    })
    const anchoredHash = (anchor: string) => buildTimelineHash({
      ...result().conditions, range: { mode: 'fixed', ...RANGE }, anchor,
    })
    let current: { current: ReturnType<typeof useTimelineViewController> }
    const result = () => current.current
    const open = () => {
      current = renderHook(() => useTimelineViewController(onError), { wrapper }).result
    }

    it('起点の無い URL は直接開く、起点のある URL は起点付きとして入口を決める', async () => {
      open()
      await answer(0)
      expect(result().entry).toBe('direct')
      window.history.replaceState(null, '', `/#/timeline?from=${RANGE.from}&to=${RANGE.to}&anchor=${ANCHOR}`)
      open()
      await answer(1)
      expect(result().entry).toBe('anchor')
    })

    it('URL の取り込みで条件が変わると増え、別の起点付きの URL でも増える。同じ条件の URL では増えない', async () => {
      open()
      await answer(0)
      const first = result().entryNonce
      navigateTo(anchoredHash(ANCHOR))
      await answer(1)
      expect(result().entry).toBe('anchor')
      expect(result().entryNonce).toBe(first + 1)
      navigateTo(anchoredHash('2026-03-22T00:20:00.000Z'))
      await answer(2)
      expect(result().entry).toBe('anchor')
      expect(result().entryNonce).toBe(first + 2)
      // 同じ条件への移動（書き方だけが違う URL）では作り直さない。
      navigateTo(`${anchoredHash('2026-03-22T00:20:00.000Z')}&`)
      expect(result().entryNonce).toBe(first + 2)
      expect(harness.calls).toHaveLength(3)
    })

    it('条件の欄や行の操作で条件を変えても、入口も回数も変えない', async () => {
      window.history.replaceState(null, '', `/#/timeline?from=${RANGE.from}&to=${RANGE.to}&anchor=${ANCHOR}`)
      open()
      await answer(0)
      const first = result().entryNonce
      act(() => result().setAnchor(null))
      await answer(1)
      act(() => { result().selectRollingPreset(6 * 3_600_000); result().commitDraft() })
      await answer(2)
      act(() => result().filterByEntity('vm-a', VC_A, 'vm-10'))
      await answer(3)
      act(() => result().zoomTo(RANGE))
      await answer(4)
      act(() => result().refresh())
      await answer(5)
      expect(result().entry).toBe('anchor')
      expect(result().entryNonce).toBe(first)
    })

    it('保存結果を表示すると増え、起点付きの保存結果から再集計で外れると入口だけ起点付きに変わる', async () => {
      open()
      await answer(0)
      const first = result().entryNonce
      act(() => result().showSavedResult(
        { snapshotId: 'snap-1', note: 'メモ', savedAt: RANGE.to, result: emptyViewResponse() },
        { ...RANGE, anchor: ANCHOR },
      ))
      expect(result().entryNonce).toBe(first + 1)
      // 起点を含んでいても、保存結果の入口を優先する（4.1）。
      expect(result().entry).toBe('saved')
      act(() => result().reaggregate())
      await answer(1)
      expect(result().entry).toBe('anchor')
      expect(result().entryNonce).toBe(first + 1)
    })

    it('保存結果から外れたときは、要求した条件の鍵が無い状態から新しい鍵へ 1 度だけ替わる（開く前の鍵を返さない）', async () => {
      const keys: (string | null)[] = []
      const { result: hook } = renderHook(() => {
        const controller = useTimelineViewController(onError)
        if (keys.at(-1) !== controller.requestedConditionsKey) keys.push(controller.requestedConditionsKey)
        return controller
      }, { wrapper })
      await answer(0)
      const before = hook.current.requestedConditionsKey
      expect(before).not.toBeNull()
      act(() => hook.current.showSavedResult(
        { snapshotId: 'snap-1', note: 'メモ', savedAt: RANGE.to, result: emptyViewResponse() },
        RANGE,
      ))
      const shown = keys.length
      act(() => hook.current.reaggregate())
      await answer(1)
      const after = hook.current.requestedConditionsKey
      expect(after).not.toBeNull()
      expect(after).not.toBe(before)
      expect(keys.slice(shown - 1)).toEqual([null, after])
    })

    it('保存結果の表示中に条件を変えて外れたときも、回数は増やさず、変えた後の起点で入口を決める', async () => {
      open()
      await answer(0)
      act(() => result().showSavedResult(
        { snapshotId: 'snap-1', note: 'メモ', savedAt: RANGE.to, result: emptyViewResponse() },
        RANGE,
      ))
      const shown = result().entryNonce
      act(() => result().setAnchor(ANCHOR))
      await answer(1)
      expect(result().savedView).toBeNull()
      expect(result().entry).toBe('anchor')
      expect(result().entryNonce).toBe(shown)
    })

    describe('症状（Issue #554）は、保存結果やスナップショットの条件へ移ると外す', () => {
      const symptomHash = () => `/#/timeline?from=${RANGE.from}&to=${RANGE.to}&symptom=host-down`

      it('スナップショットの条件で再集計すると、症状を外し URL からも消す', async () => {
        window.history.replaceState(null, '', symptomHash())
        open()
        await answer(0)
        expect(result().symptom).toBe('host-down')
        act(() => result().applySnapshotConditions(RANGE, VC_A))
        await answer(1)
        expect(result().symptom).toBeNull()
        expect(window.location.hash).not.toContain('symptom')
      })

      it('保存結果を表示すると、症状を外す', async () => {
        window.history.replaceState(null, '', symptomHash())
        open()
        await answer(0)
        act(() => result().showSavedResult(
          { snapshotId: 'snap-1', note: 'メモ', savedAt: RANGE.to, result: emptyViewResponse() },
          RANGE,
        ))
        expect(result().symptom).toBeNull()
      })

      it('保存時の条件へ戻すと、症状を外す', async () => {
        window.history.replaceState(null, '', symptomHash())
        open()
        await answer(0)
        act(() => result().applyViewRequest({ ...RANGE, anchor: ANCHOR }))
        await answer(1)
        expect(result().symptom).toBeNull()
      })

      it('同じ症状の URL を開き直すと、読み直さずに症状の回数を増やす（症状のタブを開き直すため）', async () => {
        window.history.replaceState(null, '', symptomHash())
        open()
        await answer(0)
        const before = result().symptomNonce
        navigateTo(symptomHash().slice(1))
        expect(result().symptom).toBe('host-down')
        expect(result().symptomNonce).toBe(before + 1)
      })
    })

    it('スナップショットの条件で再集計すると増える', async () => {
      open()
      await answer(0)
      const first = result().entryNonce
      act(() => result().applySnapshotConditions(RANGE, VC_A))
      await answer(1)
      expect(result().entryNonce).toBe(first + 1)
      expect(result().entry).toBe('saved')
      act(() => result().applyViewRequest({ ...RANGE, anchor: ANCHOR }))
      await answer(2)
      expect(result().entryNonce).toBe(first + 2)
      // 起点を含む保存結果の条件でも、保存結果の入口にする（段 3 の起点付きにしない）。
      expect(result().entry).toBe('saved')
      // 1023px 以下で一覧を先に置く判定は、段の入口とは別に起点の有無で持つ（main と同じ）。
      expect(result().entryHasAnchor).toBe(true)
    })

    it('起点の有無（一覧を先に置く判定）は、保存結果の表示・再集計・保存結果から外れたときに main と同じく変わる', async () => {
      window.history.replaceState(null, '', `/#/timeline?from=${RANGE.from}&to=${RANGE.to}&anchor=${ANCHOR}`)
      open()
      await answer(0)
      expect(result().entryHasAnchor).toBe(true)
      act(() => result().showSavedResult(
        { snapshotId: 'snap-1', note: 'メモ', savedAt: RANGE.to, result: emptyViewResponse() },
        RANGE,
      ))
      expect(result().entryHasAnchor).toBe(false)
      // 保存結果から外れても、起点の有無は決め直さない。
      act(() => result().setAnchor(ANCHOR))
      await answer(1)
      expect(result().entry).toBe('anchor')
      expect(result().entryHasAnchor).toBe(false)
      act(() => result().applySnapshotConditions(RANGE, VC_A))
      await answer(2)
      expect(result().entryHasAnchor).toBe(false)
    })

    it('拡大は、条件が変わって読み直すときだけ true を返す', async () => {
      open()
      await answer(0)
      let changed = false
      act(() => { changed = result().zoomTo(RANGE) })
      expect(changed).toBe(true)
      await answer(1)
      act(() => { changed = result().zoomTo(RANGE) })
      expect(changed).toBe(false)
      expect(harness.calls).toHaveLength(2)
    })

    it('起点が無く vCenter と moid がある URL は対象を絞る、起点もあれば起点付き、moid が無ければ直接開く', async () => {
      const base = `/#/timeline?from=${RANGE.from}&to=${RANGE.to}`
      window.history.replaceState(null, '', `${base}&vcenter_id=${VC_A}&entity_moid=vm-10`)
      open()
      await answer(0)
      expect(result().entry).toBe('target')
      window.history.replaceState(null, '', `${base}&vcenter_id=${VC_A}&entity_moid=vm-10&anchor=${ANCHOR}`)
      open()
      await answer(1)
      // 起点と対象の両方があるときは起点付き（13 章の決定 4）。
      expect(result().entry).toBe('anchor')
      window.history.replaceState(null, '', `${base}&vcenter_id=${VC_A}&entity=vm-a`)
      open()
      await answer(2)
      expect(result().entry).toBe('direct')
    })

    it('対象を絞る URL へ移ると作り直し、画面の中で対象や起点を変えても入口は変えない', async () => {
      open()
      await answer(0)
      const first = result().entryNonce
      navigateTo(buildTimelineHash({ ...result().conditions, vcenterId: VC_A, entityMoid: 'vm-10', entity: 'vm-a' }))
      await answer(1)
      expect(result().entry).toBe('target')
      expect(result().entryNonce).toBe(first + 1)
      act(() => { result().clearEntity(); result().commitDraft() })
      await answer(2)
      act(() => result().setAnchor(ANCHOR))
      await answer(3)
      expect(result().entry).toBe('target')
      expect(result().entryNonce).toBe(first + 1)
    })

    it('対象を含む保存結果から外れると、起点が無ければ直接開くに移る（対象を絞るにはしない）', async () => {
      open()
      await answer(0)
      act(() => result().showSavedResult(
        { snapshotId: 'snap-1', note: 'メモ', savedAt: RANGE.to, result: emptyViewResponse() },
        { ...RANGE, vcenter_id: VC_A, entity_moid: 'vm-10' },
      ))
      expect(result().entry).toBe('saved')
      const shown = result().entryNonce
      act(() => result().reaggregate())
      await answer(1)
      expect(result().entry).toBe('direct')
      expect(result().entryNonce).toBe(shown)
    })

    it('スナップショットの条件で再集計した入口は、「更新」で注記と一緒に外れ、条件を変えたときも回数を増やさずに外れる', async () => {
      open()
      await answer(0)
      act(() => result().applyViewRequest({ ...RANGE, anchor: ANCHOR }))
      await answer(1)
      const shown = result().entryNonce
      expect(result().entry).toBe('saved')
      expect(result().notice).not.toBeNull()
      act(() => result().refresh())
      await answer(2)
      // 注記と入口を揃える（注記だけ消えて保存結果の入口が残らない）。
      expect(result().notice).toBeNull()
      expect(result().entry).toBe('anchor')
      expect(result().entryNonce).toBe(shown)
      // 同じ条件の URL へ戻っても、入口と回数は変えない。
      navigateTo(buildTimelineHash(result().conditions))
      expect(result().entry).toBe('anchor')
      expect(result().entryNonce).toBe(shown)
      act(() => result().applyViewRequest({ ...RANGE, anchor: ANCHOR }))
      await answer(3)
      expect(result().entry).toBe('saved')
      act(() => { result().selectRollingPreset(6 * 3_600_000); result().commitDraft() })
      await answer(4)
      expect(result().entry).toBe('anchor')
      act(() => result().applySnapshotConditions(RANGE, VC_A))
      await answer(5)
      expect(result().entry).toBe('saved')
      const again = result().entryNonce
      act(() => { result().setMinScore(10); result().commitDraft() })
      await answer(6)
      expect(result().entry).toBe('direct')
      expect(result().entryNonce).toBe(again)
    })

    it('今の条件の結果が出たか（URL の問題を含む）を返す', async () => {
      open()
      expect(result().resultSettled).toBe(false)
      await answer(0)
      await waitFor(() => expect(result().resultSettled).toBe(true))
      navigateTo('#/timeline?from=nope')
      await waitFor(() => expect(result().urlIssue).not.toBeNull())
      expect(result().resultSettled).toBe(true)
    })
  })

  describe('条件の下書き（G2）', () => {
    const HOUR = 3_600_000
    const navigateTo = (hash: string) => act(() => {
      window.history.replaceState(null, '', `/${hash}`)
      window.dispatchEvent(new HashChangeEvent('hashchange'))
    })

    it('条件の欄の操作は下書きに書くだけで、読み込まず URL も変えない。確定で 1 回だけ読み込む', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => {
        result.current.selectRollingPreset(6 * HOUR)
        result.current.setVcenterId(VC_A)
        result.current.toggleSource('log')
        result.current.setMinScore(40)
      })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(500)
      })
      expect(harness.calls).toHaveLength(1)
      expect(window.location.hash).toBe('#/timeline?range=1h')
      expect(result.current.hasDraft).toBe(true)
      expect(result.current.conditions.range).toEqual({ mode: 'rolling', durationMs: HOUR })
      expect(result.current.draftConditions).toMatchObject({
        range: { mode: 'rolling', durationMs: 6 * HOUR }, vcenterId: VC_A, minScore: 40, sources: ['event', 'alert', 'metric'],
      })
      let changed = false
      act(() => { changed = result.current.commitDraft() })
      expect(changed).toBe(true)
      expect(result.current.hasDraft).toBe(false)
      await answer(1)
      expect(harness.calls[1].body).toMatchObject({ vcenter_id: VC_A, min_score: 40, sources: ['event', 'alert', 'metric'] })
      await waitFor(() => expect(window.location.hash).toContain('range=6h'))
      await act(async () => {
        await vi.advanceTimersByTimeAsync(500)
      })
      expect(harness.calls).toHaveLength(2)
    })

    it('「変更を取り消す」で下書きと対象の欄の入力を捨て、読み込まない', async () => {
      window.history.replaceState(null, '', '/#/timeline?range=1h&entity=vm-a')
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => {
        result.current.selectRollingPreset(24 * HOUR)
        result.current.setEntityInput('vm-b')
      })
      expect(result.current.hasDraft).toBe(true)
      act(() => result.current.discardDraft())
      expect(result.current.hasDraft).toBe(false)
      expect(result.current.entityInput).toBe('vm-a')
      await act(async () => {
        await vi.advanceTimersByTimeAsync(TIMELINE_ENTITY_DEBOUNCE_MS + 100)
      })
      expect(result.current.hasDraft).toBe(false)
      expect(harness.calls).toHaveLength(1)
    })

    it('確定した条件と同じ値に戻したら下書きなしになり、確定しても読み込まない', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.selectRollingPreset(6 * HOUR))
      act(() => result.current.selectRollingPreset(HOUR))
      expect(result.current.hasDraft).toBe(false)
      let changed = true
      act(() => { changed = result.current.commitDraft() })
      expect(changed).toBe(false)
      await act(async () => {
        await vi.advanceTimersByTimeAsync(200)
      })
      expect(harness.calls).toHaveLength(1)
    })

    it('対象の欄の待ち時間の途中で確定しても、入力した名前で読み込む', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.setEntityInput('esx'))
      expect(result.current.hasDraft).toBe(true)
      act(() => { result.current.commitDraft() })
      await answer(1)
      expect(harness.calls[1].body.entity).toBe('esx')
      await act(async () => {
        await vi.advanceTimersByTimeAsync(TIMELINE_ENTITY_DEBOUNCE_MS + 100)
      })
      expect(result.current.hasDraft).toBe(false)
      expect(harness.calls).toHaveLength(2)
    })

    it('差分で持つ: 下書きの間に拡大しても、期間を下書きしていなければ確定で拡大の期間に戻らない', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.setMinScore(40))
      const zoomed = { from: '2026-03-22T00:10:00.000Z', to: '2026-03-22T00:20:00.000Z' }
      act(() => { result.current.zoomTo(zoomed) })
      await answer(1)
      expect(result.current.hasDraft).toBe(true)
      act(() => { result.current.commitDraft() })
      await answer(2)
      expect(harness.calls[2].body).toMatchObject({ ...zoomed, min_score: 40 })
      // 期間は変えていないので、拡大の履歴も残す。
      expect(result.current.canUndoZoom).toBe(true)
    })

    it('期間を変えて確定したときだけ拡大の履歴を消す', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => { result.current.zoomTo({ from: '2026-03-22T00:10:00.000Z', to: '2026-03-22T00:20:00.000Z' }) })
      await answer(1)
      act(() => { result.current.selectRollingPreset(6 * HOUR); result.current.commitDraft() })
      await answer(2)
      expect(result.current.canUndoZoom).toBe(false)
    })

    it('起点の前後は、確定するときの起点から計算する（下書きの間に起点を替えても新しい起点を使う）', async () => {
      window.history.replaceState(null, '', '/#/timeline?range=1h&anchor=2026-03-22T00:30:00.000Z')
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.selectAnchorWindow(15 * 60_000))
      act(() => result.current.setAnchor('2026-03-22T00:40:00.000Z'))
      await answer(1)
      expect(result.current.draft.range).toEqual({ kind: 'anchorWindow', halfWidthMs: 15 * 60_000 })
      act(() => { result.current.commitDraft() })
      await answer(2)
      expect(harness.calls[2].body).toMatchObject({
        from: '2026-03-22T00:25:00.000Z', to: '2026-03-22T00:55:00.000Z', anchor: '2026-03-22T00:40:00.000Z',
      })
    })

    it('起点を解除すると、計算できなくなった「起点の前後」の下書きだけを捨てる', async () => {
      window.history.replaceState(null, '', '/#/timeline?range=1h&anchor=2026-03-22T00:30:00.000Z')
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => {
        result.current.selectAnchorWindow(HOUR)
        result.current.setMinScore(40)
      })
      act(() => result.current.setAnchor(null))
      await answer(1)
      expect(result.current.draft).toEqual({ minScore: 40 })
      expect(result.current.changeNotice?.text).toContain('起点を解除')
      // 捨てたので、起点を付け直しても「起点の前後」の下書きは戻らない。
      act(() => result.current.setAnchor('2026-03-22T00:40:00.000Z'))
      await answer(2)
      expect(result.current.draft).toEqual({ minScore: 40 })
    })

    it('拡大・起点はすぐ読み直して 1 行の知らせを出し、確定で知らせを消す', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => { result.current.zoomTo({ from: '2026-03-22T00:10:00.000Z', to: '2026-03-22T00:20:00.000Z' }) })
      expect(result.current.changeNotice?.text).toContain('拡大したため')
      await answer(1)
      act(() => result.current.undoZoom())
      expect(result.current.changeNotice?.text).toContain('絞り込み前の期間に戻した')
      await answer(2)
      act(() => result.current.setAnchor('2026-03-22T00:15:00.000Z'))
      expect(result.current.changeNotice?.text).toContain('起点を付けて')
      await answer(3)
      act(() => { result.current.setMinScore(40); result.current.commitDraft() })
      expect(result.current.changeNotice).toBeNull()
    })

    it('「この対象で絞る」はすぐ読み直し、下書きの対象と vCenter の差分だけを捨てる', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => {
        result.current.setVcenterId(VC_B)
        result.current.setEntityInput('typed')
        result.current.setMinScore(40)
      })
      act(() => result.current.filterByEntity('vm-a', VC_A, 'vm-10'))
      await answer(1)
      expect(harness.calls[1].body).toMatchObject({ vcenter_id: VC_A, entity: 'vm-a', entity_moid: 'vm-10', min_score: 1 })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(TIMELINE_ENTITY_DEBOUNCE_MS + 100)
      })
      expect(result.current.draft).toEqual({ minScore: 40 })
    })

    it('調査の跡があるときの「この対象で絞る」は下書きに入れ、読み込まない', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.draftEntity('vm-a', VC_A, 'vm-10'))
      await act(async () => {
        await vi.advanceTimersByTimeAsync(200)
      })
      expect(harness.calls).toHaveLength(1)
      expect(result.current.draftConditions).toMatchObject({ vcenterId: VC_A, entity: 'vm-a', entityMoid: 'vm-10' })
      act(() => { result.current.commitDraft() })
      await answer(1)
      expect(harness.calls[1].body).toMatchObject({ vcenter_id: VC_A, entity: 'vm-a', entity_moid: 'vm-10' })
    })

    it('0 件の「期間を広げる」はすぐ読み直し、下書きの期間の差分を捨てる', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => {
        result.current.setFixedRange({ from: '2026-03-21T00:00:00.000Z', to: '2026-03-21T01:00:00.000Z' })
        result.current.setMinScore(40)
      })
      act(() => result.current.widen())
      await answer(1)
      expect(result.current.conditions.range).toEqual({ mode: 'rolling', durationMs: 6 * HOUR })
      expect(result.current.draft).toEqual({ minScore: 40 })
    })

    it('URL の条件が読めなかったときは、既定と同じ期間を選び直しても下書きになり、確定で読み込む', async () => {
      window.history.replaceState(null, '', '/#/timeline?range=2h')
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await waitFor(() => expect(result.current.error?.kind).toBe('invalid'))
      expect(result.current.conditions.range).toEqual({ mode: 'rolling', durationMs: HOUR })
      act(() => result.current.selectRollingPreset(HOUR))
      expect(result.current.hasDraft).toBe(true)
      act(() => { result.current.commitDraft() })
      await waitFor(() => expect(harness.calls).toHaveLength(1))
      expect(result.current.urlIssue).toBeNull()
      expect(window.location.hash).toBe('#/timeline?range=1h')
    })

    it('「更新」は下書きを残す', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.setMinScore(40))
      act(() => result.current.refresh())
      await answer(1)
      expect(harness.calls[1].body.min_score).toBe(1)
      expect(result.current.draft).toEqual({ minScore: 40 })
    })

    it('同じ値に戻して消えた下書きは、拡大しても戻らない（6h→1h→拡大）', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.selectRollingPreset(6 * HOUR))
      act(() => result.current.selectRollingPreset(HOUR))
      act(() => { result.current.zoomTo({ from: '2026-03-22T00:10:00.000Z', to: '2026-03-22T00:20:00.000Z' }) })
      await answer(1)
      expect(result.current.hasDraft).toBe(false)
      expect(result.current.draft).toEqual({})
    })

    it('値を変えずに「この期間にする」を押した下書きは、拡大しても現れない。押したときは一言出す', async () => {
      window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00.000Z&to=2026-03-22T01:00:00.000Z')
      localStorage.setItem('vea.displayTimeZone', 'UTC')
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.applyRangeParts())
      expect(result.current.rangeNote).toBe('期間は変わっていません。')
      expect(result.current.hasDraft).toBe(false)
      act(() => { result.current.zoomTo({ from: '2026-03-22T00:10:00.000Z', to: '2026-03-22T00:20:00.000Z' }) })
      await answer(1)
      expect(result.current.hasDraft).toBe(false)
      expect(result.current.rangeNote).toBeNull()
    })

    it('起点の前後を今と同じ値で押した下書きは、起点を替えても現れない', async () => {
      window.history.replaceState(
        null, '', '/#/timeline?from=2026-03-22T00:00:00.000Z&to=2026-03-22T01:00:00.000Z&anchor=2026-03-22T00:30:00.000Z',
      )
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.selectAnchorWindow(30 * 60_000))
      expect(result.current.hasDraft).toBe(false)
      act(() => result.current.setAnchor('2026-03-22T00:40:00.000Z'))
      await answer(1)
      expect(result.current.hasDraft).toBe(false)
      expect(result.current.draft).toEqual({})
    })

    it('拡大で確定した条件が下書きと同じ値になったら、その項目を下書きから除く', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      const zoomed = { from: '2026-03-22T00:10:00.000Z', to: '2026-03-22T00:20:00.000Z' }
      act(() => { result.current.setFixedRange(zoomed); result.current.setMinScore(40) })
      act(() => { result.current.zoomTo(zoomed) })
      await answer(1)
      expect(result.current.draft).toEqual({ minScore: 40 })
      // 除いたので、拡大を戻しても期間の下書きは戻らない。
      act(() => result.current.undoZoom())
      await answer(2)
      expect(result.current.draft).toEqual({ minScore: 40 })
    })

    it('「期間を広げる」「この対象で絞る」「更新」「再集計」で、拡大・起点の知らせを消す', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      const zoom = (minute: number) => act(() => {
        result.current.zoomTo({ from: `2026-03-22T00:${minute}:00.000Z`, to: `2026-03-22T00:${minute + 5}:00.000Z` })
      })
      zoom(10)
      await answer(1)
      act(() => result.current.widen())
      expect(result.current.changeNotice).toBeNull()
      await answer(2)
      zoom(20)
      await answer(3)
      act(() => result.current.filterByEntity('vm-a'))
      expect(result.current.changeNotice).toBeNull()
      await answer(4)
      zoom(30)
      await answer(5)
      act(() => result.current.refresh())
      expect(result.current.changeNotice).toBeNull()
      await answer(6)
      act(() => result.current.setAnchor('2026-03-22T00:15:00.000Z'))
      await answer(7)
      act(() => result.current.reaggregate())
      expect(result.current.changeNotice).toBeNull()
    })

    it('知らせは出すたびに番号が増える', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => { result.current.zoomTo({ from: '2026-03-22T00:10:00.000Z', to: '2026-03-22T00:20:00.000Z' }) })
      const first = result.current.changeNotice!.seq
      expect(result.current.changeNotice?.short).toBe('拡大した期間で読み直しました。')
      await answer(1)
      act(() => result.current.undoZoom())
      expect(result.current.changeNotice!.seq).toBeGreaterThan(first)
      expect(result.current.getChangeNoticeSeq()).toBe(result.current.changeNotice!.seq)
    })

    it('入力したが「この期間にする」を押していない期間も、確定で読み込む。入力中は下書きありにする', async () => {
      window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00.000Z&to=2026-03-22T01:00:00.000Z')
      localStorage.setItem('vea.displayTimeZone', 'UTC')
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.setRangeParts({ ...result.current.rangeParts, toTime: '02:00' }))
      expect(result.current.hasDraft).toBe(true)
      let changed = false
      act(() => { changed = result.current.commitDraft() })
      expect(changed).toBe(true)
      await answer(1)
      expect(harness.calls[1].body).toMatchObject({ from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T02:00:59.000Z' })
      expect(result.current.hasDraft).toBe(false)
    })

    const openFixedUtc = async () => {
      window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00.000Z&to=2026-03-22T01:00:00.000Z')
      localStorage.setItem('vea.displayTimeZone', 'UTC')
      const hook = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      return hook
    }
    const zoomed = { from: '2026-03-22T00:10:00.000Z', to: '2026-03-22T00:20:00.000Z' }

    it('入力したまま拡大しても、入力した期間は下書きの期間に移り、確定でその期間を読み込む', async () => {
      const { result } = await openFixedUtc()
      act(() => result.current.setRangeParts({ ...result.current.rangeParts, toTime: '02:00' }))
      act(() => { result.current.zoomTo(zoomed) })
      await answer(1)
      expect(result.current.hasDraft).toBe(true)
      expect(result.current.draft.range).toEqual({ kind: 'fixed', from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T02:00:59.000Z' })
      act(() => { result.current.commitDraft() })
      await answer(2)
      expect(harness.calls[2].body).toMatchObject({ from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T02:00:59.000Z' })
    })

    it('入力したまま拡大して戻しても、古い入力は入力欄に戻らない（下書きの期間として残る）', async () => {
      const { result } = await openFixedUtc()
      act(() => result.current.setRangeParts({ ...result.current.rangeParts, toTime: '02:00' }))
      act(() => { result.current.zoomTo(zoomed) })
      await answer(1)
      act(() => result.current.undoZoom())
      await answer(2)
      expect(result.current.pendingRangeParts).toBeNull()
      expect(result.current.draft.range).toEqual({ kind: 'fixed', from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T02:00:59.000Z' })
      expect(result.current.rangeParts.toTime).toBe('02:00')
    })

    it('誤った入力のまま拡大すると、入力を残して理由を出し、確定は止める', async () => {
      const { result } = await openFixedUtc()
      act(() => result.current.setRangeParts({ ...result.current.rangeParts, fromTime: '00:30', toTime: '00:10' }))
      act(() => { result.current.zoomTo(zoomed) })
      await answer(1)
      expect(result.current.rangeParts).toMatchObject({ fromTime: '00:30', toTime: '00:10' })
      expect(result.current.rangeInputError).toContain('前')
      expect(result.current.hasDraft).toBe(true)
      let changed = true
      act(() => { changed = result.current.commitDraft() })
      expect(changed).toBe(false)
    })

    it('「期間を広げる」では、入力中の期間も捨てる（下書きの期間の差分を捨てる操作、6.4）', async () => {
      const { result } = await openFixedUtc()
      act(() => result.current.setRangeParts({ ...result.current.rangeParts, toTime: '02:00' }))
      act(() => result.current.widen())
      await answer(1)
      expect(result.current.pendingRangeParts).toBeNull()
      expect(result.current.hasDraft).toBe(false)
    })

    it('押していない期間が誤っていれば、確定を止めて理由を出す', async () => {
      window.history.replaceState(null, '', '/#/timeline?from=2026-03-22T00:00:00.000Z&to=2026-03-22T01:00:00.000Z')
      localStorage.setItem('vea.displayTimeZone', 'UTC')
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => {
        result.current.setMinScore(40)
        // 終わりを始まりより前にする（順序の逆転）。
        result.current.setRangeParts({ ...result.current.rangeParts, fromTime: '00:30', toTime: '00:10' })
      })
      let changed = true
      act(() => { changed = result.current.commitDraft() })
      expect(changed).toBe(false)
      expect(result.current.rangeInputError).toContain('前')
      expect(result.current.draft).toEqual({ minScore: 40 })
      await act(async () => {
        await vi.advanceTimersByTimeAsync(200)
      })
      expect(harness.calls).toHaveLength(1)
    })

    it('もう絞っている対象を下書きに入れると、下書きは空のままで false を返す', async () => {
      window.history.replaceState(null, '', '/#/timeline?range=1h&entity=vm-a')
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      let drafted = true
      act(() => { drafted = result.current.draftEntity('vm-a') })
      expect(drafted).toBe(false)
      expect(result.current.hasDraft).toBe(false)
      act(() => { drafted = result.current.draftEntity('vm-b') })
      expect(drafted).toBe(true)
    })

    it('URL の取り込みでは下書きを捨てて知らせ、知らせは読み込みが終わっても残り、次のすぐ読み直す操作で消える', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.setMinScore(40))
      navigateTo('#/timeline?range=6h&entity=vm-z')
      await waitFor(() => expect(harness.calls).toHaveLength(2))
      expect(result.current.hasDraft).toBe(false)
      expect(result.current.draftDiscardedNotice).toBe('新しい条件で開いたため、読み込んでいなかった変更を捨てました。')
      await answer(1)
      expect(harness.calls[1].body).toMatchObject({ entity: 'vm-z', min_score: 1 })
      expect(result.current.draftDiscardedNotice).not.toBeNull()
      act(() => { result.current.zoomTo({ from: '2026-03-22T00:10:00.000Z', to: '2026-03-22T00:20:00.000Z' }) })
      expect(result.current.draftDiscardedNotice).toBeNull()
    })

    it.each([
      ['起点', (r: Ctl) => r.setAnchor('2026-03-22T00:15:00.000Z')],
      ['期間を広げる', (r: Ctl) => r.widen()],
      ['対象で絞る', (r: Ctl) => r.filterByEntity('vm-a')],
      ['更新', (r: Ctl) => r.refresh()],
      ['再集計', (r: Ctl) => r.reaggregate()],
      ['確定', (r: Ctl) => { r.setMinScore(30); r.commitDraft() }],
    ])('捨てた知らせは「%s」で消える', async (_name, operate) => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => { result.current.zoomTo({ from: '2026-03-22T00:10:00.000Z', to: '2026-03-22T00:20:00.000Z' }) })
      await answer(1)
      act(() => result.current.setMinScore(40))
      navigateTo('#/timeline?from=2026-03-22T00:10:00.000Z&to=2026-03-22T00:20:00.000Z&entity=vm-z')
      await answer(2)
      expect(result.current.draftDiscardedNotice).not.toBeNull()
      act(() => { operate(result.current) })
      expect(result.current.draftDiscardedNotice).toBeNull()
    })

    it('スナップショットを開いて捨てた知らせも、読み込みでは消えず次の操作で消える（URL の取り込みと同じ寿命）', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.setMinScore(40))
      act(() => result.current.applySnapshotConditions({ from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T00:30:00.000Z' }, VC_A))
      await answer(1)
      expect(result.current.draftDiscardedNotice).not.toBeNull()
      act(() => { result.current.zoomTo({ from: '2026-03-22T00:10:00.000Z', to: '2026-03-22T00:20:00.000Z' }) })
      expect(result.current.draftDiscardedNotice).toBeNull()
    })

    it('期間の入力欄に入力しただけ（「この期間にする」を押していない）でも、URL の取り込みで捨てたことを知らせる', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.setRangeParts({ ...result.current.rangeParts, fromTime: '00:05' }))
      expect(result.current.hasDraft).toBe(true)
      navigateTo('#/timeline?range=6h&entity=vm-z')
      await waitFor(() => expect(harness.calls).toHaveLength(2))
      expect(result.current.draftDiscardedNotice).not.toBeNull()
      expect(result.current.pendingRangeParts).toBeNull()
      expect(result.current.hasDraft).toBe(false)
    })

    it('誤った値の入力だけでも、スナップショットを開くと捨てたことを知らせる', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.setRangeParts({ fromDate: '', fromTime: '', toDate: '', toTime: '' }))
      expect(result.current.hasDraft).toBe(true)
      act(() => result.current.showSavedResult(
        { snapshotId: 'snap-1', note: 'メモ', savedAt: '2026-03-22T00:30:00.000Z', result: emptyViewResponse() },
        { from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T00:30:00.000Z' },
      ))
      expect(result.current.draftDiscardedNotice).not.toBeNull()
      expect(result.current.hasDraft).toBe(false)
    })

    it('対象の欄を元の名前に書き戻しただけなら、URL の取り込みで捨てた知らせを出さない（下書きありの判定と揃える）', async () => {
      window.history.replaceState(null, '', '/#/timeline?range=1h&entity=vm-a')
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.setEntityInput('vm-a'))
      expect(result.current.hasDraft).toBe(false)
      navigateTo('#/timeline?range=6h')
      await waitFor(() => expect(harness.calls).toHaveLength(2))
      expect(result.current.draftDiscardedNotice).toBeNull()
    })

    it('捨てた知らせは、閉じるか次に下書きを書くと消える', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.setMinScore(40))
      navigateTo('#/timeline?range=6h&entity=vm-z')
      await waitFor(() => expect(result.current.draftDiscardedNotice).not.toBeNull())
      act(() => result.current.dismissDraftDiscarded())
      expect(result.current.draftDiscardedNotice).toBeNull()
      act(() => result.current.setMinScore(30))
      navigateTo('#/timeline?range=24h')
      await waitFor(() => expect(result.current.draftDiscardedNotice).not.toBeNull())
      act(() => result.current.setMinScore(20))
      expect(result.current.draftDiscardedNotice).toBeNull()
    })

    it('下書きが無いときの URL の取り込みでは、捨てた知らせを出さない', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      navigateTo('#/timeline?range=6h')
      await answer(1)
      expect(result.current.draftDiscardedNotice).toBeNull()
    })

    it('スナップショットを開くと下書きを捨てる', async () => {
      const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
      await answer(0)
      act(() => result.current.setMinScore(40))
      act(() => result.current.showSavedResult(
        { snapshotId: 'snap-1', note: 'メモ', savedAt: '2026-03-22T00:30:00.000Z', result: emptyViewResponse() },
        { from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T00:30:00.000Z' },
      ))
      expect(result.current.hasDraft).toBe(false)
      expect(result.current.draftDiscardedNotice).not.toBeNull()
    })

    it('保存結果の表示から外れる直前に onLeaveSaved を呼ぶ（確定と再集計のどちらでも）。通常の表示では呼ばない', async () => {
      const onLeaveSaved = vi.fn()
      const { result } = renderHook(() => useTimelineViewController(onError, { onLeaveSaved }), { wrapper })
      await answer(0)
      const saved = { snapshotId: 'snap-1', note: 'メモ', savedAt: '2026-03-22T00:30:00.000Z', result: emptyViewResponse() }
      const request = { from: '2026-03-22T00:00:00.000Z', to: '2026-03-22T00:30:00.000Z' }
      act(() => { result.current.setMinScore(40); result.current.commitDraft() })
      await answer(1)
      expect(onLeaveSaved).not.toHaveBeenCalled()
      act(() => result.current.showSavedResult(saved, request))
      act(() => result.current.reaggregate())
      expect(onLeaveSaved).toHaveBeenCalledTimes(1)
      await answer(2)
      act(() => result.current.showSavedResult(saved, request))
      act(() => { result.current.setMinScore(30); result.current.commitDraft() })
      expect(onLeaveSaved).toHaveBeenCalledTimes(2)
    })
  })

  it('期間を広げる: 直近は 1 → 6 → 24 時間と進み、24 時間を超えるときだけ固定の期間になる', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    act(() => result.current.widen())
    expect(result.current.conditions.range).toEqual({ mode: 'rolling', durationMs: 6 * 3_600_000 })
    await answer(1)
    act(() => result.current.widen())
    expect(result.current.conditions.range).toEqual({ mode: 'rolling', durationMs: 24 * 3_600_000 })
    await answer(2)
    act(() => result.current.widen())
    expect(result.current.conditions.range.mode).toBe('fixed')
  })

  it('期間を前へ広げる（症状の案内）: 終わりを保って始まりだけを広げ、上限の 90 日に達したら広げられない', async () => {
    const { result } = renderHook(() => useTimelineViewController(onError), { wrapper })
    await answer(0)
    act(() => { result.current.setFixedRange({ from: '2026-03-21T10:00:00.000Z', to: '2026-03-21T11:00:00.000Z' }); result.current.commitDraft() })
    await answer(1)
    expect(result.current.canWidenBackward).toBe(true)
    act(() => result.current.widenBackward())
    expect(result.current.conditions.range).toEqual({ mode: 'fixed', from: '2026-03-21T09:00:00.000Z', to: '2026-03-21T11:00:00.000Z' })
    await answer(2)
    act(() => { result.current.setFixedRange({ from: '2025-12-21T11:00:00.000Z', to: '2026-03-21T11:00:00.000Z' }); result.current.commitDraft() })
    await answer(3)
    expect(result.current.canWidenBackward).toBe(false)
  })
})
