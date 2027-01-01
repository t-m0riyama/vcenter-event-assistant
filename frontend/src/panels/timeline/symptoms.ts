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
 * - 見るところと確かめるメトリクスは、選んだ対象の種類（moid の形で決める）で出し分ける。
 *   対象が無い・名前だけ・種類が合わないときは「対象なし」の分を出し、対象で絞ったときだけ出る区画を指さない。
 * - 確かめるメトリクスは日本語の名前がある（`metricLabels.ts`）キー、対応手順は組み込みの障害パターンの id だけを指す（テストで固定）。
 * - 文は症状の手掛かりの「見るところ」を示すだけで、原因を判定しない。
 */

/** 症状で扱う対象の種類。null は対象なし（名前だけ・知らない形の moid を含む）。 */
export type SymptomTargetKind = 'VirtualMachine' | 'HostSystem' | 'Datastore' | null

/**
 * 見るところの行き先。手掛かりのタブか、タイムラインの区画。
 * `impact`・`top-vms`・`config-diff` は対象で絞ったときだけ出る区画（`top-vms` はホストで絞ったときだけ）。
 */
export type SymptomCheckPlace =
  | 'clue-detection' | 'clue-comparison' | 'now' | 'overview' | 'list' | 'impact' | 'top-vms' | 'config-diff' | null

export type SymptomCheck = { readonly label: string; readonly place: SymptomCheckPlace }

/** 対象の種類ごとの見るところと確かめるメトリクス。 */
export type SymptomView = { readonly checks: readonly SymptomCheck[]; readonly metricKeys: readonly string[] }

export type Symptom = {
  readonly id: TimelineSymptomId
  /** 利用者が自分の言葉で選べる症状の名前。 */
  readonly label: string
  /** 選んだときに出す一文。何を条件にして開くか。 */
  readonly hint: string
  /** 選べる対象の型（vSphere の管理対象の型）。空なら対象を選ばない。 */
  readonly targetTypes: readonly Exclude<SymptomTargetKind, null>[]
  /** 期間のプリセット（`TIMELINE_ROLLING_PRESETS` の key）。 */
  readonly rangeKey: (typeof TIMELINE_ROLLING_PRESETS)[number]['key']
  /** 取得する種別。 */
  readonly sources: readonly TimelineSourceKind[]
  /** 最初に開く手掛かりのタブ。 */
  readonly clueTab: ClueTab
  /** 対象なしの見るところとメトリクス。 */
  readonly none: SymptomView
  /** 対象の種類ごとの見るところとメトリクス（`targetTypes` の種類だけ）。 */
  readonly byKind: Partial<Record<Exclude<SymptomTargetKind, null>, SymptomView>>
  /** 対応手順を同梱した障害パターンの id。 */
  readonly procedurePatternIds: readonly string[]
}

const ALL_SOURCES: readonly TimelineSourceKind[] = ['event', 'alert', 'metric', 'log']

const check = (label: string, place: SymptomCheckPlace): SymptomCheck => ({ label, place })
const COMPARISON = check('自動で見つけた手掛かりの「初出と平常比較」', 'clue-comparison')
const METRIC_LIST = check('出来事の一覧のメトリクスの超過', 'list')
const NOW_ALARMS = check('今起きていること（現在のアラーム）', 'now')
const IMPACT = check('絞った対象の影響範囲', 'impact')
const HOST_LOAD = ['host.cpu.usage_pct', 'host.mem.usage_pct', 'host.cpu.ready_pct']
const NET_ERRORS = ['host.net.errors_rx_total', 'host.net.errors_tx_total', 'host.net.dropped_rx_total', 'host.net.dropped_tx_total']

export const SYMPTOMS: readonly Symptom[] = [
  {
    id: 'vm-slow',
    label: 'VM が遅い',
    hint: 'VM かホストを選ぶと、それで絞った直近 6 時間のイベント・アラート・メトリクスを開き、平常との比較から見ます。',
    targetTypes: ['VirtualMachine', 'HostSystem'],
    rangeKey: '6h',
    // ログを入れない: ログは収集の接続先のホスト名で絞るため、VM で絞ると当たらない（`_log_filters`）。
    // ホストで絞ったときも同じ種別にし、一覧をメトリクスの超過とイベントに保つ
    sources: ['event', 'alert', 'metric'],
    clueTab: 'comparison',
    none: { checks: [COMPARISON, METRIC_LIST, check('負荷の高い VM の区画は、ホストで絞ると出ます', null)], metricKeys: HOST_LOAD },
    byKind: {
      // VM の指標は、既定では高負荷のホストの上位の VM だけを記録する（builtin.vcenter.host_top_vms。vm_metrics_enabled で常時の記録にできる）
      VirtualMachine: {
        checks: [COMPARISON, METRIC_LIST, check('負荷の高い VM の区画は、VM が載っているホストで絞ると出ます', null)],
        metricKeys: ['vm.cpu.ready_pct', 'vm.mem.balloon_bytes', 'vm.disk.latency_ms'],
      },
      HostSystem: {
        checks: [COMPARISON, check('負荷の高い VM（このホストの上位の VM）', 'top-vms'), METRIC_LIST],
        metricKeys: HOST_LOAD,
      },
    },
    procedurePatternIds: [],
  },
  {
    id: 'host-down',
    label: 'ホストが切断された、応答しない',
    hint: 'ホストを選ぶと、そのホストで絞った直近 24 時間を開き、障害パターン（切断の繰り返し、HA のフェイルオーバー、NIC のリンク）から見ます。',
    targetTypes: ['HostSystem'],
    rangeKey: '24h',
    sources: ALL_SOURCES,
    clueTab: 'detection',
    none: {
      checks: [check('自動で見つけた手掛かりの「検知と変更」の障害パターン（切断の繰り返し・HA・NIC のリンク）', 'clue-detection'), NOW_ALARMS],
      metricKeys: ['host.cpu.usage_pct', 'host.mem.usage_pct'],
    },
    byKind: {
      HostSystem: {
        checks: [check('自動で見つけた手掛かりの「検知と変更」の障害パターン（切断の繰り返し・HA・NIC のリンク）', 'clue-detection'), NOW_ALARMS, IMPACT],
        metricKeys: ['host.cpu.usage_pct', 'host.mem.usage_pct'],
      },
    },
    procedurePatternIds: ['host-conn-flapping', 'host-reconnect-failed', 'ha-failover', 'nic-link-flapping'],
  },
  {
    id: 'storage',
    label: 'データストアにアクセスできない、容量が足りない',
    hint: 'データストアかホストを選ぶと、直近 24 時間を開き、障害パターン（APD・PDL）と影響範囲から見ます。',
    targetTypes: ['Datastore', 'HostSystem'],
    rangeKey: '24h',
    sources: ALL_SOURCES,
    clueTab: 'detection',
    none: {
      checks: [check('自動で見つけた手掛かりの「検知と変更」の障害パターン（APD・PDL）', 'clue-detection'), NOW_ALARMS],
      metricKeys: ['datastore.space.used_pct', 'host.disk.max_latency_ms'],
    },
    byKind: {
      Datastore: {
        checks: [check('自動で見つけた手掛かりの「検知と変更」の障害パターン（APD・PDL）', 'clue-detection'), check('絞った対象の影響範囲（マウントしているホストとパス）', 'impact')],
        metricKeys: ['datastore.space.used_pct', 'datastore.latency.read_ms', 'datastore.latency.write_ms', 'host.disk.max_latency_ms'],
      },
      HostSystem: {
        checks: [check('自動で見つけた手掛かりの「検知と変更」の障害パターン（APD・PDL）', 'clue-detection'), check('絞った対象の影響範囲（ストレージのマウントとパス）', 'impact')],
        metricKeys: ['host.disk.max_latency_ms', 'datastore.space.used_pct'],
      },
    },
    procedurePatternIds: ['apd-timeout', 'apd-repeated', 'pdl'],
  },
  {
    id: 'task-failed',
    label: 'vMotion や電源操作などのタスクが失敗する',
    hint: 'VM かホストを選ぶと、直近 6 時間のイベントとアラートを開き、タスクの結果と構成変更から見ます。',
    targetTypes: ['VirtualMachine', 'HostSystem'],
    rangeKey: '6h',
    // タスクの結果はイベント（builtin.vcenter.tasks）で届く。ログは VM で絞ると当たらない（`_log_filters`）ので入れず、
    // メトリクスの超過もタスクの成否を示さないので入れない
    sources: ['event', 'alert'],
    clueTab: 'detection',
    none: {
      checks: [check('今起きていること（実行中のタスク）', 'now'), check('出来事の一覧の完了したタスクの結果', 'list'), check('自動で見つけた手掛かりの「検知と変更」の構成変更', 'clue-detection')],
      metricKeys: [],
    },
    byKind: {},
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
    none: { checks: [check('自動で見つけた手掛かりの「検知と変更」の障害パターン（NIC のリンク）', 'clue-detection')], metricKeys: NET_ERRORS },
    byKind: {
      HostSystem: {
        checks: [check('自動で見つけた手掛かりの「検知と変更」の障害パターン（NIC のリンク）', 'clue-detection'), check('絞った対象の構成の差分', 'config-diff')],
        metricKeys: NET_ERRORS,
      },
      VirtualMachine: {
        checks: [check('自動で見つけた手掛かりの「検知と変更」の障害パターン（NIC のリンク）', 'clue-detection'), check('絞った対象の構成の差分', 'config-diff')],
        metricKeys: NET_ERRORS,
      },
    },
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
    none: {
      checks: [NOW_ALARMS, check('件数の推移のアラームの帯', 'overview'), check('自動で見つけた手掛かり', 'clue-detection')],
      metricKeys: [],
    },
    byKind: {},
    procedurePatternIds: [],
  },
]

/** moid の形から対象の種類を決める。名前だけの対象・知らない形は null。 */
export function symptomTargetKind(moid: string | null | undefined): SymptomTargetKind {
  if (!moid) return null
  if (moid.startsWith('vm-')) return 'VirtualMachine'
  if (moid.startsWith('host-')) return 'HostSystem'
  if (moid.startsWith('datastore-')) return 'Datastore'
  return null
}

/**
 * 選んだ対象の種類での見るところとメトリクス。`mismatch` は、対象があるのに症状の対象の種類でないとき
 * （URL を手で書いた・条件で対象を変えたなど）。そのときは対象なしの分を出す。
 * タスクの失敗のように、対象で変わらない症状は `byKind` を持たず、対象の種類が合えば対象なしの分を出す。
 */
export function symptomView(symptom: Symptom, kind: SymptomTargetKind): SymptomView & { readonly mismatch: boolean } {
  if (kind === null) return { ...symptom.none, mismatch: false }
  if (!symptom.targetTypes.includes(kind)) return { ...symptom.none, mismatch: true }
  return { ...(symptom.byKind[kind] ?? symptom.none), mismatch: false }
}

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
 * メトリクスは `symptomView` で選んだ対象の種類の分を渡す。グラフの対象は VM とホストで、同じ種類の指標と組で使う。対象で絞るのは、vCenter があり、moid の種類
 * （`vm-`・`host-`）と指標の種類（`vm.`・`host.`）が同じときだけ。グラフは種類の分からない moid を VM として扱うので、
 * データストアなどの moid は渡さない。
 */
export function symptomMetricLinks(metricKeys: readonly string[], scope: SymptomMetricScope): SymptomMetricLink[] {
  const targetKind = scope.vcenterId ? moidTargetKind(scope.entityMoid) : null
  return metricKeys.map((key) => {
    const narrowed = targetKind !== null && targetKind === metricTargetKind(key)
    const focus: MetricsFocus = { from: scope.from, to: scope.to, vcenterId: scope.vcenterId, markerUtc: null, metricKey: key }
    if (narrowed && scope.entityMoid) {
      focus.entityMoid = scope.entityMoid
      focus.entityName = scope.entityName || scope.entityMoid
    }
    return { key, name: metricName(key) ?? key, narrowed, focus }
  })
}
