/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { emptyViewResponse, installTimelineFetchMock, jsonResponse } from '../../test/timelineViewFixtures'
import { ThemeProvider } from '../../theme/ThemeProvider'
import { findSymptom, symptomTimelineHash } from './symptoms'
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
    expect(within(guide).getAllByRole('listitem').map((li) => li.textContent)).toEqual(findSymptom('vm-slow')!.checks)
    expect(await screen.findByRole('tab', { name: /^初出と平常比較/ })).toHaveAttribute('aria-selected', 'true')
    // 案内があるあいだ、要約の行の入口は出さない（案内の中に「選び直す」入口がある）
    expect(document.querySelector('.timeline-lead')!.querySelector('button.timeline-lead__symptom')).toBeNull()
  })

  it('「案内を閉じる」で案内と URL の症状を外し、読み直さない', async () => {
    window.history.replaceState(null, '', `/${symptomTimelineHash(findSymptom('host-down')!, null)}`)
    show()
    await answer(0)
    fireEvent.click(within(screen.getByRole('region', { name: '症状の案内' })).getByRole('button', { name: '案内を閉じる' }))
    expect(screen.queryByRole('region', { name: '症状の案内' })).toBeNull()
    await waitFor(() => expect(window.location.hash).not.toContain('symptom'))
    expect(window.location.hash).toContain('range=24h')
    expect(harness.calls).toHaveLength(1)
  })
})
