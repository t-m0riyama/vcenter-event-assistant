import type { ComponentProps } from 'react'
import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import { timelineConfigChangeSchema } from '../../api/schemas/incidentTimelineView'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { ALARM_CLUES, ALARM_VCENTER } from '../../test/alarmCluesFixtures'
import { AlarmClueCards } from './AlarmClueCards'
import { clueRows } from './clueRows'

describe('AlarmClueCards', () => {
  const props: ComponentProps<typeof AlarmClueCards> = {
    clues: ALARM_CLUES,
    tab: 'detection',
    clueActions: { find: () => undefined, highlight: vi.fn() },
    timeZone: 'Asia/Tokyo',
    loadedPeriod: { from: '2026-03-21T23:00:00Z', to: '2026-03-22T01:00:00Z' },
    clueConditions: {
      min_score: 40,
      sources: ['event', 'metric'],
      metric_threshold_cpu_pct: 90,
      metric_threshold_memory_pct: 70.5,
    },
    onSetAnchor: vi.fn(),
  }

  it('利用者の時刻で対象と窓を示し、リンクを応答の期間と対象で組む', () => {
    render(<AlarmClueCards {...props} />)
    const occurrence = formatIsoInTimeZone(ALARM_CLUES.anchor_utc, 'Asia/Tokyo')
    expect(screen.getByRole('heading', { name: `対象: VM CPU usage（alarm-vm）の発生 ${occurrence} の 1 時間前〜30 分後` })).toBeVisible()
    const href = screen.getByRole('link', { name: 'この期間と対象でタイムラインを開く' }).getAttribute('href')!
    expect(href.split('?')[0]).toBe('#/timeline')
    expect(Object.fromEntries(new URLSearchParams(href.split('?')[1]))).toMatchObject({
      from: '2026-03-21T23:10:00Z',
      to: '2026-03-22T00:40:00Z',
      vcenter_id: ALARM_VCENTER,
      entity: 'alarm-vm',
      entity_moid: 'vm-clue',
      min_score: '40',
      sources: 'event,metric',
      cpu_threshold: '90',
      memory_threshold: '70.5',
    })
  })

  it('窓が現在で切れたときは、取得時の終了時刻を示す', () => {
    render(<AlarmClueCards {...props} clues={{ ...ALARM_CLUES, to_utc: '2026-03-22T00:21:00Z' }} />)
    expect(screen.getByRole('heading', { name: /発生 .+ の 1 時間前〜現在（取得時の 09:21）まで/ })).toBeVisible()
  })

  it('最初の兆候に一覧の行が当たれば起点ボタンの代わりに行へ移動できる', () => {
    const onSetAnchor = vi.fn()
    const highlight = vi.fn()
    const { rerender } = render(<AlarmClueCards {...props} onSetAnchor={onSetAnchor} />)
    expect(screen.queryByRole('button', { name: /^一覧の行へ移動/ })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'ここを起点にする' }))
    expect(onSetAnchor).toHaveBeenCalledWith('2026-03-21T23:45:00Z')
    const first = { ...ALARM_CLUES.first_signal!, entity_name: 'alarm-vm', vcenter_id: ALARM_VCENTER, ref: { event_type: 'VmGuestShutdownEvent' } }
    const merged = { ...first, id: 'event:90', timestamp_utc: '2026-03-21T23:44:00Z', end_utc: first.timestamp_utc }
    const match = clueRows({ kind: 'signal', data: first }, {
      items: [merged], from_utc: props.loadedPeriod.from, to_utc: props.loadedPeriod.to,
      truncated: false, config_change_items_truncated: false,
    })
    const link = { ...match, key: 'signal', kind: 'signal' as const, tab: 'detection' as const, name: '最初の兆候', description: first.title, rowDetail: first.title }
    rerender(<AlarmClueCards {...props}
      clues={{ ...ALARM_CLUES, first_signal: first }}
      onSetAnchor={onSetAnchor}
      clueActions={{ find: (clue) => clue === first ? link : undefined, highlight }}
    />)
    expect(screen.queryByRole('button', { name: 'ここを起点にする' })).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: /^一覧の行へ移動/ }))
    expect(highlight).toHaveBeenCalledWith(link, false)
    expect(link.primary).toEqual([merged])
  })

  it.each([
    ['前', { from: '2026-03-22T00:00:00Z', to: '2026-03-22T01:00:00Z' }],
    ['後', { from: '2026-03-21T22:00:00Z', to: '2026-03-21T23:30:00Z' }],
  ])('本体の期間の%sにある最初の兆候と構成変更に起点ボタンを出さず、窓へのリンクを案内する', (_, loadedPeriod) => {
    const change = timelineConfigChangeSchema.parse({
      kind: 'vm_reconfigure',
      label: 'VM の構成変更',
      first_utc: '2026-03-21T23:50:00Z',
      last_utc: '2026-03-21T23:50:00Z',
    })
    const clues = { ...ALARM_CLUES, config_changes: [change], config_changes_total: 1 }
    const { rerender } = render(<AlarmClueCards
      {...props}
      clues={clues}
      loadedPeriod={loadedPeriod}
    />)
    expect(screen.queryByRole('button', { name: /ここを起点にする/ })).toBeNull()
    expect(screen.getByText(/現在のタイムラインの期間外/)).toBeVisible()
    expect(screen.getByRole('link', { name: 'この期間と対象でタイムラインを開く' })).toBeVisible()

    rerender(<AlarmClueCards {...props} clues={clues} />)
    fireEvent.click(screen.getByRole('button', { name: /ここを起点にする（VM の構成変更/ }))
    expect(props.onSetAnchor).toHaveBeenCalledWith(change.last_utc)
  })

  it('構成変更が 0 件ならアラームの発生までに無かったと示す', () => {
    render(<AlarmClueCards {...props} clues={{ ...ALARM_CLUES, config_changes: [] }} />)
    expect(screen.getByText('発生までに構成変更はありません（判定済み）')).toBeVisible()
  })

  it('構成変更の未判定と、省略した手掛かりの種別を示す', () => {
    render(<AlarmClueCards {...props} clues={{ ...ALARM_CLUES, omitted_sources: [{ source: 'log', reason: 'limit' }] }} />)
    const changes = within(screen.getByRole('region', { name: '構成変更' }))
    expect(changes.getByText('判定していません')).toBeVisible()
    expect(screen.getByRole('note')).toHaveTextContent('ログの手掛かりを省きました。')
  })

  it('最初の兆候が関連する対象として一致したイベントなら、一覧の行と同じ「関連」の印を出す', () => {
    const { rerender } = render(<AlarmClueCards {...props}
      clues={{ ...ALARM_CLUES, first_signal: { ...ALARM_CLUES.first_signal!, entity_match: 'related' } }} />)
    const card = () => screen.getByRole('heading', { name: '最初の兆候' }).closest('[role="group"]') as HTMLElement
    expect(within(card()).getByText('関連')).toHaveClass('timeline-row__related-mark')
    expect(card()).toHaveTextContent(/関連（主な対象ではない）/)
    rerender(<AlarmClueCards {...props}
      clues={{ ...ALARM_CLUES, first_signal: { ...ALARM_CLUES.first_signal!, entity_match: 'primary' } }} />)
    expect(within(card()).queryByText('関連')).toBeNull()
  })

  it('最初の兆候がなければ判定済みと示し、アラームで扱わない検知と対象は未判定と示す', () => {
    render(<AlarmClueCards {...props} clues={{ ...ALARM_CLUES, first_signal: null }} />)
    expect(screen.getByText('取得できた範囲を判定しましたが、最初の兆候はありません。')).toBeVisible()
    expect(screen.getByText('障害パターンと影響の大きい対象は判定していません。')).toBeVisible()
  })

  it('初出と平常比較に初出イベントと件数を出し、初出ログと平常比較は未判定と示す', () => {
    render(<AlarmClueCards {...props} tab="comparison" />)
    expect(screen.getByRole('heading', { name: '初めて出たイベント種別' })).toBeVisible()
    expect(screen.getByRole('listitem')).toHaveTextContent('VmGuestShutdownEvent 1 件・最大スコア 75')
    expect(screen.getByText('初出ログと平常との比較は判定していません。')).toBeVisible()
    expect(screen.queryByRole('heading', { name: '最初の兆候' })).not.toBeInTheDocument()
  })

  it.each(['detection', 'comparison'] as const)('イベントを選んでいないアラームでは %s タブで未取得と表示する', (tab) => {
    render(<AlarmClueCards
      {...props}
      tab={tab}
      clueConditions={{ ...props.clueConditions, sources: ['metric'] }}
      clues={{ ...ALARM_CLUES, new_event_types: [] }}
    />)
    expect(screen.getByText('イベントは取得していません（調査条件の種別で選んでいません）。')).toBeVisible()
    expect(screen.queryByRole('heading', { name: '初めて出たイベント種別' })).not.toBeInTheDocument()
  })
})
