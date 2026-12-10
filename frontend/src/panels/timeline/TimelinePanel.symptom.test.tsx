/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { emptyViewResponse, installTimelineFetchMock, jsonResponse } from '../../test/timelineViewFixtures'
import { ThemeProvider } from '../../theme/ThemeProvider'
import { findSymptom, symptomTimelineHash, symptomView } from './symptoms'
import { TimelinePanel } from './TimelinePanel'

const VC = '11111111-1111-4111-8111-111111111111'

let harness: ReturnType<typeof installTimelineFetchMock>

function show(onNavigate = vi.fn()) {
  harness = installTimelineFetchMock({ vcenters: [{ id: VC, name: 'vc-main' }] })
  vi.stubGlobal('fetch', vi.fn(harness.fetchMock))
  render(
    <ThemeProvider>
      <TimeZoneProvider>
        <TimelinePanel onError={vi.fn()} onNavigate={onNavigate} />
      </TimeZoneProvider>
    </ThemeProvider>,
  )
  return onNavigate
}

async function answer(index: number) {
  await waitFor(() => expect(harness.calls.length).toBeGreaterThan(index))
  await act(async () => harness.calls[index].resolve(jsonResponse(emptyViewResponse())))
}

afterEach(() => {
  vi.unstubAllGlobals()
  window.history.replaceState(null, '', '/')
})

describe('タイムラインの症状の入口と案内（Issue #554）', () => {
  it('症状から開いていなければ、手掛かりの要約の行に入口を出し、選んだ症状の URL を onNavigate で開く', async () => {
    window.history.replaceState(null, '', '/#/timeline')
    const onNavigate = show()
    await answer(0)
    expect(screen.queryByRole('region', { name: '症状の案内' })).toBeNull()
    const lead = document.querySelector<HTMLElement>('.timeline-lead')!
    fireEvent.click(within(lead).getByRole('button', { name: '症状から調査を始める' }))
    const dialog = screen.getByRole('dialog', { name: '症状から調査を始める' })
    fireEvent.click(within(dialog).getByRole('radio', { name: 'ネットワークがつながらない' }))
    fireEvent.click(within(dialog).getByRole('button', { name: 'タイムラインを開く' }))
    expect(onNavigate).toHaveBeenCalledWith(symptomTimelineHash(findSymptom('network')!, null))
  })

  it('症状の URL で開くと、症状の条件で読み込み、案内と見るところを出し、症状の手掛かりのタブを開く', async () => {
    const target = { vcenterId: VC, moid: 'vm-42', name: 'db-01' }
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('vm-slow')!, target)}`)
    show()
    await answer(0)
    expect(harness.calls[0].body).toMatchObject({
      vcenter_id: VC, entity: 'db-01', entity_moid: 'vm-42', sources: ['event', 'alert', 'metric'],
    })
    const guide = screen.getByRole('region', { name: '症状の案内' })
    expect(guide).toHaveTextContent('症状「VM が遅い」から調査しています')
    expect(guide).toHaveTextContent('原因は判定していません')
    expect(within(within(guide).getByRole('list', { name: '見るところ' })).getAllByRole('listitem').map((li) => li.textContent))
      .toEqual(symptomView(findSymptom('vm-slow')!, 'VirtualMachine').checks.map((c) => c.label))
    // 対象を選んだときは、対象の詳細（状態の変化）へのリンクを出す
    expect(within(guide).getByRole('link', { name: '対象の詳細を開く（状態の変化）' }).getAttribute('href'))
      .toBe(`#/entity/${VC}/vm-42?range=6h`)
    expect(await screen.findByRole('tab', { name: /^初出と平常比較/ })).toHaveAttribute('aria-selected', 'true')
    // 案内があるあいだ、要約の行の入口は出さない（案内の中に「選び直す」入口がある）
    expect(document.querySelector('.timeline-lead')!.querySelector('button.timeline-lead__symptom')).toBeNull()
  })

  it('VM が遅いでホストを選ぶと、そのホストの負荷の高い VM の区画を見るところに出す', async () => {
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('vm-slow')!, { vcenterId: VC, moid: 'host-7', name: 'esx-1' })}`)
    show()
    await answer(0)
    const checks = within(screen.getByRole('region', { name: '症状の案内' })).getByRole('list', { name: '見るところ' })
    expect(checks).toHaveTextContent('負荷の高い VM（このホストの上位の VM）')
  })

  it('対象を選んでいなければ、対象で絞ったときだけの区画を見るところに出さず、詳細のリンクも出さない', async () => {
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('host-down')!, null)}`)
    show()
    await answer(0)
    const guide = screen.getByRole('region', { name: '症状の案内' })
    expect(within(guide).getByRole('list', { name: '見るところ' })).not.toHaveTextContent('絞った対象')
    expect(within(guide).queryByRole('link', { name: /対象の詳細/ })).toBeNull()
  })

  it('症状の対象の種類でない対象の URL では、合わないことを添え、対象なしの見るところを出す', async () => {
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('vm-slow')!, { vcenterId: VC, moid: 'datastore-3', name: 'ds-1' })}`)
    show()
    await answer(0)
    const guide = screen.getByRole('region', { name: '症状の案内' })
    expect(guide).toHaveTextContent('絞った対象（データストア）は、この症状で選べる対象（VM・ホスト）ではありません。見るところは、対象を選ばないときのものです。')
    expect(within(within(guide).getByRole('list', { name: '見るところ' })).getAllByRole('listitem').map((li) => li.textContent))
      .toEqual(symptomView(findSymptom('vm-slow')!, null).checks.map((c) => c.label))
  })

  it('「案内を閉じる」で案内と URL の症状を外し、読み直さない。フォーカスは要約の行の入口へ移す', async () => {
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('host-down')!, null)}`)
    show()
    await answer(0)
    fireEvent.click(within(screen.getByRole('region', { name: '症状の案内' })).getByRole('button', { name: '案内を閉じる' }))
    expect(screen.queryByRole('region', { name: '症状の案内' })).toBeNull()
    expect(document.activeElement).toBe(document.querySelector('.timeline-lead button.timeline-lead__symptom'))
    await waitFor(() => expect(window.location.hash).not.toContain('symptom'))
    expect(window.location.hash).toContain('range=24h')
    expect(harness.calls).toHaveLength(1)
  })
})
