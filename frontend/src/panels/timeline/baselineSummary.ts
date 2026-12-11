import type { BaselineStatus } from '../../api/schemas/incidentTimelineView'

/** 平常との比較を判定していない理由の短い文。手掛かりの要約と、症状の案内の 0 件の注記（Issue #554）に使う。 */
export const UNJUDGED_SUMMARY: Record<Exclude<BaselineStatus, 'ok'>, string> = {
  disabled: '平常との比較は無効',
  warming_up: '平常との比較はならし中',
  window_too_long: '平常との比較は未判定（期間が長い）',
  out_of_range: '平常との比較は未判定（保持期間外）',
}
