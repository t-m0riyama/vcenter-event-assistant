export type DeliveryStatus = 'pending' | 'retrying' | 'succeeded' | 'failed' | 'skipped'

/** 1 つの通知先への配送の結果（Issue #576）。 */
export interface AlertDelivery {
  channel: 'email' | 'webhook'
  /** 通知先の名前（メールは `email`）。 */
  destination: string
  status: DeliveryStatus
  /** 再送の期限を過ぎて打ち切った。偽の `failed` は、再送しない失敗。 */
  deadline_exceeded: boolean
  attempt_count: number
  next_attempt_at: string | null
  error_message: string | null
}

/** 通知履歴の行のうち、配送の結果の欄が読むもの。配送が 2 つ以上なら、`deliveries` のほかは全部のまとめ。 */
export interface DeliveryOutcome {
  delivery_status: DeliveryStatus
  /** 再送の期限を過ぎて打ち切った配送がある。 */
  deadline_exceeded?: boolean
  attempt_count: number | null
  next_attempt_at: string | null
  error_message: string | null
  /** 知らせなかった理由など。普通の通知ではキーが無い。 */
  notify_reason?: string | null
  /** 知らせなかった通知と、配送の表を足す前に終わった通知では空。 */
  deliveries?: AlertDelivery[]
}

/** Webhook にだけ伝えた変化か（普通の発火・回復ではない）。 */
export function isWebhookOnly(item: Pick<DeliveryOutcome, 'notify_reason'>): boolean {
  return item.notify_reason === 'webhook_only'
}
