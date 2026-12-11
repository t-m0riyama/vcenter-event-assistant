import { z } from 'zod'

import type { Me } from '../../api/schemas'
import { INCIDENT_LLM_KINDS } from '../../api/schemas/incidentLlmTexts'

/**
 * 応答が届かなかった生成（「LLM で要約」の不確かな状態）を、ページの読み直し・再ログインをまたいで残す（Issue #555 の
 * PR E2a）。sessionStorage はブラウザのタブごとで、別のタブとは分け合わない。
 *
 * 置くのは時刻・指紋・種類・期間・送る前の文の ID だけ。名前（生成した人）・文・根拠・対応表は置かない
 * （frontend.md の「元の名前をストレージに置かない」）。生成した人は戻すときに今の利用者から作り直す。
 */
const PREFIX = 'vea.incidentLlmUncertain.v1'
/** これより古い値は捨てる（サーバーの生成はとうに終わっており、探す手掛かりとしても古い）。 */
export const UNCERTAIN_STORAGE_MAX_AGE_MS = 24 * 3600_000
/** 送った時刻がこれより先の未来の値は捨てる（書き換えられた値で、そのタブで送れないままにしない）。端末の時計のずれは許す。 */
export const UNCERTAIN_STORAGE_FUTURE_MS = 5 * 60_000

const storedSchema = z.object({
  sent_at: z.number(),
  deadline: z.number(),
  input_sha256: z.string(),
  kind: z.enum(INCIDENT_LLM_KINDS),
  period_from: z.string(),
  period_to: z.string(),
  before: z.array(z.number().int()).max(1000),
})
export type StoredUncertain = z.infer<typeof storedSchema>

/**
 * 利用者を見分ける部分。認証が無効なら固定の値、有効なら `principal_id` の利用者の部分（`newAlertCount.ts` と同じ）。
 * 有効なのに `principal_id` が無い（古いサーバー）ときは null で、ストレージを使わない（別の利用者に出さない）。
 */
export function uncertainStorageOwner(me: Pick<Me, 'auth_enabled' | 'principal_id'>): string | null {
  if (!me.auth_enabled) return 'auth-disabled'
  const user = me.principal_id?.split(':')[0]
  return user ? `user:${user}` : null
}

const keyOf = (owner: string, incidentId: string) => `${PREFIX}:${owner}:${incidentId}`

/** 送る前に、残せるかを確かめる（残せないなら、読み直すと二重に送ることがある旨を送る前に出す）。 */
export function uncertainStorageWritable(owner: string | null): boolean {
  if (owner === null) return false
  try {
    const probe = `${PREFIX}:probe`
    globalThis.sessionStorage.setItem(probe, '1')
    globalThis.sessionStorage.removeItem(probe)
    return true
  } catch {
    return false
  }
}

/** 書けたら true。ストレージが使えない（無い・容量・禁止）ときは false。 */
export function saveUncertain(owner: string | null, incidentId: string, value: StoredUncertain): boolean {
  if (owner === null) return false
  try {
    globalThis.sessionStorage.setItem(keyOf(owner, incidentId), JSON.stringify(storedSchema.parse(value)))
    return true
  } catch {
    return false
  }
}

/** 戻す。壊れた値・古い値・送った時刻が先の未来の値は消して null を返す。 */
export function loadUncertain(owner: string | null, incidentId: string, now: number): StoredUncertain | null {
  if (owner === null) return null
  const key = keyOf(owner, incidentId)
  try {
    const raw = globalThis.sessionStorage.getItem(key)
    if (raw === null) return null
    const parsed = storedSchema.safeParse(JSON.parse(raw))
    if (parsed.success && now - parsed.data.sent_at <= UNCERTAIN_STORAGE_MAX_AGE_MS
      && parsed.data.sent_at <= now + UNCERTAIN_STORAGE_FUTURE_MS) return parsed.data
  } catch {
    // JSON として読めない値は、下で消す。
  }
  removeUncertain(owner, incidentId)
  return null
}

export function removeUncertain(owner: string | null, incidentId: string): void {
  if (owner === null) return
  try {
    globalThis.sessionStorage.removeItem(keyOf(owner, incidentId))
  } catch {
    // ストレージが使えなければ、消すものも無い。
  }
}
