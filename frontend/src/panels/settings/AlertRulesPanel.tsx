import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { ApiError, NetworkError, apiGet, apiPost, apiPatch, apiDelete } from '../../api'
import {
  alertRuleRowSchema,
  alertRulesFileSchema,
  alertRulesImportResponseSchema,
  buildAlertRulesExportPayload,
  type AlertRuleRow,
} from '../../api/schemas'
import { alertWebhooksSchema } from '../../api/schemas/alerts'
import { eventPatternsResponseSchema, type EventPattern } from '../../api/schemas/eventPatterns'
import { useAuth } from '../../auth/useAuth'
import { useConfirmDialog } from '../../hooks/useConfirmDialog'
import { useFieldErrors, type FieldErrors } from '../../hooks/useFieldErrors'
import { timeoutSignal } from '../../utils/abortSignals'
import { asArray } from '../../utils/asArray'
import { toErrorMessage } from '../../utils/errors'
import {
  formatAlertRulesFileParseError,
  formatAlertRulesImportApiError,
  importUnknownTargetsNote,
} from './alertRulesImportErrors'
import {
  KNOWN_METRIC_KEYS,
  installMetricCatalog,
  mergeMetricKeyOptions,
  type MetricCatalogDefinition,
} from '../../metrics/knownMetricKeys'
import { DEFAULT_ALERT_METRIC_KEY } from './alertRuleDefaults'
import { ALERT_RULES_DESTRUCTIVE_IMPORT_MESSAGES } from './importExport/confirmDestructiveImport'
import { useSettingsJsonImportExport } from './importExport/useSettingsJsonImportExport'
import { useSettingsListFetch } from './useSettingsListCrud'
import './AlertRulesPanel.css'
import { SettingsListRow } from '../../components/SettingsListRow'
import {
  applyAlertRuleEdit,
  capturesEvidence,
  discardAlertRuleDraft,
  draftKey,
  draftValues,
  editValuesFromRule,
  markAlertRuleDraftConflict,
  reconcileAlertRuleDrafts,
  groupingOf,
  hasUsableKeyBy,
  keyByOf,
  samePatternIds,
  sameStateValues,
  type AlertLevel,
  type AlertRuleGrouping,
  type AlertRuleKeyBy,
  type AlertRuleDrafts,
  type AlertRuleDraftSource,
  type EditDraft,
} from './alertRuleDrafts'
import { SEVERITY_LABELS } from '../../events/severityLabels'
import { AlertRuleBaselineFields } from './AlertRuleBaselineFields'
import {
  BASELINE_FIELD_LABELS,
  BASELINE_FIELDS,
  CANDIDATE_FIELD,
  CANDIDATE_LEFT_MESSAGE,
  baselineErrors,
  baselineServerErrors,
  baselineServerNotice,
  baselineSummary,
  dropUnusableExcludedTypes,
  sameExcludedTypes,
  setExcludedTypes,
  storedExcludedTypes,
  type BaselineField,
  type BaselineValues,
} from './alertRuleBaseline'
import { AlertRuleDurationFields } from './AlertRuleDurationFields'
import {
  DURATION_FIELDS,
  DURATION_LABELS,
  durationErrors,
  durationServerErrors,
  durationSummary,
  sameDuration,
  setDuration,
  type DurationField,
  type DurationTexts,
} from './alertRuleDurations'
import { AlertRuleEvidenceField } from './AlertRuleEvidenceField'
import { AlertRuleKeyByField } from './AlertRuleKeyByField'
import { AlertRuleStateFields } from './AlertRuleStateFields'
import { AlertRuleTargetsField } from './AlertRuleTargetsField'
import { isMailOnly, sameTargets, targetsSummary, type AlertWebhooks, type NotifyTargets } from './alertRuleTargets'
import {
  dropUnusedStateKeys,
  rejectedConditions,
  setStateConfig,
  STATE_FIELD_LABELS,
  STATE_FIELDS,
  stateErrors,
  stateServerErrors,
  stateSummary,
  type StateField,
  type StateValues,
} from './alertRuleStates'
import { BASELINE_RULE_TYPE_LABEL, STATE_RULE_TYPE_LABEL } from '../../alerts/stateConditions'
import {
  EVIDENCE_STOPPED_TEXT,
  evidenceStopped,
  importEvidenceNote,
  type AlertEvidenceSettings,
} from './alertRuleEvidence'

const ALERT_LEVEL_LABELS: Record<AlertLevel, string> = SEVERITY_LABELS

type AlertRule = AlertRuleRow & Pick<AlertRuleDraftSource, 'config'>
type AlertRuleType = AlertRule['rule_type']

const RULE_TYPE_LABELS: Record<AlertRuleType, string> = {
  event_score: 'イベントスコア',
  metric_threshold: 'メトリクスしきい値',
  event_pattern: '障害パターン',
  entity_state: STATE_RULE_TYPE_LABEL,
  baseline_unusual: BASELINE_RULE_TYPE_LABEL,
}

/** 追加のフォームのタイプの並び。 */
const RULE_TYPES: readonly AlertRuleType[] = ['event_score', 'metric_threshold', 'event_pattern', 'entity_state', 'baseline_unusual']
const EVENT_TYPE_OPTIONS_ID = 'alert-event-type-options'

function PatternSelection({ catalog, selected, ruleName, disabled, onChange }: {
  catalog: ReadonlyMap<string, string>
  selected: readonly string[]
  ruleName?: string
  disabled?: boolean
  onChange: (ids: string[]) => void
}) {
  const options = new Set([...catalog.keys(), ...selected])
  return (
    <fieldset className="alert-rule-patterns" disabled={disabled}>
      <legend>{ruleName ? `${ruleName} の対象のパターン` : '対象のパターン'}</legend>
      <p className="hint">選択なしの場合は、今後追加されるものも含めてすべてのパターンを判定します。</p>
      {[...options].map((id) => (
        <label key={id} className="check">
          <input
            type="checkbox"
            checked={selected.includes(id)}
            onChange={(e) => onChange(e.target.checked ? [...selected, id] : selected.filter((value) => value !== id))}
          />
          {catalog.get(id) ?? id}
        </label>
      ))}
    </fieldset>
  )
}

const GROUPING_LABELS: Record<AlertRuleGrouping, string> = {
  host: 'ホストごとに通知',
  shared: '同じデバイス・同じクラスタのホストをまとめて通知',
}

/** 障害パターンのルールの通知のまとめ方（Issue #573）。補足の文を読み上げで欄に結び付ける。 */
function GroupingSelect({ value, ruleName, disabled, onChange }: {
  value: AlertRuleGrouping
  ruleName?: string
  disabled?: boolean
  onChange: (value: AlertRuleGrouping) => void
}) {
  const hintId = useId()
  return (
    <div className="form-grid__field alert-rule-grouping">
      <label>
        通知のまとめ方
        <select
          value={value}
          disabled={disabled}
          aria-label={ruleName ? `${ruleName} の通知のまとめ方` : undefined}
          aria-describedby={hintId}
          onChange={(e) => onChange(e.target.value as AlertRuleGrouping)}
        >
          {Object.entries(GROUPING_LABELS).map(([grouping, label]) => (
            <option key={grouping} value={grouping}>{label}</option>
          ))}
        </select>
      </label>
      {/* 説明は畳む（編集行の高さを抑え、保存を画面の下へ押し出さない）。選択の説明としては閉じていても読み上げる。 */}
      <details className="hint alert-rule-grouping__more">
        <summary>まとめ方の説明</summary>
        <p id={hintId}>
          まとめると、同じデバイス ID かクラスタの 2 台以上で検知したとき、そのまとまりの通知を 1 通にし、件名と本文にその名前とホストの台数を出します。通知するかどうかと時期は、ホストごとに通知するときと同じ判定で決まります。検知したホストが 1 台だけのときは、ホストごとの通知と同じです。
        </p>
      </details>
    </div>
  )
}

/** サーバーの 422 の理由を結び付ける欄（続いた時間の条件、状態と期限の条件、除く種別）。 */
const CONFIG_FIELDS = [...DURATION_FIELDS, ...STATE_FIELDS, ...BASELINE_FIELDS] as const
type ConfigField = DurationField | StateField | BaselineField
type ConfigValues = DurationTexts & StateValues & BaselineValues
const CONFIG_FIELD_LABELS: Record<ConfigField, string> = { ...DURATION_LABELS, ...STATE_FIELD_LABELS, ...BASELINE_FIELD_LABELS }
const NO_STATE: StateValues = { conditions: [], expiry_days: '', sensor_level: 'red' }

const ADD_FIELDS = ['name', 'metric_key', 'cooldown', 'threshold', ...CONFIG_FIELDS, CANDIDATE_FIELD] as const
type AddField = (typeof ADD_FIELDS)[number]

/** 追加の入力の理由（欄の直下に出す）。サーバーの AlertRuleCreate と同じ規則 */
function validateAlertRuleAdd(input: {
  name: string
  type: AlertRuleType
  metricKey: string
  threshold: number
  cooldown: number
  durations: DurationTexts
  states: StateValues
  excludedTypes: string
  candidate: string
}): FieldErrors<AddField> {
  const errors: FieldErrors<AddField> = {}
  if (input.name.trim() === '') errors.name = 'ルール名を入力してください。'
  else if (input.name.trim().length > 255) errors.name = 'ルール名は 255 文字以内で入力してください。'
  if (input.type === 'metric_threshold' && input.metricKey.trim() === '') errors.metric_key = 'メトリクスキーを入力してください。'
  if (input.type === 'entity_state') return Object.assign(errors, stateErrors(input.states))
  if (input.type === 'baseline_unusual') {
    if (input.candidate.trim() !== '') errors[CANDIDATE_FIELD] = CANDIDATE_LEFT_MESSAGE
    return Object.assign(errors, baselineErrors({ exclude_event_types: input.excludedTypes }))
  }
  if (input.type === 'event_pattern') {
    if (!Number.isInteger(input.cooldown) || input.cooldown < 1) errors.cooldown = '再通知間隔は 1 以上の整数（分）で入力してください。'
  } else if (!Number.isFinite(input.threshold)) {
    errors.threshold = 'しきい値を数値で入力してください。'
  } else if (input.type === 'event_score' && (input.threshold < 0 || input.threshold > 100)) {
    errors.threshold = 'スコアのしきい値は 0〜100 で入力してください。'
  }
  if (input.type === 'metric_threshold') Object.assign(errors, durationErrors(input.durations))
  return errors
}

/** 行の除く種別の理由。変えていなければ送らないか、保存されている並びをそのまま送るので、確かめない。 */
const rowBaselineErrors = (rule: AlertRule, draft: EditDraft): FieldErrors<BaselineField> => (
  sameExcludedTypes(editValuesFromRule(rule).exclude_event_types, draft.exclude_event_types) ? {} : baselineErrors(draft)
)

/** サーバーの理由を出してよいか（送った値のままか）。 */
const sameConfigValues = (left: ConfigValues, right: ConfigValues) => (
  DURATION_FIELDS.every((field) => left[field] === right[field])
  && left.exclude_event_types === right.exclude_event_types && left.expiry_days === right.expiry_days && left.sensor_level === right.sensor_level && samePatternIds(left.conditions, right.conditions)
)

const configServerErrors = (error: unknown, values: ConfigValues): FieldErrors<ConfigField> | null => (
  durationServerErrors(error, values) ?? stateServerErrors(error) ?? baselineServerErrors(error)
)

/** 再通知間隔の補足（`title` と読み上げ）。間隔を数える単位は、種類と分け方で違う。 */
const COOLDOWN_NOTES: Record<AlertRuleKeyBy, string> = {
  event_type: '同じイベント種別が続く場合でも、メールはおおよそこの間隔で1通まで',
  entity: '同じ対象・イベント種別が続く場合でも、メールはおおよそこの間隔で1通まで（解消の後も同じ）',
}

/** 追加の要求の時間切れ（応答を待ち続けて、ボタンが無効のままにならないように）。 */
const ADD_TIMEOUT_MS = 30_000

/** 応答が届いたときにフォーカスを移してよいか。ほかの場所を操作している間は奪わない。 */
function mayMoveFocus(container: Element | null | undefined): boolean {
  const focused = document.activeElement
  return !focused || focused === document.body || !!container?.contains(focused)
}

const rowFieldId = (key: string, field: ConfigField | typeof CANDIDATE_FIELD) => `alert-rule-${key}-${field}`

/** レベルのバッジの色（通知履歴と同じ。クリティカルは赤、エラーは黄、警告は無彩色）。 */
const ALERT_LEVEL_BADGE_CLASS: Record<AlertLevel, string> = {
  critical: 'settings-row__badge settings-row__badge--danger',
  error: 'settings-row__badge settings-row__badge--caution',
  warning: 'settings-row__badge',
}

/**
 * アラートルールの一覧・新規作成・編集（名前・レベル・有効・しきい値などを PATCH でまとめて保存）・削除を行う設定パネル。
 * 一覧はイベント種別ガイドと同じ折りたたみ行で、行を展開して編集する。
 */
export function AlertRulesPanel({
  onError,
  active = true,
  evidenceSettings = null,
}: {
  onError: (msg: string) => void
  /** サブタブが表示中か。隠れたら削除の確認を取りやめにする */
  active?: boolean
  /** 発火時の材料の設定（`/api/config` の `alert_evidence`）。説明の数と、全体の停止に使う */
  evidenceSettings?: AlertEvidenceSettings | null
}) {
  const { confirm, dialog: confirmDialog } = useConfirmDialog(active)
  // 追加・変更・削除・インポートは admin だけ。エクスポートは operator 以上で、viewer には出さない
  // （閲覧・詳細の展開は全ロール）
  const { hasRole } = useAuth()
  const canEdit = hasRole('admin')
  const canExport = hasRole('operator')
  const fetchList = useCallback(async () => {
    const data = await apiGet<unknown>('/api/alerts/rules')
    const parsed = alertRuleRowSchema.array().parse(data)
    return parsed as AlertRule[]
  }, [])

  const { list: rules, updateList, loading, load: fetchRules } = useSettingsListFetch({
    onError,
    fetchList,
  })

  const [newName, setNewName] = useState('')
  const [newType, setNewType] = useState<AlertRuleType>('event_score')
  const [newAlertLevel, setNewAlertLevel] = useState<AlertLevel>('warning')
  const [newThreshold, setNewThreshold] = useState(60)
  const [newPatternIds, setNewPatternIds] = useState<string[]>([])
  const [newCooldown, setNewCooldown] = useState(10)
  const [newGrouping, setNewGrouping] = useState<AlertRuleGrouping>('host')
  const [newKeyBy, setNewKeyBy] = useState<AlertRuleKeyBy>('event_type')
  const [newCaptureEvidence, setNewCaptureEvidence] = useState(false)
  const [newTargets, setNewTargets] = useState<NotifyTargets>(null)
  const [webhooks, setWebhooks] = useState<AlertWebhooks>({ status: 'loading' })
  const [newDurations, setNewDurations] = useState<DurationTexts>({ for_minutes: '', resolve_minutes: '' })
  const [newStates, setNewStates] = useState<StateValues>(NO_STATE)
  const [newExcludedTypes, setNewExcludedTypes] = useState('')
  const [newCandidate, setNewCandidate] = useState('')
  /** 追加でサーバーが断った条件（`addErrors` の理由を付ける条件）。 */
  const [addRejected, setAddRejected] = useState<string[]>([])
  /** 今の追加の欄の値（応答を待つ間に変わったかを確かめる）。 */
  const latestAdd = useRef({ type: newType, values: { ...newDurations, ...newStates, exclude_event_types: newExcludedTypes } })
  useEffect(() => {
    latestAdd.current = { type: newType, values: { ...newDurations, ...newStates, exclude_event_types: newExcludedTypes } }
  }, [newType, newDurations, newStates, newExcludedTypes])
  const [adding, setAdding] = useState(false)
  const addForm = useRef<HTMLFormElement>(null)
  /** 行の保存で受けた、欄の理由にできる 422。送った値のままの間だけ出す（直せば消える）。 */
  const [rowServerErrors, setRowServerErrors] = useState<Record<string, { sent: ConfigValues; errors: FieldErrors<ConfigField>; rejected: string[] } | null>>({})
  /** 行の、除く種別の候補の欄の文字。残したまま保存しようとしたら `refused` にして理由を出す。 */
  const [rowCandidates, setRowCandidates] = useState<Record<string, { text: string; refused: boolean }>>({})
  /** 読み込みで材料の保存が切り替わったルールの数の文（次のファイルを選んだときに消す）。 */
  const [importNote, setImportNote] = useState<string | null>(null)
  const stopped = evidenceStopped(evidenceSettings)
  const [patterns, setPatterns] = useState<EventPattern[]>([])
  const [patternLoadFailed, setPatternLoadFailed] = useState(false)
  const needsPatterns = newType === 'event_pattern' || rules.some((rule) => rule.rule_type === 'event_pattern')
  /** 記録のあるイベントの種別（除く種別の候補）。読めなければ候補を出さない（手では書ける）。 */
  const [eventTypes, setEventTypes] = useState<string[]>([])
  const loadingEventTypes = useRef(false)
  const patternTitles = new Map(patterns.map(({ id, title }) => [id, title]))
  const [newMetricKey, setNewMetricKey] = useState<string>(DEFAULT_ALERT_METRIC_KEY)
  /** 行ごとの編集中の値（持ち方と、読み直したときの比べ方は `alertRuleDrafts.ts`）。 */
  const [drafts, setDrafts] = useState<AlertRuleDrafts>({})
  const [busyRows, setBusyRows] = useState<ReadonlySet<string>>(() => new Set())
  const [metricKeyOptions, setMetricKeyOptions] = useState<string[]>([...KNOWN_METRIC_KEYS])

  useEffect(() => {
    void apiGet<{ metrics?: MetricCatalogDefinition[] }>('/api/metrics/catalog')
      .then((data) => {
        const definitions = Array.isArray(data.metrics) ? data.metrics : []
        installMetricCatalog(definitions)
        setMetricKeyOptions(mergeMetricKeyOptions([]))
      })
      .catch(() => undefined)
  }, [])

  useEffect(() => {
    let live = true
    void apiGet<unknown>('/api/alerts/webhooks')
      .then((data) => {
        const items = alertWebhooksSchema.parse(data)
        if (live) setWebhooks({ status: 'ready', items })
      })
      .catch(() => {
        if (live) setWebhooks({ status: 'error' })
      })
    return () => { live = false }
  }, [])

  useEffect(() => {
    if (!needsPatterns) return
    let live = true
    void apiGet<unknown>('/api/event-patterns')
      .then((data) => {
        const catalog = eventPatternsResponseSchema.parse(data)
        if (live) {
          setPatterns(catalog)
          setPatternLoadFailed(false)
        }
      })
      .catch(() => {
        if (live) setPatternLoadFailed(true)
      })
    return () => { live = false }
  }, [needsPatterns])

  /** 除く種別の欄を開く操作のたびに呼ぶ。候補が空のときだけ読む（前に読めなかったときは、ここでやり直す）。 */
  const loadEventTypes = () => {
    if (!canEdit || eventTypes.length > 0 || loadingEventTypes.current) return
    loadingEventTypes.current = true
    // 500 は API の上限（新しく起きた順）。
    void apiGet<{ event_types?: unknown }>('/api/events/event-types?limit=500')
      .then((data) => {
        setEventTypes(asArray<unknown>(data.event_types).filter((type) => typeof type === 'string'))
      })
      .catch(() => undefined)
      .finally(() => { loadingEventTypes.current = false })
  }

  const {
    overwriteExisting, setOverwriteExisting,
    deleteNotInImport, setDeleteNotInImport,
    exportToFile, fileInputRef, onImportFileChange, openImportFilePicker,
  } = useSettingsJsonImportExport({
    exportFilenamePrefix: 'vea-alert-rules',
    buildExportPayload: () => buildAlertRulesExportPayload(rules),
    fileSchema: alertRulesFileSchema,
    getImportItemCount: (file) => file.rules.length,
    buildImportRequestBody: (file, options) => ({
      overwrite_existing: options.overwriteExisting,
      delete_rules_not_in_import: options.deleteNotInImport,
      rules: file.rules,
    }),
    importPath: '/api/alerts/rules/import',
    importResponseSchema: alertRulesImportResponseSchema,
    destructiveMessages: ALERT_RULES_DESTRUCTIVE_IMPORT_MESSAGES,
    confirm,
    formatFileParseError: formatAlertRulesFileParseError,
    formatImportApiError: formatAlertRulesImportApiError,
    // 前の読み込みの結果の文は、ファイルを選んだ時点で消す（下の input の onChange）。
    onError: (msg) => onError(msg ?? ''),
    onImportResult: (response) => {
      const counts = alertRulesImportResponseSchema.parse(response)
      setImportNote([
        importEvidenceNote(counts.capture_evidence_enabled, counts.capture_evidence_disabled),
        importUnknownTargetsNote(counts.unknown_notify_targets),
      ].filter(Boolean).join(' ') || null)
    },
    onImportComplete: fetchRules,
  })

  const addErrors = useFieldErrors(ADD_FIELDS)

  /** 欄に結び付けられない（値が変わった・ほかの欄を操作している）ときに、理由を上の帯に出す。 */
  const reportConfigErrors = (prefix: string, errors: FieldErrors<ConfigField>) => {
    const field = CONFIG_FIELDS.find((name) => errors[name])
    if (field) onError(`${prefix}${CONFIG_FIELD_LABELS[field]}: ${errors[field]}`)
  }

  const handleAdd = async (e: React.FormEvent) => {
    e.preventDefault()
    if (adding) return
    const errors = validateAlertRuleAdd({
      name: newName,
      type: newType,
      metricKey: newMetricKey,
      threshold: newThreshold,
      cooldown: newCooldown,
      durations: newDurations,
      states: newStates,
      excludedTypes: newExcludedTypes,
      candidate: newCandidate,
    })
    if (addErrors.show(errors)) return
    setAdding(true)
    const sent: ConfigValues = { ...newDurations, ...newStates, exclude_event_types: newExcludedTypes }
    const unchanged = () => latestAdd.current.type === newType && sameConfigValues(latestAdd.current.values, sent)
    try {
      let config: AlertRuleDraftSource['config']
      switch (newType) {
        case 'event_score':
          config = { threshold: newThreshold, cooldown_minutes: 10 }
          // 種別ごと（既定）のときは送らない（今までのルールと同じ設定にする）。
          if (newKeyBy === 'entity') config.key_by = 'entity'
          break
        case 'metric_threshold':
          config = { metric_key: newMetricKey.trim(), threshold: newThreshold }
          for (const field of DURATION_FIELDS) config = setDuration(config, field, newDurations[field])
          break
        case 'event_pattern':
          config = { pattern_ids: newPatternIds, cooldown_minutes: newCooldown }
          // ホストごと（既定）のときは送らない（今までのルールと同じ設定にする）。
          if (newGrouping === 'shared') config.grouping = 'shared'
          break
        case 'entity_state':
          config = setStateConfig({}, newStates)
          break
        case 'baseline_unusual':
          config = setExcludedTypes({}, newExcludedTypes)
          break
      }
      // 入れたときだけ送る（既定はオフ。送らなければ今までのルールと同じ設定）。
      if (newCaptureEvidence) config.capture_evidence = true

      await apiPost('/api/alerts/rules', {
        name: newName.trim(),
        rule_type: newType,
        alert_level: newAlertLevel,
        config,
        // 選んだときだけ送る（送らなければ未設定 = メールだけ）。
        ...(newTargets === null ? {} : { notify_targets: newTargets }),
      }, undefined, timeoutSignal(ADD_TIMEOUT_MS))
      // 条件を戻すと日数と重さの欄が消える。そこにフォーカスがあれば、ルール名へ移す（ほかの場所からは奪わない）。
      const hidden = [addErrors.fieldId('expiry_days'), addErrors.fieldId('sensor_level')]
      if (unchanged() && hidden.includes(document.activeElement?.id ?? '')) {
        document.getElementById(addErrors.fieldId('name'))?.focus()
      }
      // 応答を待つ間に打った値（次のルール）は消さない。
      setNewName((current) => (current === newName ? '' : current))
      setNewKeyBy((current) => (current === newKeyBy ? 'event_type' : current))
      setNewCaptureEvidence((current) => (current === newCaptureEvidence ? false : current))
      setNewTargets((current) => (current === newTargets ? null : current))
      setNewDurations((current) => (current === newDurations ? { for_minutes: '', resolve_minutes: '' } : current))
      setNewStates((current) => (current === newStates ? NO_STATE : current))
      setNewExcludedTypes((current) => (current === newExcludedTypes ? '' : current))
      fetchRules()
    } catch (e) {
      const errors = configServerErrors(e, sent)
      if (e instanceof DOMException && e.name === 'TimeoutError') onError(new NetworkError(e, true).message)
      else if (!errors) onError(toErrorMessage(e))
      else if (unchanged()) {
        // 移る先の id は断られた条件に付くので、先に描く。
        flushSync(() => setAddRejected(rejectedConditions(e)))
        addErrors.show(errors, { focus: mayMoveFocus(addForm.current) })
        // 移らなかったとき（ほかの場所を操作している、サブタブが隠れている）は、上の帯でも知らせる。
        const first = CONFIG_FIELDS.find((field) => errors[field])
        if (first && document.activeElement?.id !== addErrors.fieldId(first)) reportConfigErrors('', errors)
      } else reportConfigErrors('', errors)
    } finally {
      setAdding(false)
    }
  }

  const handleDelete = async (rule: AlertRule) => {
    const ok = await confirm({
      title: 'アラートルールの削除',
      message: (
        <>
          <p>アラートルール「{rule.name}」を削除しますか？</p>
          <p>このルールで発火中のアラート、通知履歴、待機中の通知も削除されます。インシデントに紐付けたアラートは残ります。送信を始めた通知は取り消せません。この操作は元に戻せません。</p>
        </>
      ),
      confirmLabel: '削除する',
      danger: true,
    })
    if (!ok) return
    try {
      await apiDelete(`/api/alerts/rules/${rule.id}`)
      discardDraft(rule)
      fetchRules()
    } catch (e) {
      onError(toErrorMessage(e))
    }
  }

  const updateDraft = (rule: AlertRule, patch: Partial<EditDraft>) => {
    setDrafts((prev) => applyAlertRuleEdit(prev, rule, patch))
  }

  const discardDraft = (rule: AlertRule) => {
    setDrafts((prev) => discardAlertRuleDraft(prev, rule))
  }

  const setRuleBusy = (key: string, busy: boolean) => {
    setBusyRows((prev) => {
      const next = new Set(prev)
      if (busy) next.add(key)
      else next.delete(key)
      return next
    })
  }

  // 一覧を読み直すたびに下書きと比べ直す（消えたルールの下書きを捨て、競合に印を付ける）。
  useEffect(() => {
    setDrafts((prev) => reconcileAlertRuleDrafts(prev, rules))
    // 候補の欄を出していない行（種類が変わった・消えた）の文字は捨てる。
    const shown = new Set(rules.filter((rule) => rule.rule_type === 'baseline_unusual').map(draftKey))
    setRowCandidates((prev) => (
      Object.keys(prev).every((key) => shown.has(key)) ? prev : Object.fromEntries(Object.entries(prev).filter(([key]) => shown.has(key)))
    ))
  }, [rules])

  /** 読み直せたときに、競合した行の下書きを捨てる。 */
  const handleDiscardConflict = async (rule: AlertRule) => {
    const key = draftKey(rule)
    if (busyRows.has(key)) return
    setRuleBusy(key, true)
    try {
      await fetchRules(() => {
        discardDraft(rule)
        setRowCandidates((prev) => ({ ...prev, [key]: { text: '', refused: false } }))
      })
    } finally {
      setRuleBusy(key, false)
    }
  }

  const isDraftChanged = (rule: AlertRule, draft: EditDraft): boolean => {
    if (draft.name.trim() !== rule.name) return true
    if (draft.alert_level !== rule.alert_level) return true
    if (draft.is_enabled !== rule.is_enabled) return true
    if (rule.rule_type === 'event_pattern' && !samePatternIds(rule.config.pattern_ids ?? [], draft.pattern_ids)) return true
    if (rule.rule_type === 'event_pattern' && groupingOf(rule.config) !== draft.grouping) return true
    if (rule.rule_type === 'event_score' && keyByOf(rule) !== draft.key_by) return true
    if (capturesEvidence(rule.config) !== draft.capture_evidence) return true
    if (!sameTargets(rule.notify_targets ?? null, draft.notify_targets)) return true
    if (rule.rule_type === 'entity_state') return !sameStateValues(editValuesFromRule(rule), draft)
    if (rule.rule_type === 'baseline_unusual') return !sameExcludedTypes(editValuesFromRule(rule).exclude_event_types, draft.exclude_event_types)
    if (rule.rule_type !== 'event_pattern' && Number(rule.config.threshold ?? 0) !== draft.threshold) return true
    if (rule.rule_type === 'metric_threshold') {
      const stored = editValuesFromRule(rule)
      return stored.metric_key !== draft.metric_key || DURATION_FIELDS.some((field) => !sameDuration(stored[field], draft[field]))
    }
    return Number(rule.config.cooldown_minutes ?? 10) !== draft.cooldown_minutes
  }

  /** 行の欄に理由を出して移る。ほかの場所を操作しているか、行が閉じて移れないときは、上の帯でも知らせる。 */
  const showRowConfigErrors = (rule: AlertRule, sent: ConfigValues, errors: FieldErrors<ConfigField>, rejected: string[]) => {
    const key = draftKey(rule)
    flushSync(() => {
      setRowServerErrors((prev) => ({ ...prev, [key]: { sent, errors, rejected } }))
      // 保存の間は条件の欄が無効で、フォーカスを移せない。
      setRuleBusy(key, false)
    })
    const first = CONFIG_FIELDS.find((field) => errors[field])
    const target = first && document.getElementById(rowFieldId(key, first))
    if (target && mayMoveFocus(target.closest('li'))) target.focus()
    if (!target || document.activeElement !== target) reportConfigErrors(`${rule.name} の`, errors)
  }

  const handleSaveEdit = async (rule: AlertRule) => {
    const key = draftKey(rule)
    const entry = drafts[key]
    if (!entry || entry.conflict || entry.baseRevision !== rule.revision || busyRows.has(key)) return
    const edits = entry.edits
    const draft = draftValues(rule, entry)
    const nextName = draft.name.trim()
    if (!nextName) {
      onError('ルール名は必須です。')
      return
    }
    if (rule.rule_type !== 'event_pattern' && !Number.isFinite(draft.threshold)) {
      onError('しきい値には数値を入力してください。')
      return
    }

    if (rule.rule_type === 'event_pattern' && edits.cooldown_minutes !== undefined
      && (!Number.isInteger(draft.cooldown_minutes) || draft.cooldown_minutes < 1)) {
      onError('再通知間隔は 1 以上の整数を入力してください。')
      return
    }

    // 変えた項目だけを送る（変えていない項目まで送ると、編集中に読み直した値を古い値で戻してしまう）。
    const body: Record<string, unknown> = { revision: entry.baseRevision }
    if (edits.name !== undefined) body.name = nextName
    if (edits.alert_level !== undefined) body.alert_level = edits.alert_level
    if (edits.is_enabled !== undefined) body.is_enabled = edits.is_enabled
    // null（未設定に戻す）も送る。触っていなければ送らず、サーバーが今の値を保つ。
    if (edits.notify_targets !== undefined) body.notify_targets = edits.notify_targets
    let nextConfig: AlertRule['config'] = { ...rule.config }
    let configEdited = false
    if (edits.threshold !== undefined) {
      nextConfig.threshold = edits.threshold
      configEdited = true
    }
    if (rule.rule_type === 'metric_threshold' && edits.metric_key !== undefined) {
      nextConfig.metric_key = edits.metric_key.trim()
      configEdited = true
    }
    if (rule.rule_type === 'metric_threshold') {
      const stored = editValuesFromRule(rule)
      for (const field of DURATION_FIELDS) {
        if (sameDuration(stored[field], draft[field])) continue
        nextConfig = setDuration(nextConfig, field, draft[field])
        configEdited = true
      }
    } else {
      // 前の版で入った時間のキーは、ほかの種類では効かず、残すと 422 になる。欄が無いので、設定を送るときに外す。
      for (const field of DURATION_FIELDS) delete nextConfig[field]
    }
    // key_by（Issue #576 の PR B2b）も同じ。前の版で入った使えない値と、イベントスコア以外の種類の key_by を外す。
    if (!hasUsableKeyBy(rule)) delete nextConfig.key_by
    // 除く種別も、ほかの種類では外す。平常との比較では使えない値だけを外し、変えたときだけ入れ替える。
    if (rule.rule_type !== 'baseline_unusual') delete nextConfig.exclude_event_types
    else {
      nextConfig = dropUnusableExcludedTypes(nextConfig)
      if (!sameExcludedTypes(editValuesFromRule(rule).exclude_event_types, draft.exclude_event_types)) {
        nextConfig = setExcludedTypes(nextConfig, draft.exclude_event_types)
        configEdited = true
      }
    }
    // 状態の条件も、ほかの種類に残っていると 422 になる。
    if (rule.rule_type !== 'entity_state') {
      delete nextConfig.conditions
      delete nextConfig.expiry_days
      delete nextConfig.sensor_level
    } else {
      if (!sameStateValues(editValuesFromRule(rule), draft)) {
        nextConfig = setStateConfig(nextConfig, draft)
        configEdited = true
      }
      nextConfig = dropUnusedStateKeys(nextConfig, draft.conditions)
    }
    // 変えたときだけ送る（上で使えない値を外した後に入れる）。種別ごとに戻したときは、新規作成と同じくキーを消す。
    if (rule.rule_type === 'event_score' && edits.key_by !== undefined) {
      if (edits.key_by === 'entity') nextConfig.key_by = 'entity'
      else delete nextConfig.key_by
      configEdited = true
    }
    if (rule.rule_type !== 'metric_threshold' && edits.cooldown_minutes !== undefined) {
      nextConfig.cooldown_minutes = edits.cooldown_minutes
      configEdited = true
    }
    if (rule.rule_type === 'event_pattern' && edits.pattern_ids !== undefined) {
      nextConfig.pattern_ids = edits.pattern_ids
      configEdited = true
    }
    // 変えたときだけ送る（grouping の無いルールを開いて保存しても、勝手に付けない）。ホストごとに戻したときは、
    // 新規作成と同じくキーを消す（既定の値をエクスポートに残さない）。
    if (rule.rule_type === 'event_pattern' && edits.grouping !== undefined) {
      if (edits.grouping === 'shared') nextConfig.grouping = 'shared'
      else delete nextConfig.grouping
      configEdited = true
    }
    // チェックを変えたときだけ true / false を送る（外すときは false。欄の無い config では、サーバーが今の値を
    // 保つ）。変えていなければキーを消す。今の値を写して送ると、触っていない変更が監査の記録に残る。
    // 外して戻したときは、下書きが項目ごと消している（applyAlertRuleEdit）。
    if (edits.capture_evidence !== undefined) {
      nextConfig.capture_evidence = edits.capture_evidence
      configEdited = true
    } else {
      delete nextConfig.capture_evidence
    }
    if (configEdited) {
      // 設定を送ると、触っていない時間・条件・日数・除く種別も確かめられて 422 になる。名前などだけの変更では送らないので、止めない。
      const errors: FieldErrors<ConfigField> = rule.rule_type === 'metric_threshold' ? durationErrors(draft)
        : rule.rule_type === 'entity_state' ? stateErrors(draft)
        : rule.rule_type === 'baseline_unusual' ? rowBaselineErrors(rule, draft) : {}
      const invalid = CONFIG_FIELDS.find((field) => errors[field])
      if (invalid) {
        document.getElementById(rowFieldId(key, invalid))?.focus()
        return
      }
      body.config = nextConfig
    }
    if (rule.rule_type === 'baseline_unusual' && rowCandidates[key]?.text.trim()) {
      flushSync(() => setRowCandidates((prev) => ({ ...prev, [key]: { ...prev[key], refused: true } })))
      document.getElementById(rowFieldId(key, CANDIDATE_FIELD))?.focus()
      return
    }

    setRowServerErrors((prev) => ({ ...prev, [key]: null }))
    setRuleBusy(key, true)
    try {
      const response = await apiPatch<unknown>(`/api/alerts/rules/${rule.id}`, body)
      const saved = alertRuleRowSchema.parse(response) as AlertRule
      updateList((rows) => rows.map((row) => (
        row.id === rule.id && row.revision === rule.revision ? saved : row
      )))
      discardDraft(rule)
      await fetchRules()
    } catch (e) {
      if (e instanceof ApiError && (e.status === 404 || (e.status === 409 && e.errorCode === 'alert_rule_stale'))) {
        setDrafts((prev) => markAlertRuleDraftConflict(prev, rule))
      } else {
        const errors = configServerErrors(e, draft)
        const notice = baselineServerNotice(e)
        if (errors) showRowConfigErrors(rule, draft, errors, rejectedConditions(e))
        else onError(notice ? `${rule.name}: ${notice}` : toErrorMessage(e))
      }
    } finally {
      setRuleBusy(key, false)
    }
  }

  if (loading) return <div className="loading">アラートルールを読み込み中…</div>

  return (
    <div className="panel alert-rules-panel">
      <p className="hint">
        イベントのスコア・メトリクス・障害パターン・状態と期限・平常との比較のルールをサーバーに保存します。有効にしたルールだけを判定します。
      </p>
      {canExport && (
        <>
          <h2>{canEdit ? 'エクスポート・インポート' : 'エクスポート'}</h2>
          <p className="hint">
            {canEdit
              ? 'アラートルールを JSON 形式でエクスポート・インポートできます。下の「インポート時のオプション」は、「ファイルからインポート」の場合にのみ適用されます。'
              : 'アラートルールを JSON 形式でエクスポートできます。'}
          </p>
          {canEdit && (
            <>
              <fieldset className="score-rules-import-options">
                <legend className="score-rules-import-options__legend">インポート時のオプション</legend>
                <div className="form-grid score-rules-import-options__grid">
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={overwriteExisting}
                      onChange={(event) => setOverwriteExisting(event.target.checked)}
                      aria-label="既存の同一ルール名を上書き"
                    />
                    既存の同一ルール名を上書き
                  </label>
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={deleteNotInImport}
                      onChange={(event) => setDeleteNotInImport(event.target.checked)}
                      aria-label="ファイルに含まれないアラートルールを削除"
                    />
                    ファイルに含まれないアラートルールを削除
                  </label>
                </div>
              </fieldset>
            </>
          )}
          {importNote && <p className="hint" role="status">{importNote}</p>}
          <div className="score-rules-file-actions">
            <button type="button" className="btn btn--gray" onClick={exportToFile}>
              ファイルにエクスポート
            </button>
            {canEdit && (
              <>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept="application/json,.json"
                  className="hidden-file-input"
                  aria-label="アラートルール JSON を選択"
                  onChange={(event) => {
                    // 選んだ時点で前の結果の文を消す（読めないファイルや取り消しで送らないときも残さない）。
                    setImportNote(null)
                    void onImportFileChange(event)
                  }}
                />
                <button
                  type="button"
                  className="btn btn--filled"
                  onClick={() => openImportFilePicker()}
                >
                  ファイルからインポート
                </button>
              </>
            )}
          </div>
        </>
      )}

      {canEdit && (
        <>
          <h2>追加</h2>
          {/* スコアルール・イベント種別ガイドと同じく、見出しの下にフォームを常に出す。 */}
          <form ref={addForm} className="alert-rules-add-form" noValidate onSubmit={handleAdd}>
            <div className="form-grid alert-rules-form">
              <div className="form-grid__field">
                <label>
                  ルール名
                  <input
                    {...addErrors.fieldProps('name')}
                    type="text"
                    value={newName}
                    onChange={(e) => {
                      setNewName(e.target.value)
                      addErrors.clear('name')
                    }}
                    placeholder="例: 高負荷CPUアラート"
                    required
                  />
                </label>
                {addErrors.fieldError('name')}
              </div>
              <label>
                タイプ
                <select
                  value={newType}
                  onChange={(e) => {
                    setNewType(e.target.value as AlertRuleType)
                    setNewCandidate('')
                    if (e.target.value === 'baseline_unusual') loadEventTypes()
                    // 種別で出し入れされる欄の理由だけを消す（ルール名の理由は残す）
                    addErrors.clear('metric_key')
                    addErrors.clear('cooldown')
                    addErrors.clear('threshold')
                    for (const field of CONFIG_FIELDS) addErrors.clear(field)
                    addErrors.clear(CANDIDATE_FIELD)
                  }}
                >
                  {RULE_TYPES.map((type) => (
                    <option key={type} value={type}>{RULE_TYPE_LABELS[type]}</option>
                  ))}
                </select>
              </label>
              <label>
                レベル
                <select
                  value={newAlertLevel}
                  onChange={(e) => setNewAlertLevel(e.target.value as AlertLevel)}
                  title="クリティカル: すぐ対処 / エラー: 対処必須 / 警告: 検討"
                >
                  <option value="critical">{ALERT_LEVEL_LABELS.critical}</option>
                  <option value="error">{ALERT_LEVEL_LABELS.error}</option>
                  <option value="warning">{ALERT_LEVEL_LABELS.warning}</option>
                </select>
              </label>

              {newType === 'metric_threshold' && (
                <div className="form-grid__field">
                  <label>
                    メトリクスキー
                    <input
                      {...addErrors.fieldProps('metric_key')}
                      type="text"
                      list="alert-metric-key-options"
                      value={newMetricKey}
                      onChange={(e) => {
                        setNewMetricKey(e.target.value)
                        addErrors.clear('metric_key')
                      }}
                      placeholder={DEFAULT_ALERT_METRIC_KEY}
                      required
                    />
                  </label>
                  {addErrors.fieldError('metric_key')}
                </div>
              )}

              {newType === 'event_pattern' ? (
                <>
                  <div className="form-grid__field">
                    <label>
                      再通知間隔（分）
                      <input
                        {...addErrors.fieldProps('cooldown')}
                        type="number"
                        min={1}
                        step={1}
                        value={newCooldown}
                        onChange={(e) => {
                          setNewCooldown(Number(e.target.value))
                          addErrors.clear('cooldown')
                        }}
                        required
                      />
                    </label>
                    {addErrors.fieldError('cooldown')}
                  </div>
                  <GroupingSelect value={newGrouping} onChange={setNewGrouping} />
                  <PatternSelection catalog={patternTitles} selected={newPatternIds} onChange={setNewPatternIds} />
                </>
              ) : newType === 'entity_state' ? (
                <AlertRuleStateFields
                  values={newStates}
                  errors={addErrors.errors}
                  rejected={addRejected}
                  fieldId={addErrors.fieldId}
                  onChange={(patch) => {
                    setNewStates((prev) => ({ ...prev, ...patch }))
                    for (const field of STATE_FIELDS) if (field in patch) addErrors.clear(field)
                  }}
                />
              ) : newType === 'baseline_unusual' ? (
                <AlertRuleBaselineFields
                  value={newExcludedTypes}
                  error={addErrors.errors.exclude_event_types}
                  candidate={newCandidate}
                  candidateError={addErrors.errors[CANDIDATE_FIELD]}
                  fieldId={addErrors.fieldId}
                  listId={EVENT_TYPE_OPTIONS_ID}
                  onChange={(text) => {
                    setNewExcludedTypes(text)
                    addErrors.clear('exclude_event_types')
                  }}
                  onCandidateChange={(text) => {
                    setNewCandidate(text)
                    addErrors.clear(CANDIDATE_FIELD)
                  }}
                />
              ) : (
                <div className="form-grid__field">
                  <label>
                    しきい値
                    <input
                      {...addErrors.fieldProps('threshold')}
                      type="number"
                      value={newThreshold}
                      onChange={(e) => {
                        setNewThreshold(Number(e.target.value))
                        addErrors.clear('threshold')
                      }}
                      required
                    />
                  </label>
                  {addErrors.fieldError('threshold')}
                </div>
              )}
              {newType === 'metric_threshold' && (
                <AlertRuleDurationFields
                  values={newDurations}
                  errors={addErrors.errors}
                  fieldId={addErrors.fieldId}
                  onChange={(field, text) => {
                    setNewDurations((prev) => ({ ...prev, [field]: text }))
                    addErrors.clear(field)
                  }}
                />
              )}
              {newType === 'event_score' && <AlertRuleKeyByField value={newKeyBy} onChange={setNewKeyBy} />}
              <AlertRuleEvidenceField
                checked={newCaptureEvidence}
                ruleType={newType}
                byEntity={newType === 'event_score' && newKeyBy === 'entity'}
                settings={evidenceSettings}
                onChange={setNewCaptureEvidence}
              />
              <AlertRuleTargetsField value={newTargets} stored={null} webhooks={webhooks} onChange={setNewTargets} />
            </div>

            <button type="submit" className="btn btn--filled" disabled={adding}>
              {adding ? '追加中…' : '追加'}
            </button>
            <p className="visually-hidden" aria-live="polite">{adding ? 'アラートルールを追加しています…' : ''}</p>
          </form>
        </>
      )}

      {needsPatterns && patternLoadFailed && <p className="hint" role="status">障害パターンの一覧を取得できませんでした。</p>}

      <h2>一覧</h2>
      {/* 追加のフォームの一部に見えないよう、一覧の見出しの下に出す。 */}
      {stopped && rules.some((rule) => capturesEvidence(rule.config)) && (
        <p className="hint alert-rule-evidence__stopped">{EVIDENCE_STOPPED_TEXT}</p>
      )}
      {rules.length > 0 && (
        <p className="hint settings-list__hint">
          {canEdit
            ? '行をクリックすると展開され、内容の編集・保存・削除を行えます。'
            : '行をクリックすると展開され、内容を確認できます。'}
        </p>
      )}
      <datalist id="alert-metric-key-options">
        {metricKeyOptions.map((key) => (
          <option key={key} value={key} />
        ))}
      </datalist>
      <datalist id={EVENT_TYPE_OPTIONS_ID}>
        {eventTypes.map((type) => (
          <option key={type} value={type} />
        ))}
      </datalist>
      {rules.length === 0 ? (
        <p className="hint">ルールが設定されていません。</p>
      ) : (
        <ul className="settings-list alert-rules-list">
          {rules.map((r) => {
            const key = draftKey(r)
            const entry = drafts[key]
            const draft = draftValues(r, entry)
            const conflict = entry?.conflict ?? false
            const busy = busyRows.has(key)
            const serverError = rowServerErrors[key]
            const shownServerErrors = serverError && sameConfigValues(serverError.sent, draft) ? serverError.errors : {}
            const editable = canEdit && !busy
            const changed = isDraftChanged(r, draft)
            const level = r.alert_level as AlertLevel
            const typeLabel = RULE_TYPE_LABELS[r.rule_type]
            const captures = capturesEvidence(r.config)
            const targets = r.notify_targets ?? null
            const targetsText = targetsSummary(targets, webhooks)
            const evidenceLabel = stopped ? '材料を保存（全体で停止中）' : '材料を保存'
            let condition: string
            switch (r.rule_type) {
              case 'event_score':
                condition = `スコア ${r.config.threshold} 以上`
                if (keyByOf(r) === 'entity') condition += '・対象ごと'
                break
              case 'metric_threshold':
                condition = `${r.config.metric_key} ≥ ${r.config.threshold}${durationSummary(r.config)}`
                break
              case 'event_pattern':
                condition = r.config.pattern_ids?.map((id) => patternTitles.get(id) ?? id).join('、') || 'すべてのパターン'
                if (groupingOf(r.config) === 'shared') condition += '・まとめて通知'
                break
              case 'entity_state':
                condition = stateSummary(r.config)
                break
              case 'baseline_unusual':
                condition = baselineSummary(r.config.exclude_event_types)
                break
            }
            return (
              <SettingsListRow
                key={r.id}
                title={r.name}
                badges={
                  <>
                    <span className={ALERT_LEVEL_BADGE_CLASS[level]}>{ALERT_LEVEL_LABELS[level]}</span>
                    <span className="settings-row__badge">{typeLabel}</span>
                    {r.is_enabled ? null : <span className="settings-row__badge">無効</span>}
                    {captures ? <span className="settings-row__badge">{evidenceLabel}</span> : null}
                    {conflict ? (
                      <span className="settings-row__badge settings-row__badge--caution">ほかの操作で変更あり</span>
                    ) : null}
                    <span className="settings-row__badge alert-rule-targets-badge">{targetsText}</span>
                  </>
                }
                preview={condition}
                onOpen={r.rule_type === 'baseline_unusual' ? loadEventTypes : undefined}
                ariaLabel={`${r.name}、${ALERT_LEVEL_LABELS[level]}、${typeLabel}、${r.is_enabled ? '有効' : '無効'}${captures ? `、${evidenceLabel}` : ''}${isMailOnly(targets) ? '' : `、${targetsText}`}${conflict ? '、ほかの操作で変更あり' : ''}`}
              >
                <div className="settings-row__fields">
                  <label>
                    ルール名
                    <input
                      type="text"
                      value={draft.name}
                      readOnly={!editable}
                      onChange={(e) => updateDraft(r, { name: e.target.value })}
                      aria-label={`${r.name} のルール名`}
                    />
                  </label>
                  <label>
                    レベル
                    <select
                      value={draft.alert_level}
                      disabled={!editable}
                      onChange={(e) => updateDraft(r, { alert_level: e.target.value as AlertLevel })}
                      aria-label={`${r.name} のアラートレベル`}
                      title="クリティカル: すぐ対処 / エラー: 対処必須 / 警告: 検討"
                    >
                      <option value="critical">{ALERT_LEVEL_LABELS.critical}</option>
                      <option value="error">{ALERT_LEVEL_LABELS.error}</option>
                      <option value="warning">{ALERT_LEVEL_LABELS.warning}</option>
                    </select>
                  </label>
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={draft.is_enabled}
                      disabled={!editable}
                      onChange={(e) => updateDraft(r, { is_enabled: e.target.checked })}
                      aria-label={`${r.name} を有効にする`}
                    />
                    有効（判定の対象にする）
                  </label>
                  {r.rule_type === 'entity_state' && (
                    <AlertRuleStateFields
                      values={draft}
                      stored={editValuesFromRule(r).conditions}
                      errors={{ ...shownServerErrors, ...stateErrors(draft, editValuesFromRule(r), canEdit) }}
                      rejected={serverError?.rejected}
                      fieldId={(field) => rowFieldId(key, field)}
                      ruleName={r.name}
                      ruleEnabled={draft.is_enabled}
                      disabled={!editable}
                      onChange={(patch) => updateDraft(r, patch)}
                    />
                  )}
                  {r.rule_type === 'baseline_unusual' && (
                    <AlertRuleBaselineFields
                      value={draft.exclude_event_types}
                      stored={storedExcludedTypes(r.config.exclude_event_types)}
                      error={rowBaselineErrors(r, draft).exclude_event_types ?? shownServerErrors.exclude_event_types}
                      liveError={!!rowBaselineErrors(r, draft).exclude_event_types}
                      candidate={rowCandidates[key]?.text ?? ''}
                      candidateError={rowCandidates[key]?.refused ? CANDIDATE_LEFT_MESSAGE : undefined}
                      fieldId={(field) => rowFieldId(key, field)}
                      listId={EVENT_TYPE_OPTIONS_ID}
                      ruleName={r.name}
                      ruleEnabled={draft.is_enabled}
                      canEdit={canEdit}
                      busy={busy}
                      onChange={(exclude_event_types) => updateDraft(r, { exclude_event_types })}
                      onCandidateChange={(text) => setRowCandidates((prev) => ({ ...prev, [key]: { text, refused: false } }))}
                    />
                  )}
                  {(r.rule_type === 'event_score' || r.rule_type === 'metric_threshold') && (
                    <label>
                      しきい値
                      <input
                        type="number"
                        value={draft.threshold}
                        readOnly={!editable}
                        onChange={(e) => updateDraft(r, { threshold: Number(e.target.value) })}
                        aria-label={`${r.name} のしきい値`}
                      />
                    </label>
                  )}
                  {r.rule_type === 'metric_threshold' ? (
                    <label>
                      メトリクスキー
                      <input
                        type="text"
                        list="alert-metric-key-options"
                        value={draft.metric_key}
                        readOnly={!editable}
                        onChange={(e) => updateDraft(r, { metric_key: e.target.value })}
                        aria-label={`${r.name} のメトリクスキー`}
                      />
                    </label>
                  ) : r.rule_type === 'entity_state' || r.rule_type === 'baseline_unusual' ? null : (
                    <label title={r.rule_type === 'event_pattern' ? '同じパターン・対象で再通知するまでの間隔' : COOLDOWN_NOTES[draft.key_by]}>
                      再通知間隔（分）
                      <input
                        type="number"
                        min={1}
                        value={draft.cooldown_minutes}
                        readOnly={!editable}
                        onChange={(e) => updateDraft(r, { cooldown_minutes: Number(e.target.value) })}
                        aria-label={r.rule_type === 'event_score'
                          ? `${r.name} の再通知間隔（分）。${COOLDOWN_NOTES[draft.key_by]}`
                          : `${r.name} の再通知間隔（分）`}
                      />
                    </label>
                  )}
                  {r.rule_type === 'event_pattern' && (
                    <GroupingSelect
                      value={draft.grouping}
                      ruleName={r.name}
                      disabled={!editable}
                      onChange={(grouping) => updateDraft(r, { grouping })}
                    />
                  )}
                  {r.rule_type === 'event_score' && (
                    <AlertRuleKeyByField
                      value={draft.key_by}
                      stored={keyByOf(r)}
                      ruleName={r.name}
                      disabled={!editable}
                      onChange={(key_by) => updateDraft(r, { key_by })}
                    />
                  )}
                  {r.rule_type === 'metric_threshold' && (
                    <AlertRuleDurationFields
                      values={draft}
                      errors={{
                        ...shownServerErrors,
                        ...durationErrors(draft, editValuesFromRule(r), canEdit),
                      }}
                      fieldId={(field) => rowFieldId(key, field)}
                      ruleName={r.name}
                      readOnly={!editable}
                      onChange={(field, text) => updateDraft(r, { [field]: text })}
                    />
                  )}
                  <AlertRuleEvidenceField
                    checked={draft.capture_evidence}
                    ruleType={r.rule_type}
                    byEntity={draft.key_by === 'entity'}
                    ruleName={r.name}
                    settings={evidenceSettings}
                    disabled={!editable}
                    onChange={(capture_evidence) => updateDraft(r, { capture_evidence })}
                  />
                  <AlertRuleTargetsField
                    value={draft.notify_targets}
                    stored={targets}
                    webhooks={webhooks}
                    ruleName={r.name}
                    disabled={!editable}
                    onChange={(notify_targets) => updateDraft(r, { notify_targets })}
                  />
                  {r.rule_type === 'event_pattern' && (
                    <PatternSelection
                      catalog={patternTitles}
                      selected={draft.pattern_ids}
                      ruleName={r.name}
                      disabled={!editable}
                      onChange={(pattern_ids) => updateDraft(r, { pattern_ids })}
                    />
                  )}
                </div>
                {canEdit && (
                  <>
                    <p className="hint edit-row-hint">
                      ルールのタイプは変更できません。変更する場合は、既存のルールを削除してから作成し直してください。
                    </p>
                    {conflict && (
                      <p className="hint alert-rules-conflict" role="alert">
                        編集中に、このルールがサーバー上で変更または削除されました。上書きを防ぐため保存できません。「編集を破棄して読み直す」を押して最新の内容を確認してください。
                      </p>
                    )}
                    <div className="settings-row__actions">
                      {conflict && (
                        <button type="button" className="btn btn--gray" disabled={busy} onClick={() => void handleDiscardConflict(r)}>
                          編集を破棄して読み直す
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn btn--filled"
                        disabled={!changed || conflict || busy || entry?.baseRevision !== r.revision}
                        onClick={() => void handleSaveEdit(r)}
                      >
                        保存
                      </button>
                      <button type="button" className="btn btn--danger" disabled={busy} onClick={() => void handleDelete(r)}>
                        削除
                      </button>
                    </div>
                  </>
                )}
              </SettingsListRow>
            )
          })}
        </ul>
      )}
      {confirmDialog}
    </div>
  )
}
