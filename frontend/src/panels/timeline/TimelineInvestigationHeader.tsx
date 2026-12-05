import { useEffect, useId, useRef, useState, type Ref } from 'react'

import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import type { useTimelineViewController } from '../../hooks/useTimelineViewController'
import { TimelineConditionSummary } from './TimelineConditionBar'
import type { InvestigationStep, InvestigationStepState } from './investigationSteps'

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
export type { InvestigationStep }
export type InvestigationDestination = Step['heading'] | Step['destinations'][number]['id']

export type TimelineResultNotice = { label: string; message: string }

type Controller = ReturnType<typeof useTimelineViewController>

/** 調査の見出しの 3 行目（次にすること）。 */
export type InvestigationNextView = {
  text: string
  /** 読み上げる文。段を移ったときと、読み込みが終わって少し落ち着いたときだけ替わる。 */
  announcement: string
  action: { label: string; onClick: () => void } | null
  /** `shortLabel` は狭い幅で見せる短い表記。読み上げと title には `label` の全文を使う。 */
  forward: { label: string; shortLabel: string; onClick: () => void } | null
  returnToRow: { label: string; shortLabel: string; onClick: () => void } | null
}

function NextButton({ label, shortLabel, onClick }: { label: string; shortLabel: string; onClick: () => void }) {
  return (
    <button type="button" className="btn btn--gray" aria-label={label} title={label} onClick={onClick}>
      <span className="timeline-investigation-header__label-full" aria-hidden="true">{label}</span>
      <span className="timeline-investigation-header__label-short" aria-hidden="true">{shortLabel}</span>
    </button>
  )
}

const STATE_TEXT: Record<InvestigationStepState, string> = { done: '済み', stale: '要確認', none: '' }
const STATE_SYMBOL: Record<InvestigationStepState, string | null> = { done: '✓', stale: '!', none: null }

type Props = {
  c: Controller
  active: boolean
  currentStep: InvestigationStep
  stepStates: Record<InvestigationStep, InvestigationStepState>
  /** 次にすることが指す段。済んでいなければ「（次はここ）」を付ける。 */
  nextStep: InvestigationStep
  next: InvestigationNextView
  hasDataAnchor: boolean
  onSelectStep: (step: InvestigationStep) => void
  onNavigate: (step: InvestigationStep, destination: InvestigationDestination) => void
  onRefresh: () => void
  onReaggregate: () => void
  statusText: string
  resultNotices: readonly TimelineResultNotice[]
  retryLaterReason: string | null
  statusRef: Ref<HTMLParagraphElement>
  /** 要確認の段があるか。あるあいだは拡大・起点の 1 行の知らせを出さない（要確認の説明は注記の組に入る）。 */
  hasStaleSteps: boolean
  snapshotBannerRef: (element: HTMLElement | null) => void
  /** 増えるたびに「保存結果の詳細」を開く（次にすることの「保存結果を確かめる」）。 */
  savedDetailsRequest: number
  ref: Ref<HTMLElement>
}

function TimelineSavedNotice({
  savedView, timeZone, onReaggregate, summaryRef, openRequest,
}: {
  savedView: NonNullable<Controller['savedView']>
  timeZone: string
  onReaggregate: () => void
  summaryRef: Props['snapshotBannerRef']
  openRequest: number
}) {
  const [open, setOpen] = useState(false)
  // 開いたときの依頼は覚えるだけにし、その後に増えたときだけ開く（別の保存結果を開いたときは key で作り直す）。
  const [seenRequest, setSeenRequest] = useState(openRequest)
  if (seenRequest !== openRequest) {
    setSeenRequest(openRequest)
    setOpen(true)
  }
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
  c, active, currentStep, stepStates, nextStep, next, hasDataAnchor, onSelectStep, onNavigate, onRefresh, onReaggregate,
  statusText, resultNotices, retryLaterReason, statusRef, hasStaleSteps, snapshotBannerRef, savedDetailsRequest, ref,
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
          {STEPS.map((step) => {
            const state = stepStates[step.number]
            const isNext = nextStep === step.number && state !== 'done'
            const stateText = STATE_TEXT[state] || (isNext ? '次はここ' : '')
            return (
            <li key={step.number} data-state={state} data-next={isNext || undefined}>
              <button type="button" className="btn timeline-investigation-header__step"
                aria-current={currentStep === step.number ? 'step' : undefined}
                onClick={() => onSelectStep(step.number)}
              >
                <span className="timeline-investigation-header__step-number" aria-hidden="true">
                  {STATE_SYMBOL[state] ?? step.number}
                </span>
                <span className="timeline-investigation-header__step-name">
                  <span className="visually-hidden">{step.number} </span>{step.name}
                </span>
                {/* 状態が無いときも空の欄を置き、狭い幅で状態が替わっても高さを変えない。 */}
                <span className="timeline-investigation-header__step-state">{stateText && `（${stateText}）`}</span>
              </button>
              {step.destinations.length > 0 && (
                <div className="timeline-investigation-header__destinations">{destinationButtons(step)}</div>
              )}
            </li>
            )
          })}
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
      <div className="timeline-investigation-header__next" role="group" aria-label="次にすること">
        <span className="timeline-investigation-header__next-label" aria-hidden="true">次にすること</span>
        {/* 見える文は 1 行で省略する（全文は title で見られる）。読み上げは下の aria-live の 1 つだけにまとめる。 */}
        <p className="timeline-investigation-header__next-text" title={next.text}>{next.text}</p>
        <p className="visually-hidden" aria-live="polite">{next.announcement}</p>
        {(next.action || next.forward || next.returnToRow) && (
          <span className="timeline-investigation-header__next-buttons">
            {next.action && (
              <button type="button" className="btn btn--filled" onClick={next.action.onClick}>{next.action.label}</button>
            )}
            {next.forward && (
              <NextButton {...next.forward} />
            )}
            {next.returnToRow && (
              <NextButton {...next.returnToRow} />
            )}
          </span>
        )}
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
        {/* 拡大・起点で読み直したときの 1 行（13 章の決定 2）。要確認の説明があるときは、そちらを優先する。 */}
        {c.changeNotice && !hasStaleSteps && (
          <p className="timeline-investigation-header__change-note" role="note" aria-label="読み直しの知らせ" title={c.changeNotice}>{c.changeNotice}</p>
        )}
        {c.notice && (
          <p ref={snapshotBannerRef} tabIndex={-1} className="timeline-truncated" role="note" aria-label="読み込みの注記">
            {c.notice}
          </p>
        )}
        {savedView && (
          <TimelineSavedNotice key={savedView.snapshotId} savedView={savedView} timeZone={timeZone}
            summaryRef={snapshotBannerRef} onReaggregate={onReaggregate} openRequest={savedDetailsRequest}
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
