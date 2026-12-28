/**
 * ルールの通知先（`notify_targets`。Issue #576）。null は未設定（メールだけ）、空は「どこにも知らせない」。
 */
import type { AlertWebhook } from '../../api/schemas/alerts'
import { samePatternIds } from './alertRuleDrafts'

export type NotifyTargets = string[] | null

/** 選べる送り先（`GET /api/alerts/webhooks`）。読めていない間は、名前が設定に無いとは言えない。 */
export type AlertWebhooks = { status: 'loading' } | { status: 'error' } | { status: 'ready'; items: readonly AlertWebhook[] }

export const EMAIL_TARGET = 'email'
const WEBHOOK_PREFIX = 'webhook:'
const FORMAT_LABELS = new Map([['json', 'JSON'], ['teams', 'Teams'], ['slack', 'Slack']])

/** 知らせる先。未設定はメールだけ。 */
export function effectiveTargets(targets: NotifyTargets): readonly string[] {
  return targets ?? [EMAIL_TARGET]
}

export function sameTargets(left: NotifyTargets, right: NotifyTargets): boolean {
  return left === null || right === null ? left === right : samePatternIds(left, right)
}

export function targetLabel(target: string): string {
  return target === EMAIL_TARGET ? 'メール' : `Webhook ${target.replace(WEBHOOK_PREFIX, '')}`
}

/** 設定に無いと分かっている Webhook か。送り先を読めていない間は偽。 */
export function isMissingTarget(target: string, webhooks: AlertWebhooks): boolean {
  return target !== EMAIL_TARGET && webhooks.status === 'ready'
    && !webhooks.items.some(({ name }) => `${WEBHOOK_PREFIX}${name}` === target)
}

export interface TargetOption {
  target: string
  label: string
  /** 名前に添える補足（形か、設定に無いこと）。 */
  note: string | null
}

/** 欄に出す選択肢。`kept`（保存してある値と今の値）にある名前は、設定に無くても、送り先を読めなくても残す。 */
export function targetOptions(webhooks: AlertWebhooks, kept: readonly NotifyTargets[]): TargetOption[] {
  const items = webhooks.status === 'ready' ? webhooks.items : []
  const formats = new Map(items.map(({ name, format }) => [`${WEBHOOK_PREFIX}${name}`, format]))
  const targets = new Set([EMAIL_TARGET, ...formats.keys(), ...kept.flatMap((value) => value ?? [])])
  return [...targets].map((target) => {
    const format = formats.get(target)
    return {
      target,
      label: targetLabel(target),
      note: format ? `${FORMAT_LABELS.get(format) ?? format} 形式` : isMissingTarget(target, webhooks) ? 'サーバーの設定に無い' : null,
    }
  })
}

/**
 * 1 つを選ぶ・外す。保存してある値と同じ選び方に戻ったら、保存してある値そのもの（未設定なら null）に戻す。触って戻した
 * だけで、未設定が「メールだけ」の指定に変わらないように。
 */
export function toggleTarget(value: NotifyTargets, target: string, checked: boolean, stored: NotifyTargets): NotifyTargets {
  const others = effectiveTargets(value).filter((item) => item !== target)
  const next = checked ? [...others, target] : others
  return samePatternIds(next, effectiveTargets(stored)) ? stored : next
}

/** 一覧の行に出す通知先。 */
export function targetsSummary(targets: NotifyTargets, webhooks: AlertWebhooks): string {
  const labels = effectiveTargets(targets).map((target) => (
    `${targetLabel(target)}${isMissingTarget(target, webhooks) ? '（設定に無い）' : ''}`
  ))
  return `通知先: ${labels.join('、') || 'なし'}`
}

/** 未設定か、`["email"]` のとき。 */
export function isMailOnly(targets: NotifyTargets): boolean {
  return samePatternIds(effectiveTargets(targets), [EMAIL_TARGET])
}
