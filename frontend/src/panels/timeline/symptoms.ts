import {
  buildTimelineHash,
  DEFAULT_TIMELINE_CONDITIONS,
  isTimelineSymptomId,
  TIMELINE_ROLLING_PRESETS,
  type TimelineSourceKind,
  type TimelineSymptomId,
} from '../../routing/timelineHash'
import type { MetricsFocus } from '../../hooks/metricsReplay'
import { metricName } from '../../metrics/metricLabels'
import { metricTargetKind, moidTargetKind } from '../../metrics/metricTarget'
import type { ClueTab } from './clueLinks'

/**
 * 症状から調査を始めるときの、症状と条件の対応（Issue #554）。
 *
 * - 症状は Issue #554 の決定（2026-12-08）の 6 つ。条件はコードの中に持ち、JSON での入れ替えはしない。
 * - 期間は「直近 N 時間」のプリセットだけを使う（開くたびに今から数え、共有した URL も同じ意味になる）。
 * - 確かめるメトリクスは日本語の名前（`metricLabels`）のあるキー、対応手順は組み込みの障害パターンの id だけを指す（テストで固定）。
 * - 文は症状の手掛かりの「見るところ」を示すだけで、原因を判定しない。
 */
export type Symptom = {
  readonly id: TimelineSymptomId
  /** 利用者が自分の言葉で選べる症状の名前。 */
  readonly label: string
  /** 選んだときに出す一文。何を条件にして開くか。 */
  readonly hint: string
  /** 選べる対象の型（vSphere の管理対象の型）。空なら対象を選ばない。 */
  readonly targetTypes: readonly string[]
  /** 期間のプリセット（`TIMELINE_ROLLING_PRESETS` の key）。 */
  readonly rangeKey: (typeof TIMELINE_ROLLING_PRESETS)[number]['key']
  /** 取得する種別。 */
  readonly sources: readonly TimelineSourceKind[]
  /** 最初に開く手掛かりのタブ。 */
  readonly clueTab: ClueTab
  /** 開いたタイムラインで見るところ（画面の区画の名前）。 */
  readonly checks: readonly string[]
  /** 確かめるメトリクスのキー。 */
  readonly metricKeys: readonly string[]
  /** 対応手順を同梱した障害パターンの id。 */
  readonly procedurePatternIds: readonly string[]
}

const ALL_SOURCES: readonly TimelineSourceKind[] = ['event', 'alert', 'metric', 'log']

export const SYMPTOMS: readonly Symptom[] = [
  {
    id: 'vm-slow',
    label: 'VM が遅い',
    hint: 'VM を選ぶと、その VM で絞った直近 6 時間のイベント・アラート・メトリクスを開き、平常との比較から見ます。',
    targetTypes: ['VirtualMachine'],
    rangeKey: '6h',
    sources: ['event', 'alert', 'metric'],
    clueTab: 'comparison',
    checks: ['自動で見つけた手掛かりの「初出と平常比較」', '出来事の一覧のメトリクスの超過', '負荷の高い VM（ホストで絞ったとき）'],
    // VM の対象で絞れるのは VM の指標（vm.）だけ。VM の指標は高負荷のホストで上位に入った VM だけを記録する
    metricKeys: ['vm.cpu.ready_pct', 'vm.mem.balloon_bytes', 'vm.disk.latency_ms'],
    procedurePatternIds: [],
  },
  {
    id: 'host-down',
    label: 'ホストが切断された、応答しない',
    hint: 'ホストを選ぶと、そのホストで絞った直近 24 時間を開き、障害パターン（切断の繰り返し、HA のフェイルオーバー）から見ます。',
    targetTypes: ['HostSystem'],
    rangeKey: '24h',
    sources: ALL_SOURCES,
    clueTab: 'detection',
    checks: ['自動で見つけた手掛かりの「検知と変更」の障害パターン', '今起きていること（現在のアラーム）', '絞った対象の影響範囲'],
    metricKeys: ['host.cpu.usage_pct', 'host.mem.usage_pct'],
    procedurePatternIds: ['host-conn-flapping', 'host-reconnect-failed', 'ha-failover'],
  },
  {
    id: 'storage',
    label: 'データストアにアクセスできない、容量が足りない',
    hint: 'データストアかホストを選ぶと、直近 24 時間を開き、障害パターン（APD・PDL）と影響範囲から見ます。',
    targetTypes: ['Datastore', 'HostSystem'],
    rangeKey: '24h',
    sources: ALL_SOURCES,
    clueTab: 'detection',
    checks: ['自動で見つけた手掛かりの「検知と変更」の障害パターン', '絞った対象の影響範囲（ストレージのマウントとパス）'],
    metricKeys: ['datastore.space.used_pct', 'host.disk.max_latency_ms'],
    procedurePatternIds: ['apd-timeout', 'apd-repeated', 'pdl'],
  },
  {
    id: 'task-failed',
    label: 'vMotion や電源操作などのタスクが失敗する',
    hint: 'VM かホストを選ぶと、直近 6 時間のイベントとアラートを開き、タスクの結果と構成変更から見ます。',
    targetTypes: ['VirtualMachine', 'HostSystem'],
    rangeKey: '6h',
    sources: ['event', 'alert'],
    clueTab: 'detection',
    checks: ['今起きていること（実行中のタスク）', '出来事の一覧の完了したタスクの結果', '自動で見つけた手掛かりの「検知と変更」の構成変更'],
    metricKeys: [],
    procedurePatternIds: ['vmotion-failures'],
  },
  {
    id: 'network',
    label: 'ネットワークがつながらない',
    hint: 'ホストか VM を選ぶと、直近 24 時間を開き、NIC のリンクの障害パターンと構成の差分から見ます。',
    targetTypes: ['HostSystem', 'VirtualMachine'],
    rangeKey: '24h',
    sources: ALL_SOURCES,
    clueTab: 'detection',
    checks: ['自動で見つけた手掛かりの「検知と変更」の障害パターン（NIC のリンク）', '絞った対象の構成の差分'],
    metricKeys: ['host.net.errors_rx_total', 'host.net.errors_tx_total', 'host.net.dropped_rx_total', 'host.net.dropped_tx_total'],
    procedurePatternIds: ['nic-link-flapping'],
  },
  {
    id: 'unknown',
    label: '何が起きたか分からない（アラートだけ受け取った）',
    hint: '対象は選びません。すべての vCenter の直近 6 時間を開き、アラームと自動で見つけた手掛かりから見ます。',
    targetTypes: [],
    rangeKey: '6h',
    sources: ALL_SOURCES,
    clueTab: 'detection',
    checks: ['今起きていること（現在のアラーム）', '件数の推移のアラームの帯', '自動で見つけた手掛かり'],
    metricKeys: [],
    procedurePatternIds: [],
  },
]

export function findSymptom(id: string | null | undefined): Symptom | null {
  return isTimelineSymptomId(id) ? SYMPTOMS.find((symptom) => symptom.id === id) ?? null : null
}

/** 症状で選んだ対象。横断検索の対象の候補から作る。 */
export type SymptomTarget = { readonly vcenterId: string; readonly moid: string; readonly name: string }

/**
 * 症状と対象からタイムラインを開くハッシュ。対象が無ければすべての vCenter・対象の指定なしで開く。
 * 最小スコア・しきい値は既定のまま（症状で変えると、ほかの入口と結果の読み方が変わるため）。
 */
export function symptomTimelineHash(symptom: Symptom, target: SymptomTarget | null): string {
  const preset = TIMELINE_ROLLING_PRESETS.find((p) => p.key === symptom.rangeKey)!
  return buildTimelineHash({
    ...DEFAULT_TIMELINE_CONDITIONS,
    range: { mode: 'rolling', durationMs: preset.durationMs },
    sources: symptom.sources,
    vcenterId: target?.vcenterId ?? '',
    entity: target?.name.trim() ?? '',
    entityMoid: target?.moid ?? null,
  }, symptom.id)
}

/** 症状の案内でグラフを開くときの、読み込んだ結果の期間・vCenter・対象。 */
export type SymptomMetricScope = {
  readonly from: string
  readonly to: string
  readonly vcenterId: string | null
  readonly entityMoid: string | null
  readonly entityName: string | null
}

export type SymptomMetricLink = { readonly key: string; readonly name: string; readonly narrowed: boolean; readonly focus: MetricsFocus }

/**
 * 症状で確かめるメトリクスをグラフで開く条件（Issue #554 の PR2）。期間と vCenter は読み込んだ結果のもの。
 * グラフの対象は VM とホストで、同じ種類の指標と組で使う。対象で絞るのは、vCenter があり、moid の種類
 * （`vm-`・`host-`）と指標の種類（`vm.`・`host.`）が同じときだけ。グラフは種類の分からない moid を VM として扱うので、
 * データストアなどの moid は渡さない。
 */
export function symptomMetricLinks(symptom: Symptom, scope: SymptomMetricScope): SymptomMetricLink[] {
  const targetKind = scope.vcenterId ? moidTargetKind(scope.entityMoid) : null
  return symptom.metricKeys.map((key) => {
    const narrowed = targetKind !== null && targetKind === metricTargetKind(key)
    const focus: MetricsFocus = { from: scope.from, to: scope.to, vcenterId: scope.vcenterId, markerUtc: null, metricKey: key }
    if (narrowed && scope.entityMoid) {
      focus.entityMoid = scope.entityMoid
      focus.entityName = scope.entityName || scope.entityMoid
    }
    return { key, name: metricName(key) ?? key, narrowed, focus }
  })
}
