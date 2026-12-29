import { describe, expect, it } from 'vitest'

import { incidentTimelineViewResponseSchema, type IncidentTimelineViewResponse } from '../../api/schemas'
import { VIEW_RESPONSE_EXAMPLE } from '../../test/timelineViewFixtures'
import { autoRefreshNoticeText, describeBackgroundUpdate } from './autoRefresh'

const base = incidentTimelineViewResponseSchema.parse(VIEW_RESPONSE_EXAMPLE)

function view(overrides: Partial<IncidentTimelineViewResponse> = {}): IncidentTimelineViewResponse {
  return { ...base, ...overrides }
}

const row = (id: string, timestamp: string, extra: Record<string, unknown> = {}) => ({
  ...base.items[1], id, timestamp_utc: timestamp, ...extra,
})

describe('describeBackgroundUpdate', () => {
  it('前の一覧に無く、前の期間の終わりより後に始まる行を数える', () => {
    const next = view({
      from_utc: '2026-03-22T00:05:00Z',
      to_utc: '2026-03-22T01:05:00Z',
      items: [...base.items, row('alert:9', '2026-03-22T01:02:00Z'), row('event:10', '2026-03-22T01:04:00')],
    })
    expect(describeBackgroundUpdate(base, next)).toEqual({ kind: 'count', count: 2 })
  })

  it('期間がずれて ID が替わっただけの行（前の期間の内側に始まる行）は数えない', () => {
    // まとめた行は先頭の出来事の ID を使うので、先頭が期間から外れると ID が替わる。
    const next = view({
      from_utc: '2026-03-22T00:11:00Z',
      to_utc: '2026-03-22T01:11:00Z',
      items: [{ ...base.items[0], id: 'event:13', timestamp_utc: '2026-03-22T00:11:00Z' }, base.items[1]],
    })
    expect(describeBackgroundUpdate(base, next)).toEqual({ kind: 'none' })
  })

  it('同じ一覧なら知らせない', () => {
    expect(describeBackgroundUpdate(base, view())).toEqual({ kind: 'none' })
  })

  it('どちらかの一覧が一部だけのとき（truncated・構成変更の上限）は、件数を数えずに変化だけを知らせる', () => {
    const added = [...base.items, row('alert:9', '2026-03-22T01:02:00Z')]
    expect(describeBackgroundUpdate(base, view({ truncated: true, items: added, total_items: 900 })))
      .toEqual({ kind: 'uncounted' })
    expect(describeBackgroundUpdate(view({ truncated: true }), view({ items: added })))
      .toEqual({ kind: 'uncounted' })
    expect(describeBackgroundUpdate(base, view({ config_change_items_truncated: true, items: added })))
      .toEqual({ kind: 'uncounted' })
    // 一部だけでも、何も変わっていなければ知らせない。
    expect(describeBackgroundUpdate(view({ truncated: true }), view({ truncated: true }))).toEqual({ kind: 'none' })
  })
})

describe('describeBackgroundUpdate の重なる期間での比較（レビューの指摘）', () => {
  const shifted = { from_utc: '2026-03-22T00:05:00Z', to_utc: '2026-03-22T01:05:00Z' }

  it('まとめた行に続いた出来事（同じ ID で count が増え、end_utc が前の終わりを越える）を増分で数える', () => {
    const grown = { ...base.items[1], count: 3, end_utc: '2026-03-22T01:03:00Z' }
    const next = view({ ...shifted, items: [base.items[0], grown] })
    expect(describeBackgroundUpdate(base, next)).toEqual({ kind: 'count', count: 2 })
  })

  it('発生は前の終わりより前でも、後から収集された新しい ID の行を数える', () => {
    const late = row('event:30', '2026-03-22T00:59:00Z', { title: '遅れて届いたイベント' })
    const next = view({ ...shifted, items: [...base.items, late], total_items: 3 })
    expect(describeBackgroundUpdate(base, next)).toEqual({ kind: 'count', count: 1 })
  })

  it('窓がずれて先頭の行が外れただけなら知らせない', () => {
    const next = view({ from_utc: '2026-03-22T00:15:00Z', to_utc: '2026-03-22T01:15:00Z', items: [base.items[1]], total_items: 1 })
    expect(describeBackgroundUpdate(base, next)).toEqual({ kind: 'none' })
  })

  it('窓がずれてまとめた行の先頭が替わり、そのうえ続きが増えたときは、件数なしで知らせる', () => {
    const next = view({
      from_utc: '2026-03-22T00:11:00Z',
      to_utc: '2026-03-22T01:11:00Z',
      items: [{ ...base.items[0], id: 'event:13', timestamp_utc: '2026-03-22T00:11:00Z', end_utc: '2026-03-22T01:08:00Z' }, base.items[1]],
    })
    expect(describeBackgroundUpdate(base, next)).toEqual({ kind: 'uncounted' })
  })

  it('同じ名前の別の対象（moid が違う）の新しい行は、先頭が替わっただけの行と取り違えずに数える', () => {
    // 前の一覧: vm-1 の区間が 00:00〜00:30。窓が 00:05 に進み、同じ名前の vm-2 の区間 00:20〜00:25 が後から収集された。
    const old = row('metric:1', '2026-03-22T00:00:00Z', {
      end_utc: '2026-03-22T00:30:00Z', entity_name: 'same-name', ref: { ...base.items[1].ref, entity_moid: 'vm-1' },
    })
    const previous = view({ from_utc: '2026-03-22T00:00:00Z', to_utc: '2026-03-22T01:00:00Z', items: [old], total_items: 1 })
    const added = row('metric:2', '2026-03-22T00:20:00Z', {
      end_utc: '2026-03-22T00:25:00Z', entity_name: 'same-name', ref: { ...base.items[1].ref, entity_moid: 'vm-2' },
    })
    const next = view({
      from_utc: '2026-03-22T00:05:00Z', to_utc: '2026-03-22T01:05:00Z',
      items: [{ ...old, id: 'metric:1b', timestamp_utc: '2026-03-22T00:05:00Z' }, added], total_items: 2,
    })
    // 新しい行として知らせる（取り違えたら none になる）。窓の始まりをまたぐ行があるので、件数は付けない。
    expect(describeBackgroundUpdate(previous, next)).toEqual({ kind: 'uncounted' })
  })

  it('メトリクスの区間は、古いピークが窓から外れてレベルが変わっても、先頭が替わっただけと見分ける', () => {
    // レベルは窓の中のピークから決まる。00:00〜00:30 の error の区間が、窓が 00:05 に進んで warning になっても新しい出来事ではない。
    const old = row('metric:1', '2026-03-22T00:00:00Z', { kind: 'metric', level: 'error', end_utc: '2026-03-22T00:30:00Z' })
    const previous = view({ from_utc: '2026-03-22T00:00:00Z', to_utc: '2026-03-22T01:00:00Z', items: [old], total_items: 1 })
    const next = view({
      from_utc: '2026-03-22T00:05:00Z', to_utc: '2026-03-22T01:05:00Z',
      items: [{ ...old, id: 'metric:2', level: 'warning', timestamp_utc: '2026-03-22T00:05:00Z' }], total_items: 1,
    })
    expect(describeBackgroundUpdate(previous, next)).toEqual({ kind: 'none' })
    // イベントの行は、レベルが違えば別のまとまりのまま（まとめる単位にレベルが入る）。
    const event = row('event:1', '2026-03-22T00:00:00Z', { kind: 'event', level: 'error', end_utc: '2026-03-22T00:30:00Z' })
    const before = view({ from_utc: '2026-03-22T00:00:00Z', to_utc: '2026-03-22T01:00:00Z', items: [event], total_items: 1 })
    const after = view({
      from_utc: '2026-03-22T00:05:00Z', to_utc: '2026-03-22T01:05:00Z',
      items: [{ ...event, id: 'event:2', level: 'warning', timestamp_utc: '2026-03-22T00:05:00Z' }], total_items: 1,
    })
    expect(describeBackgroundUpdate(before, after)).toEqual({ kind: 'uncounted' })
  })

  it('まとめた行が、遅れて届いた行で 2 つに割れたときは、割れた後ろの行を新しい出来事と数えない', () => {
    // サーバーは隣り合う行だけをまとめる。A–A が、あいだに B が届いて A–B–A になると、後ろの A は新しい ID の行になる。
    const merged = row('event:1', '2026-03-22T00:10:00Z', { count: 2, end_utc: '2026-03-22T00:30:00Z' })
    const previous = view({ from_utc: '2026-03-22T00:00:00Z', to_utc: '2026-03-22T01:00:00Z', items: [merged], total_items: 1 })
    const next = view({
      from_utc: '2026-03-22T00:05:00Z', to_utc: '2026-03-22T01:05:00Z',
      items: [
        { ...merged, count: 1, end_utc: null },
        row('event:9', '2026-03-22T00:20:00Z', { title: '遅れて届いた別の出来事' }),
        row('event:2', '2026-03-22T00:30:00Z'),
      ],
      total_items: 3,
    })
    // 届いたのは 1 件。出来事の総数の差で数えるので、割れても 2 件とは言わない。
    expect(describeBackgroundUpdate(previous, next)).toEqual({ kind: 'count', count: 1 })
  })

  it('遅れて届いた行が、離れていた 2 つの行を 1 つにつないだときは、届いた件数だけを数える', () => {
    // サーバーは 5 分までの間隔をまとめる。00:50 と 00:58 の行が、00:54 の行でつながって count 3 の 1 行になる。
    const first = row('event:1', '2026-03-22T00:50:00Z')
    const second = row('event:2', '2026-03-22T00:58:00Z')
    const previous = view({ from_utc: '2026-03-22T00:00:00Z', to_utc: '2026-03-22T01:00:00Z', items: [first, second], total_items: 2 })
    const next = view({
      from_utc: '2026-03-22T00:05:00Z', to_utc: '2026-03-22T01:05:00Z',
      items: [{ ...first, count: 3, end_utc: '2026-03-22T00:58:00Z' }], total_items: 1,
    })
    expect(describeBackgroundUpdate(previous, next)).toEqual({ kind: 'count', count: 1 })
  })

  it('取り込みを省いた種類がある結果どうしは、省いた行が戻っただけのことがあるので件数を付けない', () => {
    const omitted = [{ source: 'log', reason: 'limit' }] as unknown as IncidentTimelineViewResponse['omitted_sources']
    const previous = view({ from_utc: '2026-03-22T00:00:00Z', to_utc: '2026-03-22T01:00:00Z', items: [], total_items: 0, omitted_sources: omitted })
    const next = view({
      from_utc: '2026-03-22T00:05:00Z', to_utc: '2026-03-22T01:05:00Z',
      items: [row('log:1', '2026-03-22T00:30:00Z')], total_items: 1,
    })
    // 前の終わりより前の行は、前は省かれていただけかもしれないので、新しい出来事としない。
    expect(describeBackgroundUpdate(previous, next)).toEqual({ kind: 'none' })
    const later = view({
      from_utc: '2026-03-22T00:05:00Z', to_utc: '2026-03-22T01:05:00Z',
      items: [row('log:1', '2026-03-22T00:30:00Z'), row('log:2', '2026-03-22T01:02:00Z')], total_items: 2,
    })
    expect(describeBackgroundUpdate(previous, later)).toEqual({ kind: 'uncounted' })
  })

  it('一部だけのときも、窓がずれて古い行が外れ件数が減っただけなら知らせない', () => {
    const previous = view({ truncated: true, total_items: 900 })
    const next = view({ ...shifted, truncated: true, total_items: 880, items: [base.items[1]] })
    expect(describeBackgroundUpdate(previous, next)).toEqual({ kind: 'none' })
    // 同じ ID の続きが増えたときは、一部だけなので件数なしで知らせる。
    const grown = view({ ...shifted, truncated: true, total_items: 900, items: [base.items[0], { ...base.items[1], count: 2, end_utc: '2026-03-22T01:02:00Z' }] })
    expect(describeBackgroundUpdate(previous, grown)).toEqual({ kind: 'uncounted' })
  })
})

describe('describeBackgroundUpdate のログの行（Issue #569）', () => {
  // 窓がずれて、まとめた行の先頭が log:1 から log:2 に替わる。前後で対象名と moid も変わる（ホストの対応を付けた）
  const window = { from_utc: '2026-03-22T00:05:00Z', to_utc: '2026-03-22T01:05:00Z' }
  const rows = (kind: 'log' | 'event', nextExtra: Record<string, unknown> = {}) => {
    const common = { kind, level: 'error', title: '10.0.0.5 vmkernel', end_utc: '2026-03-22T00:08:00Z' }
    return [
      view({ items: [row(`${kind}:1`, '2026-03-22T00:04:00Z', { ...common, count: 2, entity_name: '10.0.0.5', ref: {} })] }),
      view({
        ...window,
        items: [row(`${kind}:2`, '2026-03-22T00:06:00Z', {
          ...common, count: 1, entity_name: 'esx01', ref: { entity_moid: 'host-1' }, ...nextExtra,
        })],
      }),
    ] as const
  }

  it('ホストの対応を付けて対象名と moid が変わっただけなら知らせない', () => {
    expect(describeBackgroundUpdate(...rows('log'))).toEqual({ kind: 'none' })
  })

  it('表記か種類（題）・レベル・vCenter が違うログの行は、新しい出来事とする', () => {
    for (const extra of [{ title: '10.0.0.6 vmkernel' }, { title: '10.0.0.5 hostd' }, { level: 'warning' }, { vcenter_id: 'vc-other' }]) {
      expect(describeBackgroundUpdate(...rows('log', extra)).kind).not.toBe('none')
    }
  })

  it('ログでない行は、今と同じく対象名と moid でも見分ける', () => {
    expect(describeBackgroundUpdate(...rows('event')).kind).not.toBe('none')
  })
})

describe('autoRefreshNoticeText', () => {
  it('件数があれば件数を、数えられないときは件数なしの文にする', () => {
    expect(autoRefreshNoticeText({ kind: 'count', count: 3 })).toBe('新しい出来事が 3 件あります')
    expect(autoRefreshNoticeText({ kind: 'uncounted' })).toBe('新しい出来事があります')
    expect(autoRefreshNoticeText({ kind: 'none' })).toBeNull()
  })
})
