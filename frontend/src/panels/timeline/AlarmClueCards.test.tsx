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

  const NO_NAME = 'ログは取得していません（対象名も、使えるログのホストの対応も無いため）。ESXi ホストのアラームなら、管理者がログのホストの対応を付けると取得します。'
  const LINK_CHECK = 'ログは取得していません（対象名と同じ表記のログのホストの対応が、別のホストのものか、使えない状態のため）。管理者が対応を確かめ直してください。'
  const OLD = 'ログは取得していません（対象名がないため）。'

  it.each([
    ['対象名なし・none', '', 'none', NO_NAME],
    ['対象名あり・none', 'esx01', 'none', LINK_CHECK],
    ['対象名なし・linked', '', 'linked', null],
    ['対象名あり・linked', 'esx01', 'linked', null],
    ['対象名あり・name', 'esx01', 'name', null],
    ['対象名あり・all', 'esx01', 'all', null],
    ['対象名なし・null', '', null, OLD],
    ['対象名なし・項目なし', '', undefined, OLD],
    ['対象名あり・null', 'esx01', null, null],
    ['対象名あり・項目なし', 'esx01', undefined, null],
  ] as const)('ログを取得していない理由を、log_scope と対象名で書き分ける（%s。Issue #569）', (_label, entity_name, log_scope, note) => {
    const conditions = { ...props.clueConditions, sources: ['event', 'log'] } as typeof props.clueConditions
    render(<AlarmClueCards {...props} clueConditions={conditions} clues={{ ...ALARM_CLUES, entity_name, log_scope }} />)
    const shown = screen.queryAllByText(/^ログは取得していません/).map((element) => element.textContent)
    expect(shown).toEqual(note === null ? [] : [note])
  })

  it('ログを選んでいないアラームでは、none でもログの理由を書かない（Issue #569）', () => {
    const conditions = { ...props.clueConditions, sources: ['event'] } as typeof props.clueConditions
    render(<AlarmClueCards {...props} clueConditions={conditions} clues={{ ...ALARM_CLUES, log_scope: 'none' }} />)
    expect(screen.queryByText(/ログは取得していません/)).not.toBeInTheDocument()
  })

  describe('配下の対象（Issue #573 の PR E）', () => {
    const cluster = {
      ...ALARM_CLUES,
      alarm_name: 'Cluster HA',
      entity_moid: 'domain-c1',
      entity_name: 'cl01',
      entity_type: 'ClusterComputeResource',
      member_scope: 'cluster' as const,
      member_entity_types: 'hosts_and_vms' as const,
      member_events_total: 3,
      member_first_signal: {
        id: 'event:95',
        kind: 'event' as const,
        timestamp_utc: '2026-03-21T23:30:00Z',
        level: 'error' as const,
        title: 'esx.problem.storage.apd.start',
        entity_name: 'esx-02',
        entity_match: 'member' as const,
        count: 1,
      },
      new_event_types: [
        { event_type: 'esx.problem.storage.apd.start', count: 2, member_count: 2, max_score: 80, first_seen_utc: '2026-03-21T23:30:00Z' },
        { event_type: 'ClusterOwn', count: 3, member_count: 1, max_score: 70, first_seen_utc: '2026-03-21T23:40:00Z' },
      ],
    }

    it('クラスタは配下のホストと VM を含むと示し、配下で最初の兆候を別のカードに「配下」の印で出す', () => {
      render(<AlarmClueCards {...props} clues={cluster} />)
      expect(screen.getByText('配下のホストと VM のイベントを含みます。一覧の行はアラームの対象だけです。')).toBeVisible()
      expect(screen.getByRole('heading', { name: '最初の兆候' })).toBeVisible()
      const card = screen.getByRole('heading', { name: '配下で最初の兆候' }).closest('[role="group"]') as HTMLElement
      expect(card).toHaveTextContent('esx.problem.storage.apd.start')
      expect(within(card).getByText('配下')).toHaveClass('timeline-row__related-mark')
      expect(card).toHaveTextContent(/配下（アラームの対象の配下）/)
    })

    it('データセンターは配下のホストだけを含むと示し、配下に兆候が無ければ判定済みと示す', () => {
      render(<AlarmClueCards {...props}
        clues={{ ...cluster, member_scope: 'datacenter', member_entity_types: 'hosts', member_first_signal: null }} />)
      expect(screen.getByText(/^配下のホストのイベントを含みます。/)).toBeVisible()
      expect(screen.getByText('配下のイベントを判定しましたが、最初の兆候はありません。')).toBeVisible()
    })

    it('初出の種別に、配下だけの種別と配下の件数を示す', () => {
      render(<AlarmClueCards {...props} tab="comparison" clues={cluster} />)
      const [apd, own] = screen.getAllByRole('listitem')
      expect(apd).toHaveTextContent('配下のイベントだけ')
      expect(own).toHaveTextContent('うち配下 1 件')
      expect(own).not.toHaveTextContent('配下のイベントだけ')
    })

    it('配下を上限で切ったときは、件数が切り詰めた範囲のものと添える', () => {
      render(<AlarmClueCards {...props} tab="comparison"
        clues={{ ...cluster, member_events_truncated: true, member_events_total: 5000 }} />)
      expect(screen.getByText('配下のイベントが多いため（5000 件）、スコアの高いものだけを含めています。配下の最初の兆候と件数は、含めた範囲のものです。')).toBeVisible()
    })

    it('窓の中のイベントが多すぎて配下を含めなかったときは、そう示す', () => {
      render(<AlarmClueCards {...props}
        clues={{ ...cluster, member_events_truncated: true, member_events_total: null, member_omitted_reason: 'too_many_events', member_first_signal: null }} />)
      expect(screen.getByText('件数が多いため配下を含めていません。')).toBeVisible()
      expect(screen.queryByText(/^配下のホストと VM のイベントを含みます。/)).toBeNull()
      expect(screen.queryByRole('heading', { name: '配下で最初の兆候' })).toBeNull()
    })

    it('フォルダなどのアラームは配下を含めていないと示し、ホストと VM のアラームには何も出さない', () => {
      const { rerender } = render(<AlarmClueCards {...props}
        clues={{ ...ALARM_CLUES, entity_type: 'Folder', entity_moid: 'group-v1' }} />)
      expect(screen.getByText('配下を含めていません（クラスタとデータセンターのアラームだけが対象です）。')).toBeVisible()
      rerender(<AlarmClueCards {...props} />)
      expect(screen.queryByText(/配下/)).toBeNull()
    })

    it('配下の最初の兆候が期間外でも、アラームの対象で絞るリンクは案内せず、起点ボタンも出さない', () => {
      render(<AlarmClueCards {...props} clues={{
        ...cluster,
        member_first_signal: { ...cluster.member_first_signal, timestamp_utc: '2026-03-21T22:30:00Z' },
      }} />)
      const card = screen.getByRole('heading', { name: '配下で最初の兆候' }).closest('[role="group"]') as HTMLElement
      expect(within(card).queryByRole('button', { name: 'ここを起点にする' })).toBeNull()
      expect(screen.queryByText(/現在のタイムラインの期間外の出来事を調べるには/)).toBeNull()
    })

    it('期間外の案内は、アラームの対象の構成変更だけで決める', () => {
      const change = timelineConfigChangeSchema.parse({
        kind: 'host_config', label: 'ホストの設定の変更', vcenter_id: ALARM_VCENTER, entity_moid: 'host-2', entity_name: 'esx02',
        first_utc: '2026-03-21T22:30:00Z', last_utc: '2026-03-21T22:30:00Z', event_ids: [7],
      })
      const { rerender } = render(<AlarmClueCards {...props} clues={{ ...cluster, config_changes: [change] }} />)
      expect(screen.queryByText(/現在のタイムラインの期間外の出来事を調べるには/)).toBeNull()
      rerender(<AlarmClueCards {...props}
        clues={{ ...cluster, config_changes: [{ ...change, entity_moid: 'domain-c1', entity_name: 'cl01' }] }} />)
      expect(screen.getByText(/現在のタイムラインの期間外の出来事を調べるには/)).toBeVisible()
    })

    it('配下の構成変更を上限で切ったときは、配下の分だと示す', () => {
      render(<AlarmClueCards {...props} clues={{ ...cluster, config_changes: [], member_config_changes_truncated: true }} />)
      expect(screen.getByText('取得範囲の上限により、配下の古い構成変更は省きました。')).toBeVisible()
    })

    it('クラスタでも対象の ID が無いときは、対象を特定できないと示す', () => {
      render(<AlarmClueCards {...props} clues={{ ...ALARM_CLUES, entity_type: 'ClusterComputeResource', entity_moid: '' }} />)
      expect(screen.getByText('対象を特定できないため、配下を含めていません。')).toBeVisible()
    })
  })
})
