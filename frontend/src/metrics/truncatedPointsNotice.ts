import { metricTargetKind } from './metricTarget'

/** 知らせを作るのに使う、表示している点を取得したときの条件。 */
export type TruncatedPointsCondition = {
  /** 期間を指定して取得したか（指定すると 10,000 点、しないと 500 点まで。どちらも古い順）。 */
  readonly ranged: boolean
  readonly metricKey: string
  /** 空文字は「すべて」。 */
  readonly vcenterId: string
  readonly entityMoid: string
}

/**
 * 点の上限で一部の点が欠けたときの文（Issue #563）。今の条件でできることだけを勧める: 対象を絞れるのは VM と
 * ホストの指標だけで（`metricTargetKind`）、もう絞ってあるものは勧めない。
 */
export function truncatedPointsNotice({ ranged, metricKey, vcenterId, entityMoid }: TruncatedPointsCondition): string {
  if (!ranged) return '点が多いため、新しい側を表示していません。期間を指定してください。'
  const missing = '点が多いため、新しい側を表示していません。'
  if (metricTargetKind(metricKey)) {
    if (entityMoid) return `${missing}期間を短くしてください。`
    return `${missing}期間を短くするか、${vcenterId ? '対象' : 'vCenter と対象'}を 1 つに絞ってください。`
  }
  return `${missing}期間を短くしてください。${vcenterId ? '' : 'vCenter を 1 つに絞ると減ることもあります。'}`
}
