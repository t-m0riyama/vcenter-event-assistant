import { useEffect, useId, useImperativeHandle, useRef, useState, type FormEvent, type ReactNode, type Ref } from 'react'
import { flushSync } from 'react-dom'
import { ApiError } from '../../api'
import { INCIDENT_LLM_READ_TIMEOUT_MS, incidentLlmReadErrorMessage } from '../../api/incidentLlmTexts'
import { addIncidentEntry, deleteIncident, getIncident, patchIncident } from '../../api/incidents'
import { INCIDENT_SUMMARY_MAX_LENGTH, incidentLevelSchema, type IncidentDetail, type IncidentLevel, type IncidentPatch, type IncidentStatus } from '../../api/schemas/incidents'
import { alertStateLabel } from '../../alerts/alertStateLabel'
import { alertConditionText } from '../../alerts/stateConditions'
import { useAuth } from '../../auth/useAuth'
import { ScoreBadge, SeverityBadge } from '../../components/badges'
import type { ConfirmOptions } from '../../components/ConfirmDialog'
import { ExplainInChatButton } from '../../components/ExplainInChatButton'
import { TimelineLink } from '../../components/TimelineLink'
import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { utcIsoToZonedLocalDateTimeInput, zonedLocalDateTimeToUtcIso } from '../../datetime/zonedLocalDateTime'
import { severityLabel } from '../../events/severityLabels'
import { useConfirmDialog } from '../../hooks/useConfirmDialog'
import { logsAroundEvent } from '../../routing/correlationRange'
import { logHeadline } from '../../utils/logText'
import { timelineEntryHash } from '../../routing/timelineHash'
import { timeoutSignal } from '../../utils/abortSignals'
import { toErrorMessage } from '../../utils/errors'
import { TimelineExportControls } from '../timeline/TimelineExportControls'
import { useTimelineExportActivity } from '../timeline/useTimelineExportActivity'
import { incidentActorName, INCIDENT_STATUS_BADGES, INCIDENT_STATUS_LABELS } from './incidentLabels'
import { keepEditedFields } from './incidentDetailRefresh'
import { IncidentDiagnostics } from './IncidentDiagnostics'
import { IncidentLlmTexts, type LlmCopyTarget } from './IncidentLlmTexts'
import { appendText } from './llmCopy'
import { LlmEntryCopyForm, type LlmEntryDraft } from './LlmEntryCopyForm'
import { incidentRowId, revealIncidentRow } from './revealIncidentRow'
import { TextLengthHint } from './TextLengthHint'

const STALE_MESSAGE = 'ほかの人が更新しました。再読み込みしてください'
const ENTRY_KIND_LABELS: Record<IncidentDetail['entries'][number]['kind'], string> = {
  note: 'メモ',
  llm: 'LLM の文（写し）',
  change: '項目の変更',
  link: '紐付けの変更',
  diagnostic: '診断',
}

const ENTRY_LIMIT_MESSAGE = 'メモが上限に達しました。新しいインシデントを作ってください'

const UNLINK_TARGETS = { events: 'イベント', alerts: 'アラート', logs: 'ログ', snapshots: 'スナップショット' } as const
const UNLINK_SOURCES = { events: 'イベント', alerts: 'アラートの履歴', logs: 'ログ' } as const

function unlinkConfirm(kind: keyof typeof UNLINK_TARGETS): ConfirmOptions {
  return {
    title: `${UNLINK_TARGETS[kind]}の紐付けを外す`,
    message: kind === 'snapshots' ? (
      <>
        <p>このスナップショットの紐付けを外しますか？</p>
        <p>ほかのインシデントに紐付いていなければ、スナップショットと保存結果は、次の保持期間の削除から通常の設定に従って削除の対象になります。</p>
      </>
    ) : (
      <>
        <p>この{UNLINK_TARGETS[kind]}の紐付けを外しますか？</p>
        <p>
          インシデントに写した内容も削除されます。元の{UNLINK_SOURCES[kind]}には影響しません。元が保持期間の削除で消えていると、紐付け直せません。
        </p>
      </>
    ),
    confirmLabel: '紐付けを外す',
  }
}

const ENTRY_DELETE_CONFIRM: ConfirmOptions = {
  title: '経過の削除',
  message: (
    <>
      <p>この経過の本文を削除しますか？</p>
      <p>本文は消え、誰が削除したかが残ります。この操作は元に戻せません。</p>
    </>
  ),
  confirmLabel: '削除する',
  danger: true,
}

const COPY_REPLACE_CONFIRM: ConfirmOptions = {
  title: '写しかけの文の入れ替え',
  message: (
    <>
      <p>別の文を、経過へ写しかけています。破棄して、選んだ文に入れ替えますか？</p>
      <p>破棄した入力は元に戻せません。</p>
    </>
  ),
  confirmLabel: '破棄して入れ替える',
  danger: true,
}

function incidentDeleteConfirm(title: string): ConfirmOptions {
  return {
    title: 'インシデントの削除',
    message: (
      <>
        <p>インシデント「{title}」を削除しますか？</p>
        <p>
          経過、診断の結果、イベント・アラート・ログの写し、スナップショットの紐付けも削除されます。元のイベント、アラートの履歴、ログには影響しません。スナップショットは、ほかのインシデントに紐付いていなければ、通常の保持期間の設定に従って削除の対象になります。この操作は元に戻せません。
        </p>
      </>
    ),
    confirmLabel: '削除する',
    danger: true,
  }
}

export type IncidentDraftHandle = { hasDraft: () => boolean }
type IncidentEditorHandle = IncidentDraftHandle & { insertSummary: (text: string) => void }

export function IncidentDetails({ ref, incident, active, canRunDiagnostics, onDiagnosticDialog, onChange, onRefresh, onDeleted, onMissing, onOpenSnapshot, onSummarize, onWrite }: {
  ref?: Ref<IncidentDraftHandle>
  incident: IncidentDetail
  active: boolean
  canRunDiagnostics: boolean
  onDiagnosticDialog: (open: boolean) => void
  onChange: (detail: IncidentDetail) => void
  /** 詳細を、操作を止めずに裏で読み直す。読めなければ false。 */
  onRefresh: () => Promise<boolean>
  /** 書き込みの始めと終わりに呼ぶ。親は、これより前に始めた読み直しの応答を捨てる。 */
  onWrite?: () => void
  onDeleted: () => void
  onMissing: () => void
  onOpenSnapshot: (id: string) => void
  /** タイムラインの「LLM で要約」を、このインシデントを選んで開く（機能を使えないときは undefined）。 */
  onSummarize?: (incident: IncidentDetail) => void
}) {
  const { me, hasRole } = useAuth()
  const { confirm, dialog: confirmDialog } = useConfirmDialog(active)
  const canWrite = hasRole('operator')
  const canDelete = hasRole('admin')
  const { timeZone } = useTimeZone()
  const format = (iso: string) => formatIsoInTimeZone(iso, timeZone)
  const [editing, setEditing] = useState(false)
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [stale, setStale] = useState(false)
  const [showLatest, setShowLatest] = useState(false)
  const exportActivity = useTimelineExportActivity()
  const editorRef = useRef<IncidentEditorHandle>(null)
  const [copyDraft, setCopyDraft] = useState<LlmEntryDraft | null>(null)
  const [copying, setCopying] = useState(false)
  const [textsRevision, setTextsRevision] = useState(0)
  const copyFormRef = useRef<HTMLDivElement>(null)
  const copyBodyRef = useRef<HTMLTextAreaElement>(null)
  const entriesHeading = useRef<HTMLHeadingElement>(null)
  /** 写し終えて経過の行が描かれたら、フォーカスを移す行。 */
  const revealEntry = useRef<number | null>(null)
  useEffect(() => {
    if (revealEntry.current === null || !incident.entries.some(({ id }) => id === revealEntry.current)) return
    revealIncidentRow(incidentRowId(incident.id, 'entry', revealEntry.current))
    revealEntry.current = null
  })
  useImperativeHandle(ref, () => ({
    hasDraft: () => note.trim() !== '' || (copyDraft?.body ?? '').trim() !== '' || (editorRef.current?.hasDraft() ?? false),
  }), [note, copyDraft])

  /**
   * 詳細を読み直す。編集の下書きがあるときは、紐付け・経過・診断の結果だけを最新にする（keepEditedFields）。
   * 409 のあとに利用者が押す「読み直す」だけは `full` で全部を最新にし、下書きと見比べられるようにする。
   */
  const reload = async (full = false, signal?: AbortSignal) => {
    const fresh = await getIncident(incident.id, signal)
    signal?.throwIfAborted()
    onChange(!full && editorRef.current?.hasDraft() ? keepEditedFields(incident, fresh) : fresh)
    return fresh
  }
  /** 描画の前に続けて押されても、書き込みを重ねない。 */
  const busyRef = useRef(false)
  const run = async (action: () => Promise<void>) => {
    if (busyRef.current) return
    busyRef.current = true
    setBusy(true)
    setError(null)
    setFeedback(null)
    onWrite?.()
    try {
      await action()
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        onMissing()
      } else if (err instanceof ApiError && err.status === 409 && err.errorCode === 'incident_stale') {
        setStale(true)
        setError(STALE_MESSAGE)
      } else if (err instanceof ApiError && err.status === 409 && err.errorCode === 'incident_entry_limit') {
        setError(ENTRY_LIMIT_MESSAGE)
      } else {
        setError(toErrorMessage(err))
      }
    } finally {
      onWrite?.()
      busyRef.current = false
      setBusy(false)
    }
  }

  /** 区画の文を入力欄へ入れる。保存は利用者が確かめてから押す（計画書 6.3）。書きかけの文は消さずに、末尾へ足す。 */
  const copyLlmText = async (target: LlmCopyTarget, source: { textId: number; name: string }, body: string) => {
    if (target === 'summary') {
      flushSync(() => {
        setEditing(true)
        setFeedback('要約の欄に入れました。確かめてから「保存」を押すと残ります。')
      })
      editorRef.current?.insertSummary(body)
      return
    }
    const replace = copyDraft !== null && copyDraft.textId !== source.textId && copyDraft.body.trim() !== ''
    if (replace && !(await confirm(COPY_REPLACE_CONFIRM))) return
    flushSync(() => setCopyDraft((current) => ({
      textId: source.textId,
      source: source.name,
      body: current?.textId === source.textId ? appendText(current.body, body) : body,
      error: null,
    })))
    copyBodyRef.current?.focus()
  }

  /**
   * 応答が届かず、写せたかが分からない写し（文の ID ごと）。`before` は最初に送る前からあった経過の行、`bodies` は送った文。
   * 写しは admin でないと消せないので、二重に写さないよう、写すのをやめても、次に同じ文を写すときに先に確かめる。
   */
  const unsettledCopies = useRef(new Map<number, { before: Set<number>; bodies: string[] }>())

  const submitCopy = (draft: LlmEntryDraft) => void run(async () => {
    const { textId, body } = draft
    const readSignal = () => timeoutSignal(INCIDENT_LLM_READ_TIMEOUT_MS)
    const fail = (error: string) => setCopyDraft({ ...draft, error })
    const done = (entryId: number, message: string) => {
      // 待つ間にほかの操作へ移っていたら、フォーカスを動かさない。
      const focused = document.activeElement
      if (focused === null || focused === document.body || copyFormRef.current?.contains(focused)) revealEntry.current = entryId
      setCopyDraft(null)
      setFeedback(message)
    }
    const unsettled = unsettledCopies.current
    const retrying = unsettled.has(textId)
    const attempt = unsettled.get(textId) ?? { before: new Set(incident.entries.map(({ id }) => id)), bodies: [] }
    /** 不確かだった写しが経過にあれば片付けて true。今の文と同じ行を先に見る。 */
    const settle = (entries: IncidentDetail['entries']): boolean => {
      const saved = entries.filter((entry) => entry.kind === 'llm' && !attempt.before.has(entry.id)
        && attempt.bodies.includes(entry.body) && entry.author === incidentActorName(me))
      const found = saved.find((entry) => entry.body === body) ?? saved[0]
      if (!found) return false
      attempt.before.add(found.id)
      attempt.bodies.splice(attempt.bodies.indexOf(found.body), 1)
      if (attempt.bodies.length === 0) unsettled.delete(textId)
      if (found.body === body) done(found.id, '前に送った文が、経過に保存されていました。')
      else fail('直す前の文が、経過に保存されていました。直した文も写すときは、もう一度「経過へ写す」を押してください。')
      return true
    }
    setCopying(true)
    setCopyDraft({ ...draft, error: null })
    try {
      if (retrying) {
        let fresh: IncidentDetail
        try {
          fresh = await reload(false, readSignal())
        } catch (err) {
          if (err instanceof ApiError && err.status === 404) throw err
          fail(`前に送った文が保存されたかを確かめられないため、送りませんでした。${incidentLlmReadErrorMessage(err)}`)
          return
        }
        if (settle(fresh.entries)) return
      }
      const entry = await addIncidentEntry(incident.id, body, textId, readSignal())
      attempt.before.add(entry.id)
      done(entry.id, '経過へ写しました。')
      onChange({ ...incident, entries: [...incident.entries, entry] })
      try {
        await reload(false, readSignal())
      } catch (err) {
        if (err instanceof ApiError && err.status === 404) throw err
        setError('経過へ写しました。最新の経過を読み込めませんでした。')
      }
    } catch (err) {
      if (!(err instanceof ApiError) || (err.status >= 500 && err.errorCode === null)) {
        attempt.bodies.push(body)
        unsettled.set(textId, attempt)
        const fresh = await reload(false, readSignal()).catch((reason: unknown) => {
          if (reason instanceof ApiError && reason.status === 404) throw reason
          return null
        })
        if (fresh && settle(fresh.entries)) return
        fail(`写せたかを確かめられませんでした。${incidentLlmReadErrorMessage(err)}${
          fresh ? '経過を読み直しましたが、この文の行はまだありません。' : '経過も読み直せませんでした。'
        }サーバーで処理が続いていることがあるので、少し待ってください。もう一度「経過へ写す」を押すと、先に経過を確かめ、この文の行が無いときだけ送ります。`)
      } else if (err.errorCode === 'incident_llm_text_not_found') {
        fail('写す元の文が見つかりません。削除された可能性があるため、LLM の文の写しとしては保存できません。残すときは、この文を下の「メモ」の欄へ貼り付けてください（「LLM の文（写し）」の印は付きません）。')
        setTextsRevision((n) => n + 1)
      } else if (err.errorCode === 'incident_entry_limit') {
        fail(ENTRY_LIMIT_MESSAGE)
      } else if (err.status === 404) {
        throw err
      } else {
        fail(toErrorMessage(err))
      }
    } finally {
      setCopying(false)
    }
  })

  const stopEditing = () => {
    setEditing(false)
    setStale(false)
    setShowLatest(false)
    setError(null)
    setFeedback(null)
  }

  const remove = async (kind: 'entries' | keyof typeof UNLINK_TARGETS, id: number, options: ConfirmOptions) => {
    if (!(await confirm(options))) return
    void run(async () => {
      try {
        await deleteIncident(incident.id, kind, id)
      } catch (err) {
        if (!(err instanceof ApiError) || err.status !== 404) throw err
        // 子の行だけが消えた場合も 404 なので、詳細を読み直して区別する。
        await reload()
        setFeedback(kind === 'entries' ? 'すでに削除されていました' : 'すでに外されていました')
        return
      }
      await reload()
    })
  }

  const removeIncident = async () => {
    if (!(await confirm(incidentDeleteConfirm(incident.title)))) return
    void run(async () => {
      await deleteIncident(incident.id)
      onDeleted()
    })
  }

  const unlink = (kind: keyof typeof UNLINK_TARGETS, id: number) => (
    <button type="button" className="btn btn--gray" disabled={busy} onClick={() => void remove(kind, id, unlinkConfirm(kind))}>外す</button>
  )

  return (
    <article>
      <h2>{incident.title}</h2>
      {/* 経過と紐付けをまとめた資料。viewer も出せる（Issue #548）。 */}
      <TimelineExportControls
        activity={exportActivity}
        source={{ incidentId: incident.id }}
        sourceLabel="インシデント"
        timeZone={timeZone}
        diagnosticOutputOption
        visible={active}
      />
      {error && <p className="error-banner" role="alert">{error}</p>}
      {feedback && <p className="hint" role="status">{feedback}</p>}
      {stale && (
        <button type="button" className="btn btn--gray" disabled={busy} onClick={() => void run(async () => {
          await reload(true)
          setStale(false)
          setShowLatest(true)
        })}>再読み込み</button>
      )}
      {editing && canWrite ? (
        <>
          <IncidentEditor ref={editorRef} incident={incident} disabled={busy} stale={stale} onCancel={stopEditing} onSave={(patch) =>
            void run(async () => {
              onChange(await patchIncident(incident.id, patch))
              stopEditing()
            })}
          />
          {showLatest && (
            <details className="incident-latest" open>
              <summary>読み直した最新の内容</summary>
              <IncidentFields incident={incident} format={format} />
              <p className="hint">要約</p>
              <p className="incident-text">{incident.summary || '—'}</p>
            </details>
          )}
        </>
      ) : (
        <>
          <IncidentFields incident={incident} format={format} />
          {canWrite && <button type="button" className="btn btn--gray" disabled={busy} onClick={() => setEditing(true)}>編集</button>}
          <h3>要約</h3>
          <p className="incident-text">{incident.summary || '—'}</p>
        </>
      )}

      {canWrite && onSummarize && (
        <button type="button" className="btn btn--gray incident-llm-open" onClick={() => onSummarize(incident)}>タイムラインの「LLM で要約」を開く</button>
      )}

      <IncidentLlmTexts key={incident.id} incident={incident} active={active} canDelete={canDelete} timeZone={timeZone}
        revision={textsRevision} busy={busy} onCopy={canWrite ? (...args) => void copyLlmText(...args) : undefined}
        onReload={onRefresh} onMissing={onMissing} />

      <IncidentDiagnostics incident={incident} active={active} canRun={canRunDiagnostics} writeBusy={busy}
        format={format} refresh={(signal) => reload(false, signal)} onWrite={onWrite}
        onMissing={onMissing} onDialogOpenChange={onDiagnosticDialog} />

      <h3 ref={entriesHeading} tabIndex={-1}>経過</h3>
      <Records empty="経過の記録はありません。">
        {incident.entries.map((entry) => (
          <li key={entry.id} id={incidentRowId(incident.id, 'entry', entry.id)} tabIndex={-1}>
            <div className="incident-actions">
              <span className="badge">{ENTRY_KIND_LABELS[entry.kind]}</span>
              <span className="hint">{format(entry.created_at)} ・ {entry.author}</span>
            </div>
            <p className="incident-text">{entry.deleted_at ? `（${entry.deleted_by}が削除しました）` : entry.body}</p>
            {canDelete && !entry.deleted_at && (
              <button type="button" className="btn btn--danger" disabled={busy}
                onClick={() => void remove('entries', entry.id, ENTRY_DELETE_CONFIRM)}>削除</button>
            )}
          </li>
        ))}
      </Records>
      {canWrite && copyDraft && (
        <LlmEntryCopyForm draft={copyDraft} busy={busy} sending={copying} rootRef={copyFormRef} bodyRef={copyBodyRef}
          onChange={(body) => setCopyDraft({ ...copyDraft, body })} onSubmit={() => submitCopy(copyDraft)}
          onCancel={() => {
            entriesHeading.current?.focus()
            setCopyDraft(null)
          }} />
      )}
      {canWrite && (
        <form className="incident-note-form" onSubmit={(event) => {
          event.preventDefault()
          if (!note.trim()) return
          void run(async () => {
            const entry = await addIncidentEntry(incident.id, note)
            setNote('')
            onChange({ ...incident, entries: [...incident.entries, entry] })
            try {
              await reload()
            } catch (err) {
              if (err instanceof ApiError && err.status === 404) throw err
              setError('メモを追加しました。最新の経過を読み込めませんでした。')
            }
          })
        }}>
          <label>メモ<textarea rows={3} maxLength={4000} value={note} disabled={busy} onChange={(event) => setNote(event.target.value)} /></label>
          <div><button type="submit" className="btn btn--filled" disabled={busy || !note.trim()}>メモを追加</button></div>
        </form>
      )}

      <h3>紐付けたイベント</h3>
      <Records empty="紐付けたイベントはありません。">
        {incident.events.map((event) => (
          <li key={event.id} id={incidentRowId(incident.id, 'event', event.id)} tabIndex={-1}>
            <strong>{event.event_type}</strong>
            <div className="hint">{[format(event.occurred_at), event.vcenter_name, event.entity_name || event.entity_moid, event.user_name].filter(Boolean).join(' ・ ')}</div>
            <div className="incident-actions"><SeverityBadge severity={event.severity} /><ScoreBadge score={event.notable_score} /></div>
            <p className="incident-text">{event.message}</p>
            {event.user_comment && <p className="incident-text">運用メモ{' '}{event.user_comment}</p>}
            <div className="incident-actions">
              <SourceTimelineLink source={event} />
              {/*
                紐付いたイベントの種別・対象・時刻だけを渡す。インシデントの件名・要約・メモ・担当者と、
                イベントのメッセージ・運用メモは渡さない（Issue #555 の決定。Issue #557）。名前が無ければ moid も入れない。
              */}
              <ExplainInChatButton
                subject={{
                  kind: 'イベント',
                  typeName: event.event_type,
                  entityName: event.entity_name,
                  at: event.occurred_at,
                  vcenterId: event.vcenter_id,
                }}
                timeZone={timeZone}
              />
              {canWrite && unlink('events', event.id)}
            </div>
          </li>
        ))}
      </Records>

      <h3>紐付けた通知</h3>
      <Records empty="紐付けた通知はありません。">
        {incident.alerts.map((alert) => (
          <li key={alert.id} id={incidentRowId(incident.id, 'alert', alert.id)} tabIndex={-1}>
            <strong>{alert.rule_name || `ルール #${alert.rule_id}`}</strong>
            <div className="hint">{[format(alert.occurred_at), alert.vcenter_name, alertTarget(alert)].filter(Boolean).join(' ・ ')}</div>
            <div className="incident-actions">
              <SeverityBadge severity={alert.alert_level} />
              <span>{alertStateLabel(alert.state)}</span>
            </div>
            <div className="incident-actions">
              {/* moid の無い通知の名前は表記（「クラスタ cl01」など）で、対象の名前ではないので絞り込みに使わない */}
              <SourceTimelineLink source={alert} omitEntity={alert.rule_type === 'event_pattern' || !alert.entity_moid} />
              {canWrite && unlink('alerts', alert.id)}
            </div>
          </li>
        ))}
      </Records>

      {/* 区画の順は、調査資料の出力の報告書（イベント → 通知 → ログ → スナップショット）に合わせる。 */}
      <h3>紐付けたログ</h3>
      <Records empty="紐付けたログはありません。">
        {incident.logs.map((log) => (
          <li key={log.id} id={incidentRowId(incident.id, 'log', log.id)} tabIndex={-1}>
            <strong>{log.host}</strong>
            <div className="hint">
              {[
                `${format(log.effective_at)}${log.occurred_at ? '' : ' 発生時刻未解析（取得時刻）'}`,
                log.vcenter_name,
                log.log_kind,
              ].filter(Boolean).join(' ・ ')}
            </div>
            <div className="incident-actions"><SeverityBadge severity={log.severity} /></div>
            <LogMessage message={log.message} />
            {log.message_truncated && <p className="hint">本文は保存時に切り詰めました（2,000 文字まで）</p>}
            <div className="incident-actions">
              {/*
                読み上げの名前は、行を見分けられるようホストと時刻を入れる（ログのタブの行のリンクと同じ言い方）。
                見える文は名前の末尾にそのまま含める。
              */}
              {log.source_exists
                ? (
                    <a
                      className="timeline-link"
                      href={logsAroundEvent(log.vcenter_id, log.effective_at)}
                      aria-label={`${log.host} のログ（${format(log.effective_at)}）の前後 5 分のログ`}
                    >
                      前後 5 分のログ
                    </a>
                  )
                : <span className="hint">元のログは削除されています</span>}
              {/*
                タイムラインは時間帯を開くので、元のログが保持期間で消えていても出す（同じ時間帯のイベント・通知は残る）。
                対象はログのタブの行と同じく付けない（接続先のホスト名は vSphere の対象名と一致するとは限らない）。
              */}
              <TimelineLink
                at={log.effective_at}
                vcenterId={log.vcenter_id}
                ariaLabel={`${log.host} のログ（${format(log.effective_at)}）の前後 30 分のタイムライン`}
              >
                前後 30 分のタイムライン
              </TimelineLink>
              {canWrite && unlink('logs', log.id)}
            </div>
          </li>
        ))}
      </Records>

      <h3>紐付けたスナップショット</h3>
      <Records empty="紐付けたスナップショットはありません。">
        {incident.snapshots.map((snapshot) => (
          <li key={snapshot.id} id={incidentRowId(incident.id, 'snapshot', snapshot.id)} tabIndex={-1}>
            <strong className="incident-text">{snapshot.operator_note}</strong>
            <div className="hint">{format(snapshot.from_time)} ～ {format(snapshot.to_time)}（保存 {format(snapshot.created_at)}）</div>
            <div className="incident-actions">
              <button type="button" className="btn btn--gray" onClick={() => onOpenSnapshot(snapshot.snapshot_id)}>タイムラインで開く</button>
              {canWrite && unlink('snapshots', snapshot.id)}
            </div>
            <TimelineExportControls
              activity={exportActivity}
              source={snapshot.has_result ? { snapshotId: snapshot.snapshot_id } : null}
              sourceLabel={`スナップショット「${snapshot.operator_note}」`}
              timeZone={timeZone}
              unavailableReason={snapshot.has_result ? undefined : '結果が保存されていません。'}
            />
          </li>
        ))}
      </Records>

      {canDelete && (
        <button type="button" className="btn btn--danger" disabled={busy} onClick={() => void removeIncident()}>インシデントを削除</button>
      )}
      {confirmDialog}
    </article>
  )
}

function IncidentFields({ incident, format }: { incident: IncidentDetail; format: (iso: string) => string }) {
  return (
    <dl className="incident-fields">
      <div><dt>状態</dt><dd><span className={INCIDENT_STATUS_BADGES[incident.status]}>{INCIDENT_STATUS_LABELS[incident.status]}</span></dd></div>
      <div><dt>重大度</dt><dd><SeverityBadge severity={incident.level} /></dd></div>
      <div><dt>担当</dt><dd>{incident.assignee || '—'}</dd></div>
      <div><dt>開始時刻</dt><dd>{incident.started_at ? format(incident.started_at) : '—'}</dd></div>
    </dl>
  )
}

/** 通知の対象。条件のある写し（Issue #576）は「対象 / 条件」で書き、UUID を含む鍵を出さない。 */
function alertTarget(alert: IncidentDetail['alerts'][number]): string {
  if (!alert.condition) return alert.entity_name || alert.context_key
  return [alert.entity_name || alert.entity_moid, alertConditionText(alert)].filter(Boolean).join(' / ')
}

function Records({ empty, children }: { empty: string; children: ReactNode[] }) {
  return children.length ? <ul className="incident-records">{children}</ul> : <p className="hint">{empty}</p>
}

const LOG_SUMMARY_LENGTH = 160

/**
 * ログの本文。1 行で短ければそのまま出し、長いか複数行なら最初の中身のある行だけを見せて、開くと全文を読める
 * （ログのタブと同じ 160 文字）。見出しは `<bdi>` で囲い、本文の双方向の制御文字が周りの文字の並びを変えないようにする。
 */
function LogMessage({ message }: { message: string }) {
  if (!message.includes('\n') && message.trim() !== '' && Array.from(message).length <= LOG_SUMMARY_LENGTH) {
    return <p className="incident-text"><bdi>{message}</bdi></p>
  }
  return (
    <details className="incident-log-message">
      <summary><bdi>{logHeadline(message, LOG_SUMMARY_LENGTH)}</bdi></summary>
      <pre>{message}</pre>
    </details>
  )
}

function SourceTimelineLink({ source, omitEntity = false }: {
  source: Pick<IncidentDetail['events'][number] | IncidentDetail['alerts'][number],
  'source_exists' | 'occurred_at' | 'vcenter_id' | 'entity_name' | 'entity_moid'>
  omitEntity?: boolean
}) {
  if (!source.source_exists) return <span className="hint">元の行は削除されています</span>
  const href = timelineEntryHash({
    at: source.occurred_at,
    vcenterId: source.vcenter_id,
    entity: omitEntity ? null : source.entity_name,
    entityMoid: omitEntity || !source.vcenter_id ? null : source.entity_moid,
  })
  return href && <a className="timeline-link" href={href}>前後 30 分のタイムライン</a>
}

function IncidentEditor({ ref, incident, disabled, stale, onCancel, onSave }: {
  ref: Ref<IncidentEditorHandle>
  incident: IncidentDetail
  disabled: boolean
  stale: boolean
  onCancel: () => void
  onSave: (patch: IncidentPatch) => void
}) {
  const { me } = useAuth()
  const { timeZone } = useTimeZone()
  const originalStart = incident.started_at ? utcIsoToZonedLocalDateTimeInput(incident.started_at, timeZone) : ''
  const latest = {
    title: incident.title,
    status: incident.status,
    level: incident.level,
    assignee: incident.assignee ?? '',
    started: originalStart,
    summary: incident.summary,
  }
  const [draft, setDraft] = useState<Partial<typeof latest>>({})
  const latestKey = JSON.stringify(latest)
  const [draftBase, setDraftBase] = useState(latestKey)
  if (draftBase !== latestKey) {
    // 比較の基準（読み直しや保存で入った最新の内容、表示のタイムゾーンで変わる開始時刻）が変わったら、
    // それと同じになった項目を下書きから外す。残すと下書きなしと判定されたまま、あとで最新の値が
    // 変わったときに古い下書きの値が表示に戻り、最新の revision で上書きしてしまう。
    setDraftBase(latestKey)
    setDraft((previous) => Object.fromEntries(
      Object.entries(previous).filter(([key, value]) => value !== latest[key as keyof typeof latest]),
    ))
  }
  const { title, status, level, assignee, started, summary } = { ...latest, ...draft }
  const [invalidStart, setInvalidStart] = useState(false)
  const hasDraft = (Object.keys(draft) as (keyof typeof draft)[]).some((key) => draft[key] !== latest[key])

  const edit = <K extends keyof typeof latest>(field: K, value: (typeof latest)[K]) => {
    setDraft((previous) => {
      const next = { ...previous }
      if (value === latest[field]) delete next[field]
      else next[field] = value
      return next
    })
  }

  const summaryRef = useRef<HTMLTextAreaElement>(null)
  const summaryHintId = useId()
  const summaryTooLong = summary.length > INCIDENT_SUMMARY_MAX_LENGTH
  useImperativeHandle(ref, () => ({
    hasDraft: () => hasDraft,
    insertSummary: (text) => {
      flushSync(() => edit('summary', appendText(summary, text)))
      const field = summaryRef.current
      if (!field) return
      field.focus()
      field.setSelectionRange(field.value.length, field.value.length)
      field.scrollTop = field.scrollHeight
    },
  }))

  const assignSelf = () => {
    edit('assignee', incidentActorName(me))
  }

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!title.trim() || summaryTooLong || stale || disabled) return
    const patch: IncidentPatch = { revision: incident.revision }
    if (title !== incident.title) patch.title = title
    if (status !== incident.status) patch.status = status
    if (level !== incident.level) patch.level = level
    if (assignee !== (incident.assignee ?? '')) patch.assignee = assignee || null
    if (summary !== incident.summary) patch.summary = summary
    if (started !== originalStart) {
      const utc = started ? zonedLocalDateTimeToUtcIso(started, timeZone) : null
      if (started && utc === null) {
        setInvalidStart(true)
        return
      }
      patch.started_at = utc
    }
    onSave(patch)
  }

  return (
    <form className="incident-editor" onSubmit={submit}>
      <label>件名<input required maxLength={200} value={title} disabled={disabled} onChange={(event) => edit('title', event.target.value)} /></label>
      <div className="incident-fields">
        <label>状態
          <select value={status} disabled={disabled} onChange={(event) => edit('status', event.target.value as IncidentStatus)}>
            {Object.entries(INCIDENT_STATUS_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        <label>重大度
          <select value={level ?? ''} disabled={disabled} onChange={(event) => edit('level', event.target.value as IncidentLevel || null)}>
            <option value="">指定なし</option>
            {incidentLevelSchema.options.map((value) => <option key={value} value={value}>{severityLabel(value)}</option>)}
          </select>
        </label>
        <div>
          <label>担当<input value={assignee} disabled={disabled} onChange={(event) => edit('assignee', Array.from(event.target.value).slice(0, 256).join(''))} /></label>
          {me.auth_enabled && (
            <button type="button" className="btn btn--gray" disabled={disabled} onClick={assignSelf}>自分</button>
          )}
        </div>
        <label>開始時刻（{timeZone}）
          <input type="datetime-local" value={started} disabled={disabled} onChange={(event) => {
            edit('started', event.target.value)
            setInvalidStart(false)
          }} />
        </label>
      </div>
      {invalidStart && <p className="error-banner" role="alert">開始時刻を確認してください。</p>}
      <label>要約<textarea ref={summaryRef} rows={5} maxLength={INCIDENT_SUMMARY_MAX_LENGTH} value={summary} disabled={disabled}
        aria-invalid={summaryTooLong} aria-describedby={summaryHintId} onChange={(event) => edit('summary', event.target.value)} /></label>
      <TextLengthHint id={summaryHintId} length={summary.length} max={INCIDENT_SUMMARY_MAX_LENGTH} />
      <div className="incident-actions">
        <button type="submit" className="btn btn--filled" disabled={disabled || stale || summaryTooLong || !title.trim()}>保存</button>
        <button type="button" className="btn btn--gray" disabled={disabled} onClick={onCancel}>キャンセル</button>
      </div>
    </form>
  )
}
