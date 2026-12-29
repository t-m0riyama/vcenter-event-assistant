import { describe, expect, it } from 'vitest'
import { chronologicalClues } from './clueTimeline'

describe('chronologicalClues', () => {
  it('最初の兆候と検知・構成変更の開始時刻を、UTC にそろえて古い順に並べる', () => {
    const result = chronologicalClues({
      first_signal: { title: 'パスの低下', timestamp_utc: '2026-12-03T02:08:00+09:00' },
      detected_patterns: [{ title: 'PDL', first_utc: '2026-12-02T17:10:00Z' }],
      config_changes: [
        { label: 'ホスト設定', first_utc: '2026-12-02T17:15:00Z' },
        { label: 'ポリシー変更', first_utc: '2026-12-02T14:40:00' },
      ],
    })
    expect(result.map(({ kind, title }) => [kind, title])).toEqual([
      ['change', 'ポリシー変更'],
      ['signal', 'パスの低下'],
      ['pattern', 'PDL'],
      ['change', 'ホスト設定'],
    ])
    expect(result[0].timeMs).toBe(Date.parse('2026-12-02T14:40:00Z'))
  })

  it('行の一覧があれば、まとまりを 1 件にし、共通の対象と台数を添える（Issue #573 の PR D）', () => {
    const result = chronologicalClues({
      detected_patterns: [
        { title: 'PDL', entity_name: 'esx-a', first_utc: '2026-12-02T17:10:00Z' },
        { title: 'PDL', entity_name: 'esx-b', first_utc: '2026-12-02T17:11:00Z' },
      ],
      detected_pattern_rows: [
        {
          kind: 'group',
          group: {
            title: 'PDL', first_utc: '2026-12-02T17:10:00Z', host_count: 2,
            scope: { kind: 'device', device_id: 'naa.1' },
          },
        },
        { kind: 'detection', detection: { title: '切断', entity_name: 'esx-c', first_utc: '2026-12-02T17:00:00Z' } },
      ],
    })
    expect(result.map(({ title, target }) => [title, target])).toEqual([
      ['切断', 'esx-c'],
      ['PDL', 'デバイス naa.1 のホスト 2 台'],
    ])
  })

  it('同時刻は最初の兆候・障害パターン・構成変更の順で、同じ種類では応答順を保つ', () => {
    const at = '2026-12-02T17:08:00Z'
    expect(chronologicalClues({
      first_signal: { title: '最初', timestamp_utc: at },
      detected_patterns: [{ title: '障害 B', first_utc: at }, { title: '障害 A', first_utc: at }],
      config_changes: [{ label: '変更', first_utc: '2026-12-03T02:08:00+09:00' }],
    }).map(({ title }) => title)).toEqual(['最初', '障害 B', '障害 A', '変更'])
  })

  it('時刻がない、または解釈できない項目も残し、応答順で末尾に並べる', () => {
    const result = chronologicalClues({
      first_signal: { title: '時刻がない兆候' },
      detected_patterns: [
        { title: '時刻が空の障害', first_utc: '' },
        { title: '時刻がある障害', first_utc: '2026-12-02T14:40:00Z' },
      ],
      config_changes: [{ label: '時刻が不正な変更', first_utc: 'unknown' }],
    })
    expect(result.map(({ title }) => title)).toEqual([
      '時刻がある障害', '時刻がない兆候', '時刻が空の障害', '時刻が不正な変更',
    ])
    expect(result.slice(1).map(({ timeMs }) => timeMs)).toEqual([null, null, null])
  })

  it('対象の手掛かりがなければ空の配列を返す', () => {
    expect(chronologicalClues({ first_signal: null, detected_patterns: [], config_changes: null })).toEqual([])
  })
  it('最初の兆候が関連する対象としての一致なら、印を付ける（Issue #572）', () => {
    const related = chronologicalClues({
      first_signal: { title: 'VM の電源断', entity_name: 'vm-1', timestamp_utc: '2026-10-03T01:00:00Z', entity_match: 'related' },
    })
    expect(related).toEqual([expect.objectContaining({ kind: 'signal', related: true })])
    const primary = chronologicalClues({
      first_signal: { title: 'ホストの切断', entity_name: 'esx01', timestamp_utc: '2026-10-03T01:00:00Z', entity_match: 'primary' },
    })
    expect(primary[0]).not.toHaveProperty('related')
  })

  it.each([
    ['対象名と表記が同じ', 'esx01.example.com', { log_host: 'esx01.example.com', log_kind: 'vmkernel' }, null],
    ['項目の無い保存済みの結果', 'esx01.example.com', {}, null],
    ['対象名が表記の先頭と同じ', 'esx01', { log_host: 'esx01.example.com', log_kind: 'vmkernel' }, 'esx01'],
  ])('最初の兆候がログの行なら、題に入っている対象名を重ねない: %s（Issue #569）', (_, name, ref, target) => {
    const [signal] = chronologicalClues({
      first_signal: { kind: 'log', title: 'esx01.example.com vmkernel', entity_name: name, timestamp_utc: '2026-10-03T01:00:00Z', ref },
    })
    expect(signal).toMatchObject({ title: 'esx01.example.com vmkernel', target })
  })
})
