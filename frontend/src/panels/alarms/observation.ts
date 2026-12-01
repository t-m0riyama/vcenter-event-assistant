import { z } from 'zod'

/** アラームと実行中のタスクで共通の、vCenter ごとの取得状態。 */
export const observationStatusSchema = z.enum(['disabled', 'pending', 'failed', 'stale', 'ready'])
export type ObservationStatus = z.infer<typeof observationStatusSchema>

export const observationLabels: Record<ObservationStatus, string> = {
  disabled: '無効', pending: '初回取得待ち', failed: '取得失敗', stale: '古い情報', ready: '正常',
}

/** 取得に失敗した、または古くなった vCenter の一覧は、最後に成功したときの前回値になる。 */
export const isPreviousStatus = (status: ObservationStatus | undefined) => status === 'stale' || status === 'failed'
