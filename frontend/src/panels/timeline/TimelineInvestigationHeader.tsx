import { useEffect, useId, useRef, useState, type Ref } from 'react'

import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import type { useTimelineViewController } from '../../hooks/useTimelineViewController'
import { TimelineConditionSummary } from './TimelineConditionBar'

const STEPS = [
  { number: 1, name: '範囲を決める', heading: 'conditions', destinations: [] },
  { number: 2, name: '手掛かりを見つける', heading: 'overview', destinations: [
    { id: 'overview', label: '件数の推移を見る' },
    { id: 'clues', label: '手掛かりを見る' },
  ] },
  { number: 3, name: '出来事で確かめる', heading: 'items', destinations: [
    { id: 'anchor', label: '起点付近へ移動' },
    { id: 'items', label: '出来事の一覧を見る' },
    { id: 'target', label: '影響範囲と変更を見る' },
  ] },
  { number: 4, name: '記録して共有', heading: 'records', destinations: [
    { id: 'records', label: '保存と共有へ' },
  ] },
] as const

type Step = typeof STEPS[number]
export type InvestigationStep = Step['number']
export type InvestigationDestination = Step['heading'] | Step['destinations'][number]['id']

export type TimelineResultNotice = { label: string; message: string }

type Controller = ReturnType<typeof useTimelineViewController>

type Props = {
  c: Controller
  active: boolean
  currentStep: InvestigationStep
  hasDataAnchor: boolean
  onNavigate: (step: InvestigationStep, destination: InvestigationDestination) => void
  onRefresh: () => void
  onReaggregate: () => void
  statusText: string
  resultNotices: readonly TimelineResultNotice[]
  retryLaterReason: string | null
  statusRef: Ref<HTMLParagraphElement>
  snapshotBannerRef: (element: HTMLElement | null) => void
  ref: Ref<HTMLElement>
}

function TimelineSavedNotice({
  savedView, timeZone, onReaggregate, summaryRef,
}: {
  savedView: NonNullable<Controller['savedView']>
  timeZone: string
  onReaggregate: () => void
  summaryRef: Props['snapshotBannerRef']
}) {
  const [open, setOpen] = useState(false)
  const detailsId = useId()
  const format = (iso: string) => formatIsoInTimeZone(iso, timeZone)

  return (
    <div className="timeline-saved-banner">
      <p ref={summaryRef} tabIndex={-1} role="note" aria-label="保存結果を表示中">
        <strong>保存結果を表示中</strong>（保存 {formatIsoInTimeZone(savedView.savedAt, timeZone, { omitSeconds: true })}）
      </p>
      <button type="button" className="btn btn--gray" onClick={onReaggregate}>現在のデータで再集計</button>
      <button type="button" className="btn btn--gray" aria-expanded={open} aria-controls={detailsId}
        onClick={() => setOpen(!open)}
      >
        保存結果の詳細
      </button>
      <section id={detailsId} hidden={!open} aria-label="保存結果の詳細" className="timeline-saved-banner__details">
        <p>保存した日時: {format(savedView.savedAt)}（{timeZone}）</p>
        <p>保存した期間: {format(savedView.range.from)} ～ {format(savedView.range.to)}</p>
        <p className="timeline-saved-banner__hint">
          元のイベント・ログ・メトリクスが保持期間を過ぎていると、行の「イベント」「ログで開く」「グラフ」の先は空になります。
          「この対象で絞る」「ここを起点にする」は、現在のデータでの再集計になります。
        </p>
        <p className="timeline-saved-banner__memo">運用メモ: {savedView.note}</p>
      </section>
    </div>
  )
}

function TimelineResultNotices({ notices }: { notices: readonly TimelineResultNotice[] }) {
  const [open, setOpen] = useState(false)
  const noticesId = useId()
  const hasMultiple = notices.length > 1
  const summary = [...new Set(notices.map(({ label }) => label))].join('・')

  return (
    <>
      {hasMultiple && (
        <div className="timeline-investigation-header__notice-summary">
          <span>{summary}（{notices.length} 件）</span>
          <button type="button" className="btn btn--gray" aria-expanded={open} aria-controls={noticesId}
            onClick={() => setOpen(!open)}
          >
            詳しく
          </button>
        </div>
      )}
      <section id={noticesId} hidden={hasMultiple && !open} className="timeline-notices" aria-label="表示結果の注記">
        {notices.map(({ message }) => <p key={message} className="timeline-truncated" role="note">{message}</p>)}
      </section>
    </>
  )
}

export function TimelineInvestigationHeader({
  c, active, currentStep, hasDataAnchor, onNavigate, onRefresh, onReaggregate,
  statusText, resultNotices, retryLaterReason, statusRef, snapshotBannerRef, ref,
}: Props) {
  const menuRef = useRef<HTMLDetailsElement>(null)
  const [menuOpen, setMenuOpen] = useState(false)
  const menuId = useId()

  useEffect(() => {
    const menu = menuRef.current
    if (!active || !menu) return
    const closeOnOutsidePointer = (event: PointerEvent) => {
      if (menu.open && event.target instanceof Node && !menu.contains(event.target)) menu.open = false
    }
    document.addEventListener('pointerdown', closeOnOutsidePointer)
    return () => {
      document.removeEventListener('pointerdown', closeOnOutsidePointer)
      menu.open = false
    }
  }, [active])

  const destinationButtons = (step: Step, inMenu = false) => step.destinations
    .filter(({ id }) => id !== 'anchor' || hasDataAnchor)
    .map(({ id, label }) => (
      <button key={id} type="button" className="btn btn--gray" onClick={() => {
        if (inMenu && menuRef.current) menuRef.current.open = false
        onNavigate(step.number, id)
      }}>
        {label}
      </button>
    ))
  const { loadedRange, loadedRequest, savedView, timeZone } = c
  const displayedAnchor = loadedRequest ? loadedRequest.anchor : c.conditions.anchor
  const format = (iso: string) => formatIsoInTimeZone(iso, timeZone)

  return (
    <section ref={ref} className="timeline-investigation-header" aria-label="調査の見出し">
      <div className="timeline-investigation-header__conditions">
        <TimelineConditionSummary c={c} />
        <div className="timeline-investigation-header__actions">
          <button type="button" className="btn btn--gray" onClick={() => onNavigate(1, 'conditions')}>調査条件を変える</button>
          {displayedAnchor && (
            <button type="button" className="btn btn--gray" onClick={() => c.setAnchor(null)}>起点を解除</button>
          )}
          <button type="button" className="btn btn--gray" onClick={onRefresh}
            disabled={savedView !== null}
            title={savedView ? '保存済みの結果を表示中です。現在のデータにするには「現在のデータで再集計」を押してください' : undefined}
            aria-busy={c.loading ? 'true' : 'false'}
          >
            更新
          </button>
        </div>
      </div>
      <div className="timeline-investigation-header__navigation">
        <ol className="timeline-investigation-header__steps" role="list" aria-label="調査の手順">
          {STEPS.map((step) => (
            <li key={step.number}>
              <button type="button" className="btn timeline-investigation-header__step"
                aria-current={currentStep === step.number ? 'step' : undefined}
                onClick={() => onNavigate(step.number, step.heading)}
              >
                <span className="timeline-investigation-header__step-number">{step.number}</span>
                <span className="timeline-investigation-header__step-name">{step.name}</span>
              </button>
              {step.destinations.length > 0 && (
                <div className="timeline-investigation-header__destinations">{destinationButtons(step)}</div>
              )}
            </li>
          ))}
        </ol>
        <details ref={menuRef} className="timeline-investigation-header__menu"
          onToggle={(event) => setMenuOpen(event.currentTarget.open)}
          onBlur={(event) => {
            if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false
          }}
          onKeyDown={(event) => {
            if (event.key !== 'Escape' || !event.currentTarget.open) return
            event.preventDefault()
            event.currentTarget.open = false
            event.currentTarget.querySelector('summary')?.focus({ preventScroll: true })
          }}
        >
          <summary className="btn btn--gray">移動先</summary>
          {menuOpen && (
            <div className="timeline-investigation-header__menu-options">
              {STEPS.filter((step) => step.destinations.length > 0).map((step) => (
                <section key={step.number} aria-labelledby={`${menuId}-${step.number}`} className="timeline-investigation-header__menu-step">
                  <h3 id={`${menuId}-${step.number}`}>{step.number} {step.name}</h3>
                  {destinationButtons(step, true)}
                </section>
              ))}
            </div>
          )}
        </details>
      </div>
      <section className="timeline-investigation-header__notices" tabIndex={0} aria-label="調査の状態の知らせ">
        <div className="timeline-investigation-header__status">
          {loadedRange && !savedView && (
            <p className="timeline-loaded-range">
              読み込んだ期間: {format(loadedRange.from)} ～ {format(loadedRange.to)}（{timeZone}）
            </p>
          )}
          <p ref={statusRef} tabIndex={-1} className="timeline-status" role="status" aria-label="タイムラインの読み込み" aria-live="polite">
            {statusText}
          </p>
        </div>
        {c.notice && (
          <p ref={snapshotBannerRef} tabIndex={-1} className="timeline-truncated" role="note" aria-label="読み込みの注記">
            {c.notice}
          </p>
        )}
        {savedView && (
          <TimelineSavedNotice key={savedView.snapshotId} savedView={savedView} timeZone={timeZone}
            summaryRef={snapshotBannerRef} onReaggregate={onReaggregate}
          />
        )}
        {c.error && (
          <div className="error-banner timeline-error" role="alert">
            <p>{retryLaterReason ?? c.error.message}</p>
            {c.error.kind !== 'invalid' && (
              <button type="button" className="btn btn--gray" onClick={onRefresh}>再読み込み</button>
            )}
          </div>
        )}
        {resultNotices.length > 0 && (
          <TimelineResultNotices key={JSON.stringify([c.loadedConditionsKey, resultNotices])} notices={resultNotices} />
        )}
      </section>
    </section>
  )
}
