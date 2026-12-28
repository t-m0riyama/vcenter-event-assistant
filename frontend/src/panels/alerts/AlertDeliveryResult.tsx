import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import type { AlertDelivery, DeliveryOutcome, DeliveryStatus } from './alertDelivery'

const NOTIFY_REASON_TEXTS = new Map([
  ['rate_limit', '通知の上限のため送っていません'],
  ['cooldown', '再通知の間隔の中のため送っていません'],
  ['not_opened', '発火を知らせていないため送っていません'],
  ['webhook_only', 'メールには送らず、Webhook だけに伝えます'],
])

const STATUS_CLASSES: Record<DeliveryStatus, string> = {
  pending: 'skipped-tag', retrying: 'skipped-tag', succeeded: 'success-tag', failed: 'error-tag', skipped: 'skipped-tag',
}

function statusLabel(status: DeliveryStatus, deadlineExceeded: boolean | undefined): string {
  switch (status) {
    case 'pending': return '配送待ち'
    case 'retrying': return '再送待ち'
    case 'succeeded': return '成功'
    case 'skipped': return '未送信'
    case 'failed': return deadlineExceeded ? '打ち切り' : '失敗'
  }
}

/** 理由の文。理由の無い失敗と未送信は、記録が無いとだけ書く（原因を決め打ちしない）。 */
function reasonText({ status, reason }: { status: DeliveryStatus; reason: string | null }): string | undefined {
  if (reason) return reason
  return status === 'failed' || status === 'skipped' ? '理由の記録がありません' : undefined
}

/**
 * 通知履歴の「結果」の欄。通知先がメール 1 つなら、結果と試行の回数を出す。2 つ以上か、Webhook に送ったときは、通知先の
 * 名前ごとに結果と理由を見える文字で出す（どこに届き、どこに届いていないかを分けて読めるように）。
 */
export function AlertDeliveryResult({ item, timeZone }: { item: DeliveryOutcome; timeZone: string }) {
  const deliveries = item.deliveries ?? []
  const reason = item.notify_reason && (
    <div className="delivery-reason">{NOTIFY_REASON_TEXTS.get(item.notify_reason) ?? `理由: ${item.notify_reason}`}</div>
  )
  if (deliveries.length > 1 || deliveries.some(({ channel }) => channel === 'webhook')) {
    return (
      <>
        <ul className="delivery-list" aria-label="通知先ごとの結果">
          {deliveries.map((delivery) => (
            <DeliveryLine key={`${delivery.channel}:${delivery.destination}`} delivery={delivery} timeZone={timeZone} />
          ))}
        </ul>
        {reason}
      </>
    )
  }
  const status = item.delivery_status
  return (
    <>
      <span
        className={STATUS_CLASSES[status]}
        title={item.notify_reason ? item.error_message || undefined : reasonText({ status, reason: item.error_message })}
      >
        {statusLabel(status, item.deadline_exceeded)}
      </span>
      {reason}
      <div className="delivery-attempts">試行: {item.attempt_count ?? '不明'}回</div>
      {item.next_attempt_at && (
        <div className="delivery-next-attempt">次回: {formatIsoInTimeZone(item.next_attempt_at, timeZone)}</div>
      )}
    </>
  )
}

function DeliveryLine({ delivery, timeZone }: { delivery: AlertDelivery; timeZone: string }) {
  const { channel, destination, status, attempt_count: attempts, next_attempt_at: next } = delivery
  const details = [
    // 1 回で届いたときと、送らなかったときは、回数を書かない
    status !== 'skipped' && !(status === 'succeeded' && attempts === 1) && `試行 ${attempts} 回`,
    next && `次回 ${formatIsoInTimeZone(next, timeZone)}`,
  ].filter(Boolean).join('、')
  const reason = reasonText({ status, reason: delivery.error_message })
  return (
    <li>
      {channel === 'email' ? 'メール' : `Webhook ${destination}`}:{' '}
      <span className={STATUS_CLASSES[status]}>{statusLabel(status, delivery.deadline_exceeded)}</span>
      {details && `（${details}）`}
      {reason && <div className="delivery-error">{reason}</div>}
    </li>
  )
}
