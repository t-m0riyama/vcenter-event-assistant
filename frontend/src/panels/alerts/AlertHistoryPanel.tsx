import { useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { beginNewAlertsView, NEW_ALERTS_KNOWN_EVENT } from '../../alerts/newAlertCount'
import { apiGet, apiPost, apiDelete } from '../../api'
import { useTimeZone } from '../../datetime/useTimeZone'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import type { IncidentLinkSource } from '../../api/incidents'
import { IncidentLinkButton, IncidentLinkDialogProvider } from '../incidents/IncidentLinkDialog'
import { useAuth } from '../../auth/useAuth'
import { alertStateLabel } from '../../alerts/alertStateLabel'
import { alertConditionText } from '../../alerts/stateConditions'
import { ListState } from '../../components/ListState'
import { Pagination } from '../../components/Pagination'
import { TimelineLink } from '../../components/TimelineLink'
import { EVENT_PAGE_SIZES } from '../../events/constants'
import { SEVERITY_LABELS } from '../../events/severityLabels'
import { useConfirmDialog } from '../../hooks/useConfirmDialog'
import { useListLoad, type ListQuery } from '../../hooks/useListLoad'
import { toErrorMessage } from '../../utils/errors'
import './AlertHistoryPanel.css'

type AlertLevel = 'critical' | 'error' | 'warning'

const ALERT_LEVEL_LABELS: Record<AlertLevel, string> = SEVERITY_LABELS

interface AlertHistory {
  id: number
  rule_id: number
  rule_name: string | null
  rule_type: string
  alert_level: AlertLevel
  state: string
  context_key: string
  notified_at: string
  /** 状態が変わった時刻。古いサーバの応答には無い。 */
  occurred_at?: string | null
  /** metric_threshold と event_pattern の行に入る。古いサーバの応答には無い。 */
  vcenter_id?: string | null
  entity_moid?: string | null
  entity_name?: string | null
  /** 障害パターンの共通の対象の鍵（Issue #573）の行だけ。そのとき entity_moid・entity_name は null。古いサーバの応答には無い。 */
  scope_kind?: string | null
  scope_value?: string | null
  /** 「クラスタ cl01」「デバイス naa.xxx」のような表示名。 */
  scope_name?: string | null
  /** 対象を列に持つ行（Issue #576）だけ。通知に出した表記と、イベントの種別か条件の ID、段。ほかの行ではキーが無い。 */
  target_label?: string | null
  condition?: string | null
  stage?: string | null
  /** 知らせなかった理由（Issue #576 の PR B2a）。普通の通知と、古いサーバの応答ではキーが無い。 */
  notify_reason?: string | null
  channel: string
  success: boolean | null
  error_message: string | null
  delivery_status: 'pending' | 'retrying' | 'succeeded' | 'failed' | 'skipped'
  attempt_count: number | null
  last_attempt_at: string | null
  next_attempt_at: string | null
  can_resolve: boolean
  /** 発火をどこにも知らせていないので、解消しても回復通知を送らない（Issue #576 の PR B2b）。ほかの行と、古いサーバの応答ではキーが無い。 */
  resolves_silently?: boolean
  /** 発火時の材料（Issue #577）の行。材料の行の無い通知は null。古いサーバの応答には、下の 4 つとも無い。 */
  evidence_snapshot_id?: string | null
  evidence_status?: 'pending' | 'partial' | 'complete' | 'failed' | 'skipped' | null
  /** ``skipped``・``failed`` の理由。``pending``・``partial`` では、やり直し中の直近の失敗。 */
  evidence_reason?: string | null
  /** インシデントに紐付けられるか（サーバが紐付けと同じ条件で返す）。 */
  evidence_linkable?: boolean
}

const NOTIFY_REASON_TEXTS = new Map([
  ['rate_limit', '通知の上限のため送っていません'],
  ['cooldown', '再通知の間隔の中のため送っていません'],
  ['not_opened', '発火を知らせていないため送っていません'],
  ['webhook_only', 'メールには送らず、Webhook だけに伝えます'],
])

/** 行の対象の表示名。共通の対象の鍵と、対象を列に持つ行なら通知に出した表記、それ以外は対象名。 */
function targetName(h: AlertHistory): string | null | undefined {
  return h.scope_name || h.target_label || h.entity_name
}

/** 行を指す文。対象を列に持つ行の鍵は UUID を含む（ハッシュのこともある）ので、対象と条件で書く。 */
function keyText(h: AlertHistory): string {
  return h.condition ? [targetName(h), alertConditionText(h)].filter(Boolean).join(' / ') : h.context_key
}

/** ボタンの名前などに使う、行の対象。 */
function rowName(h: AlertHistory): string {
  return h.condition ? keyText(h) : targetName(h) || h.context_key
}

interface HistoryResponse {
  items: AlertHistory[]
  total: number
}

/** 定期の再取得の間隔 */
const REFRESH_INTERVAL_MS = 30_000

/** 通知履歴を消したときに起きること。待機中の通知があれば、それも取り消す */
function historyDeleteEffect(queued: boolean): string {
  return queued
    ? '待機中の通知も取り消します。送信を始めたメールは取り消せません。アラートの発火・回復の状態は変わりません。この操作は元に戻せません。'
    : 'アラートの発火・回復の状態は変わりません。この操作は元に戻せません。'
}

/**
 * メール通知の履歴一覧（ルール名・レベル・発火/回復・結果）を表示するパネル。
 */
export function AlertHistoryPanel({ onError, active = true, onOpenEvidence, evidenceReturn = null, onEvidenceReturned }: {
  onError: (msg: string | null) => void
  active?: boolean
  /** 発火時の材料をタイムラインの区画で開く。通知の行の ID は、戻るときの行き先に使う。 */
  onOpenEvidence?: (snapshotId: string, alertId: number) => void
  /** 材料の区画の「通知履歴に戻る」で戻ってきた通知の行の ID。その行のボタンへフォーカスを移したら onEvidenceReturned を呼ぶ。 */
  evidenceReturn?: number | null
  onEvidenceReturned?: () => void
}) {
  const { confirm, dialog: confirmDialog } = useConfirmDialog(active)
  const { hasRole } = useAuth()
  const canResolve = hasRole('operator')
  const canDelete = hasRole('admin')
  const { timeZone } = useTimeZone()
  const [history, setHistory] = useState<AlertHistory[]>([])
  const [total, setTotal] = useState(0)
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState<(typeof EVENT_PAGE_SIZES)[number]>(50)
  const [selectedIds, setSelectedIds] = useState<Set<number>>(() => new Set())
  /** ページを移す。ページをまたいだ選択は持たない（表示中ページの整理用）。 */
  const changePage = (next: number | ((current: number) => number)) => {
    setPage(next)
    setSelectedIds(new Set())
  }

  const activeRef = useRef(active)
  useLayoutEffect(() => {
    activeRef.current = active
  })
  const listQuery = useMemo((): ListQuery<{ data: HistoryResponse; markSeen: ((shown: boolean) => void) | null }> => {
    const params = new URLSearchParams({ limit: String(pageSize), offset: String((page - 1) * pageSize) })
    return {
      key: params.toString(),
      fetch: async (signal) => {
        // 先頭のページを読み終えたら、読み始めた時点で分かっていた新しい発火（Issue #556）を見たことにする
        const markSeen = page === 1 ? beginNewAlertsView('fired') : null
        return { data: await apiGet<HistoryResponse>(`/api/alerts/history?${params}`, signal), markSeen }
      },
    }
  }, [page, pageSize])
  const list = useListLoad(listQuery, {
    onData: ({ data, markSeen }) => {
      // 削除などで今のページが範囲の外になったら、残っている最後のページに戻す（ページが必ず変わるので取り直しになる）
      const lastPage = Math.max(1, Math.ceil(data.total / pageSize))
      if (page > lastPage) {
        changePage(lastPage)
        return true
      }
      setHistory(data.items)
      setTotal(data.total)
      markSeen?.(activeRef.current)
      // 定期更新や手動更新で行がずれても、選択は表示中の ID だけに保つ。
      const visibleIds = new Set(data.items.map((item) => item.id))
      setSelectedIds((prev) => {
        if (prev.size === 0) return prev
        let changed = false
        const next = new Set<number>()
        for (const id of prev) {
          if (visibleIds.has(id)) next.add(id)
          else changed = true
        }
        return changed ? next : prev
      })
    },
    onClear: () => {
      setHistory([])
      setTotal(0)
      // 見えない行を一括削除の対象に残さない
      setSelectedIds(new Set())
    },
    onStart: () => onError(null),
  })
  const { status, load } = list
  const loading = status === 'loading'

  // 定期の再取得。表示を残したまま取り直し、同じ条件の取得が進行中ならその結果を待つ
  useEffect(() => {
    const timer = setInterval(() => void load({ background: true }), REFRESH_INTERVAL_MS)
    return () => clearInterval(timer)
  }, [load])

  // タブを離れて戻ったら、表示を残したまま取り直す（開き直した瞬間だけ。失敗していれば再試行になる）。
  // 入った時点の新しい発火を一覧に出し、タイトルの件数（Issue #556）を消すため
  const wasActiveRef = useRef(active)
  useEffect(() => {
    if (active && !wasActiveRef.current) void load({ background: true })
    wasActiveRef.current = active
  }, [active, load])

  // 開いたまま読み込み直したタブでは、件数の基準が分かる前に一覧を読み終えて見たことにできない。
  // 最初の応答で基準が分かったら、表示中なら表示を残したまま取り直す
  useEffect(() => {
    const onKnown = () => {
      if (activeRef.current) void load({ background: true, force: true })
    }
    window.addEventListener(NEW_ALERTS_KNOWN_EVENT, onKnown)
    return () => window.removeEventListener(NEW_ALERTS_KNOWN_EVENT, onKnown)
  }, [load])

  const listRef = useRef<HTMLDivElement>(null)
  /** 戻った行。戻った直後の取り直しで行が消えたら、フォーカスが落ちないよう一覧へ移す。 */
  const returnedRef = useRef<number | null>(null)
  useEffect(() => {
    if (!active || evidenceReturn === null) return
    const button = evidenceButton(listRef.current, evidenceReturn)
    returnedRef.current = evidenceReturn
    if (button) {
      button.focus({ preventScroll: true })
      // 固定のタブの裏に隠れないよう、中央に出す
      button.scrollIntoView?.({ block: 'center' })
    } else {
      focusList(listRef.current)
    }
    onEvidenceReturned?.()
  }, [active, evidenceReturn, onEvidenceReturned])
  useLayoutEffect(() => {
    const returned = returnedRef.current
    if (returned === null) return
    returnedRef.current = null
    if (document.activeElement === document.body && !evidenceButton(listRef.current, returned)) focusList(listRef.current)
  }, [history])

  /**
   * 解消・削除・「再読み込み」の後の取り直し。表示を残したまま、進行中の取得には合流せずに取り直す
   * （変更の前に始まった取得の応答は、変更の前の一覧を持つため）。``load`` は描画の後の条件を読むので、
   * 処理中に別のページへ移っていたら今のページを取り直す。
   */
  const reload = () => void load({ background: true, force: true })

  const selectedCount = selectedIds.size
  const pageIds = history.map((item) => item.id)
  const allPageSelected = pageIds.length > 0 && pageIds.every((id) => selectedIds.has(id))
  const somePageSelected = pageIds.some((id) => selectedIds.has(id))

  const pagination = {
    total,
    start: total === 0 ? 0 : (page - 1) * pageSize + 1,
    end: Math.min(page * pageSize, total),
    canPrev: page > 1,
    canNext: page * pageSize < total,
    onPrev: () => changePage((p) => Math.max(1, p - 1)),
    onNext: () => changePage((p) => p + 1),
    loading,
    totalUnknown: status === 'error',
  }

  const handleResolve = async (item: AlertHistory) => {
    const label = item.rule_name || `Rule #${item.rule_id}`
    const target = item.rule_type === 'event_pattern' ? '障害パターンの対象' : '対象'
    const ok = await confirm({
      title: 'アラートの解消',
      message: (
        <>
          <p>「{label}」の{target}「{keyText(item)}」を解消しますか？</p>
          <p>
            {item.resolves_silently
              ? '今回の発火を知らせていないため、回復通知は送りません。通知履歴には残ります。'
              : '回復通知を登録します。登録済みの発火通知は引き続き配送されます。'}
          </p>
        </>
      ),
      confirmLabel: '解消する',
    })
    if (!ok) return
    try {
      await apiPost('/api/alerts/states/resolve', {
        rule_id: item.rule_id,
        context_key: item.context_key,
      })
      reload()
    } catch (e) {
      onError(toErrorMessage(e))
    }
  }

  const handleDelete = async (item: AlertHistory) => {
    const queued = item.delivery_status === 'pending' || item.delivery_status === 'retrying'
    const label = item.rule_name || `Rule #${item.rule_id}`
    const ok = await confirm({
      title: '通知履歴の削除',
      message: (
        <>
          <p>「{label}」の「{keyText(item)}」の通知履歴を 1 件削除しますか？</p>
          <p>{historyDeleteEffect(queued)}</p>
        </>
      ),
      confirmLabel: '削除する',
      danger: true,
    })
    if (!ok) return
    try {
      await apiDelete(`/api/alerts/history/${item.id}`)
      setSelectedIds((prev) => {
        if (!prev.has(item.id)) return prev
        const next = new Set(prev)
        next.delete(item.id)
        return next
      })
      reload()
    } catch (e) {
      onError(toErrorMessage(e))
    }
  }

  const handleBulkDelete = async () => {
    if (selectedCount === 0) return
    const ids = [...selectedIds]
    const hasQueued = history.some(
      (item) =>
        selectedIds.has(item.id) &&
        (item.delivery_status === 'pending' || item.delivery_status === 'retrying'),
    )
    const ok = await confirm({
      title: '通知履歴の削除',
      message: (
        <>
          <p>選択した通知履歴 {selectedCount} 件を削除しますか？</p>
          <p>{historyDeleteEffect(hasQueued)}</p>
        </>
      ),
      confirmLabel: '削除する',
      danger: true,
    })
    if (!ok) return
    try {
      await apiPost('/api/alerts/history/bulk-delete', { ids })
      setSelectedIds(new Set())
      reload()
    } catch (e) {
      onError(toErrorMessage(e))
    }
  }

  const toggleRowSelected = (id: number, checked: boolean) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      if (checked) next.add(id)
      else next.delete(id)
      return next
    })
  }

  const toggleSelectAllOnPage = (checked: boolean) => {
    setSelectedIds((prev) => {
      const next = new Set(prev)
      for (const id of pageIds) {
        if (checked) next.add(id)
        else next.delete(id)
      }
      return next
    })
  }

  return (
    <IncidentLinkDialogProvider active={active} className="panel alert-history-panel">
      {/* 表示件数・ページ切り替えと「再読み込み」を同じ行に置き、縦方向の中心を揃える。 */}
      <div className="toolbar alert-history-toolbar">
        <label>
          表示件数
          <select
            value={pageSize}
            onChange={(e) => {
              setPageSize(Number(e.target.value) as (typeof EVENT_PAGE_SIZES)[number])
              changePage(1)
            }}
          >
            {EVENT_PAGE_SIZES.map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </label>
        <Pagination position="top" {...pagination} />
        {canDelete && (
          <button
            type="button"
            className="btn btn--danger alert-history-bulk-delete"
            disabled={selectedCount === 0}
            onClick={() => void handleBulkDelete()}
          >
            選択した行を削除
          </button>
        )}
        <button type="button" className="btn btn--gray alert-history-refresh" onClick={reload}>
          再読み込み
        </button>
      </div>

      <ListState containerRef={listRef} list={list} noun="通知履歴" hasRows={history.length > 0} timeZone={timeZone} empty="通知履歴はありません。">
        <div className="table-container table-scroll">
          <table className="alert-history-table" tabIndex={-1} aria-label="通知履歴">
            <thead>
              <tr>
                {canDelete && (
                  <th className="col-select">
                    <input
                      type="checkbox"
                      checked={allPageSelected}
                      ref={(el) => {
                        if (el) el.indeterminate = somePageSelected && !allPageSelected
                      }}
                      onChange={(e) => toggleSelectAllOnPage(e.target.checked)}
                      aria-label="このページの行をすべて選択"
                    />
                  </th>
                )}
                <th>日時</th>
                <th>ルール名</th>
                <th>レベル</th>
                <th>状態</th>
                <th>対象</th>
                <th>結果</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {history.map((h) => (
                <tr key={h.id}>
                  {canDelete && (
                    <td className="col-select">
                      <input
                        type="checkbox"
                        checked={selectedIds.has(h.id)}
                        onChange={(e) => toggleRowSelected(h.id, e.target.checked)}
                        aria-label={`通知 ${keyText(h)} を選択`}
                      />
                    </td>
                  )}
                  <td className="col-time">{formatIsoInTimeZone(h.notified_at, timeZone)}</td>
                  <td className="col-rule">{h.rule_name || `Rule #${h.rule_id}`}</td>
                  <td className="col-level">
                    <span className={`level-badge level-badge--${h.alert_level}`}>
                      {ALERT_LEVEL_LABELS[h.alert_level] ?? h.alert_level}
                    </span>
                  </td>
                  <td className="col-state">
                    <span className={`state-badge ${h.state}`}>
                      {alertStateLabel(h.state)}
                    </span>
                  </td>
                  <td className="col-context">
                    {targetName(h) ? (
                      <>
                        <div className="entity-name">{targetName(h)}</div>
                        <div className="context-key-note">{alertConditionText(h) || h.context_key}</div>
                      </>
                    ) : (
                      <span className="context-key">{alertConditionText(h) || h.context_key}</span>
                    )}
                  </td>
                  <td className="col-status">
                    {h.delivery_status === 'pending' || h.delivery_status === 'retrying' ? (
                      <span className="skipped-tag" title={h.error_message || undefined}>
                        {h.delivery_status === 'pending' ? '配送待ち' : '再送待ち'}
                      </span>
                    ) : h.delivery_status === 'skipped' ? (
                      <span className="skipped-tag" title={h.error_message || (h.notify_reason ? undefined : 'SMTP 未設定')}>
                        未送信
                      </span>
                    ) : h.delivery_status === 'succeeded' ? (
                      <span className="success-tag">成功</span>
                    ) : (
                      <span className="error-tag" title={h.error_message || '不明なエラー'}>
                        {h.attempt_count !== null && (h.attempt_count > 0 || h.error_message?.startsWith('retry deadline exceeded')) ? '打ち切り' : '失敗'}
                      </span>
                    )}
                    {h.notify_reason && (
                      <div className="delivery-reason">{NOTIFY_REASON_TEXTS.get(h.notify_reason) ?? `理由: ${h.notify_reason}`}</div>
                    )}
                    <div className="delivery-attempts">試行: {h.attempt_count ?? '不明'}回</div>
                    {h.next_attempt_at && (
                      <div className="delivery-next-attempt">次回: {formatIsoInTimeZone(h.next_attempt_at, timeZone)}</div>
                    )}
                  </td>
                  <td className="col-actions">
                    <div className="alert-history-actions">
                      {canResolve && h.can_resolve && (
                        <button
                          type="button"
                          className="btn btn--gray alert-history-action"
                          onClick={() => void handleResolve(h)}
                        >
                          解消
                        </button>
                      )}
                      <TimelineLink
                        at={h.occurred_at ?? h.notified_at}
                        vcenterId={h.vcenter_id}
                        entity={h.rule_type === 'event_pattern' ? undefined : h.entity_name}
                        entityMoid={h.vcenter_id && h.rule_type !== 'event_pattern' ? h.entity_moid : undefined}
                        ariaLabel={`${h.rule_name || `Rule #${h.rule_id}`}・${rowName(h)}（${formatIsoInTimeZone(h.occurred_at ?? h.notified_at, timeZone)}）をタイムラインで見る`}
                      />
                      {h.evidence_snapshot_id && onOpenEvidence && (
                        <AlertEvidenceButton
                          item={h}
                          label={`発火時の材料を開く: ${h.rule_name || `Rule #${h.rule_id}`}・${rowName(h)}（${formatIsoInTimeZone(h.occurred_at ?? h.notified_at, timeZone)}）`}
                          snapshotId={h.evidence_snapshot_id}
                          onOpen={onOpenEvidence}
                        />
                      )}
                      {canResolve && <AlertIncidentActions item={h} />}
                      {canDelete && (
                        <button
                          type="button"
                          className="btn btn--danger alert-history-action"
                          onClick={() => void handleDelete(h)}
                        >
                          削除
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </ListState>
      {total > 0 && <Pagination position="bottom" {...pagination} />}
      {confirmDialog}
    </IncidentLinkDialogProvider>
  )
}

function evidenceButton(list: HTMLElement | null, alertId: number) {
  return list?.querySelector<HTMLElement>(`[data-evidence-alert="${alertId}"]`)
}

/** 一覧の表へ。行が 1 つも無く表が無ければ、一覧の容器へ（空・失敗の文がある）。 */
function focusList(list: HTMLElement | null) {
  ;(list?.querySelector('table') ?? list)?.focus()
}

/**
 * 発火時の材料を開くボタン（Issue #577）。材料の行があればいつでも押せる（材料が残っていないことは、開いた区画が書く）。
 * 集めなかった・集めきれなかった理由は、見える文字でボタンの下に出す。
 */
function AlertEvidenceButton({ item, snapshotId, label, onOpen }: {
  item: AlertHistory
  snapshotId: string
  label: string
  onOpen: (snapshotId: string, alertId: number) => void
}) {
  const reasonId = useId()
  // 集めている途中の行の理由は、やり直し中の直近の失敗（終わった失敗と読ませない）
  const retrying = item.evidence_status === 'pending' || item.evidence_status === 'partial'
  const reason = item.evidence_reason && (retrying ? `前の試みの失敗: ${item.evidence_reason}（やり直しています）` : item.evidence_reason)
  // 理由の有無で入れ物を変えない（取り直しで理由が付いた・消えたときに、ボタンが作り直されてフォーカスが落ちる）
  return (
    <div className={reason ? 'alert-history-evidence alert-history-evidence--reason' : 'alert-history-evidence'}>
      <button
        type="button"
        className="timeline-link"
        data-evidence-alert={item.id}
        aria-label={label}
        aria-describedby={reason ? reasonId : undefined}
        onClick={() => onOpen(snapshotId, item.id)}
      >
        発火時の材料
      </button>
      {reason && <p className="hint" id={reasonId}>{reason}</p>}
    </div>
  )
}

function AlertIncidentActions({ item }: { item: AlertHistory }) {
  if (!item.occurred_at) return null
  const source: IncidentLinkSource = { kind: 'alerts', items: [{ id: item.id, occurred_at: item.occurred_at }] }
  const ruleName = item.rule_name || `ルール #${item.rule_id}`
  const draftTitle = `${ruleName} — ${rowName(item)}`.slice(0, 200)
  const evidence = item.evidence_snapshot_id
    ? { snapshotId: item.evidence_snapshot_id, linkable: item.evidence_linkable === true }
    : undefined
  return (
    <>
      <IncidentLinkButton compact source={source} evidence={evidence} draftTitle={draftTitle} />
      <IncidentLinkButton compact source={source} evidence={evidence} draftTitle={draftTitle} createOnly />
    </>
  )
}
