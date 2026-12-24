/**
 * @vitest-environment happy-dom
 */
import { fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AUTH_DISABLED_ME, AuthContext } from '../../auth/authContext'
import { ExplainInChatContext } from '../../components/explainInChatContext'
import { TimeZoneContext } from '../../datetime/timeZoneContext'
import type { ChatHandoff } from '../../hooks/chatHandoff'
import { INCIDENT_DETAIL, INCIDENT_TITLE } from '../../test/incidentFixtures'
import { IncidentDetails } from './IncidentDetails'

function renderDetails(open: ((h: ChatHandoff) => void) | null, incident = INCIDENT_DETAIL) {
  return render(
    <AuthContext.Provider value={{ me: { ...AUTH_DISABLED_ME, role: 'operator' }, hasRole: () => true, logout: vi.fn(), refresh: vi.fn() }}>
      <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
        <ExplainInChatContext.Provider value={open}>
          <IncidentDetails
            incident={incident}
            active
            canRunDiagnostics={false}
            onDiagnosticDialog={vi.fn()}
            onChange={vi.fn()} onRefresh={vi.fn()}
            onDeleted={vi.fn()}
            onMissing={vi.fn()}
            onOpenSnapshot={vi.fn()}
          />
        </ExplainInChatContext.Provider>
      </TimeZoneContext.Provider>
    </AuthContext.Provider>,
  )
}

function linkedEvent(): HTMLElement {
  return screen.getByText('HostConnectionLostEvent', { selector: 'strong' }).closest('li')!
}

describe('インシデントの詳細の「この出来事を説明させる」（Issue #557）', () => {
  // 詳細の中の部品（診断など）が読む一覧は、このテストでは空にする
  beforeEach(() => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('[]', { headers: { 'Content-Type': 'application/json' } }))))
  })
  afterEach(() => vi.unstubAllGlobals())

  it('紐付いたイベントの種別・対象・時刻の前後 30 分だけを渡し、件名・要約・メモ・担当者・運用メモ・メッセージは入れない', () => {
    const open = vi.fn()
    renderDetails(open)
    fireEvent.click(within(linkedEvent()).getByRole('button', { name: /^HostConnectionLostEvent・demo-esxi（.+）をチャットで説明させる$/ }))
    const handoff = open.mock.calls[0][0] as ChatHandoff
    expect(handoff).toMatchObject({
      from: '2026-03-21T23:40:00.123Z', to: '2026-03-22T00:40:00.123Z', vcenterId: INCIDENT_DETAIL.events[0].vcenter_id, origin: 'explain',
    })
    expect(handoff.draft).toContain('- 種別: HostConnectionLostEvent')
    expect(handoff.draft).toContain('- 対象: demo-esxi')
    for (const text of [INCIDENT_TITLE, INCIDENT_DETAIL.summary, '再発の有無を確認', '担当者', 'vCenter を確認', '接続を失いました']) {
      expect(handoff.draft).not.toContain(text)
    }
  })

  it('対象の名前が無いイベントは、moid を下書きに入れず対象の行を省く', () => {
    const open = vi.fn()
    const event = { ...INCIDENT_DETAIL.events[0], entity_name: null, entity_moid: 'host-99' }
    render(
      <AuthContext.Provider value={{ me: { ...AUTH_DISABLED_ME, role: 'operator' }, hasRole: () => true, logout: vi.fn(), refresh: vi.fn() }}>
        <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
          <ExplainInChatContext.Provider value={open}>
            <IncidentDetails
              incident={{ ...INCIDENT_DETAIL, events: [event] }}
              active
              canRunDiagnostics={false}
              onDiagnosticDialog={vi.fn()}
              onChange={vi.fn()} onRefresh={vi.fn()}
              onDeleted={vi.fn()}
              onMissing={vi.fn()}
              onOpenSnapshot={vi.fn()}
            />
          </ExplainInChatContext.Provider>
        </TimeZoneContext.Provider>
      </AuthContext.Provider>,
    )
    fireEvent.click(within(linkedEvent()).getByRole('button', { name: /^HostConnectionLostEvent（.+）をチャットで説明させる$/ }))
    const handoff = open.mock.calls[0][0] as ChatHandoff
    expect(handoff.draft).not.toContain('host-99')
    expect(handoff.draft).not.toContain('- 対象:')
  })

  it.each([
    ['登録の上限のときの下書き', 'MARK-i1.example.local', 'draftWithoutEntity'],
    ['サーバーが断る名前のときの下書き', 'MARK-i1__LM_ENTITY_001__', 'draft'],
  ] as const)('対象の名前を入れられないとき、%sのどの欄にも名前が残らない', (_label, name, key) => {
    const open = vi.fn()
    const event = { ...INCIDENT_DETAIL.events[0], entity_name: name, message: `${name} の接続を失いました` }
    render(
      <AuthContext.Provider value={{ me: { ...AUTH_DISABLED_ME, role: 'operator' }, hasRole: () => true, logout: vi.fn(), refresh: vi.fn() }}>
        <TimeZoneContext.Provider value={{ timeZone: 'UTC', setTimeZone: vi.fn() }}>
          <ExplainInChatContext.Provider value={open}>
            <IncidentDetails
              incident={{ ...INCIDENT_DETAIL, events: [event] }}
              active
              canRunDiagnostics={false}
              onDiagnosticDialog={vi.fn()}
              onChange={vi.fn()} onRefresh={vi.fn()}
              onDeleted={vi.fn()}
              onMissing={vi.fn()}
              onOpenSnapshot={vi.fn()}
            />
          </ExplainInChatContext.Provider>
        </TimeZoneContext.Provider>
      </AuthContext.Provider>,
    )
    fireEvent.click(within(linkedEvent()).getByRole('button', { name: /をチャットで説明させる$/ }))
    const handoff = open.mock.calls[0][0] as ChatHandoff
    expect(handoff[key]).toBeDefined()
    expect(handoff[key]).not.toContain('MARK-i1')
  })

  it('紐付けた通知・ログ・スナップショットには出さない', () => {
    renderDetails(vi.fn())
    expect(screen.getAllByRole('button', { name: /チャットで説明させる/ })).toHaveLength(INCIDENT_DETAIL.events.length)
  })

  it('チャットを使えない利用者には出さない', () => {
    renderDetails(null)
    expect(within(linkedEvent()).getByText('前後 30 分のタイムライン')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /チャットで説明させる/ })).toBeNull()
  })
})

it('moid の無い通知の表記はタイムラインの絞り込みに使わず、moid のある通知は対象で絞る（Issue #576 の PR B1b）', () => {
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve(new Response('[]', { headers: { 'Content-Type': 'application/json' } }))))
  try {
    const alert = { ...INCIDENT_DETAIL.alerts[0], source_exists: true, vcenter_id: INCIDENT_DETAIL.events[0].vcenter_id }
    renderDetails(null, { ...INCIDENT_DETAIL, alerts: [
      { ...alert, id: 1, rule_name: '期限', rule_type: 'entity_state', entity_name: 'vc01 の証明書' },
      { ...alert, id: 2, rule_name: '切断', rule_type: 'event_score', entity_name: 'esx01', entity_moid: 'host-1' },
    ] })
    const params = (rule: string) => {
      const row = screen.getByText(rule, { selector: 'strong' }).closest('li')!
      return new URLSearchParams(within(row).getByRole('link', { name: '前後 30 分のタイムライン' }).getAttribute('href')!.split('?')[1])
    }
    expect([params('期限').get('vcenter_id'), params('期限').has('entity')]).toEqual([alert.vcenter_id, false])
    expect([params('切断').get('entity'), params('切断').get('entity_moid')]).toEqual(['esx01', 'host-1'])
  } finally {
    vi.unstubAllGlobals()
  }
})
