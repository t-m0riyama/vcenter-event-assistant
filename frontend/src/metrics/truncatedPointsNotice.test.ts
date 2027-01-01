import { describe, expect, it } from 'vitest'
import { truncatedPointsNotice } from './truncatedPointsNotice'

const NEWER = '点が多いため、新しい側を表示していません。'
const VC = 'vc-1'

describe('truncatedPointsNotice', () => {
  it.each([
    ['ホスト・vCenter はすべて', 'host.cpu.usage_pct', '', '', '期間を短くするか、vCenter と対象を 1 つに絞ってください。'],
    ['VM・vCenter を選択中', 'vm.cpu.ready_pct', VC, '', '期間を短くするか、対象を 1 つに絞ってください。'],
    ['ホスト・対象を選択中', 'host.cpu.usage_pct', VC, 'host-1', '期間を短くしてください。'],
    ['データストア・vCenter はすべて', 'datastore.space.used_bytes', '', '', '期間を短くしてください。vCenter を 1 つに絞ると減ることもあります。'],
    ['データストア・vCenter を選択中', 'datastore.space.used_bytes', VC, '', '期間を短くしてください。'],
    ['プラグインの指標・vCenter を選択中', 'plugin.custom.value', VC, '', '期間を短くしてください。'],
  ])('期間を指定しているとき、できることだけを勧める: %s', (_, metricKey, vcenterId, entityMoid, advice) => {
    expect(truncatedPointsNotice({ ranged: true, metricKey, vcenterId, entityMoid })).toBe(NEWER + advice)
  })

  it.each(['host.cpu.usage_pct', 'datastore.space.used_bytes'])('期間を指定していないときは、期間の指定だけを勧める: %s', (metricKey) => {
    expect(truncatedPointsNotice({ ranged: false, metricKey, vcenterId: '', entityMoid: '' }))
      .toBe('点が多いため、新しい側を表示していません。期間を指定してください。')
  })
})
