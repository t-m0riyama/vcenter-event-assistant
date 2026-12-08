import { useEffect, useId, useLayoutEffect, useRef, useState, type MouseEvent, type Ref } from 'react'

import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import type { useTimelineViewController } from '../../hooks/useTimelineViewController'
import { TimelineConditionSummary } from './TimelineConditionBar'
import type { InvestigationStep, InvestigationStepState } from './investigationSteps'
import { useStuckHeader } from './useStuckHeader'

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

/**
 * 4 行目の注記。`collapse` は 1 件でも「詳しく」に畳む（要確認・読み直しの説明、5.3・利用者の決定 B）。
 * `inStatus` は短い形を状態の行に出しているもので、「詳しく」の前の見出しには名前を重ねない。
 */
export type TimelineResultNotice = { label: string; message: string; collapse?: boolean; inStatus?: boolean }

type Controller = ReturnType<typeof useTimelineViewController>

/**
 * 縮めた見出しで見た目だけ隠す部分（TimelinePanel.css の縮めた形と対にする）。条件の要約は 768px 以下でだけ隠すので、
 * ここには入れず、切り取り（clip-path）で見分ける。
 */
const HIDDEN_WHEN_CONDENSED = [
  '.timeline-investigation-header__actions',
  '.timeline-investigation-header__destinations',
  '.timeline-investigation-header__notices',
  '.timeline-investigation-header__next-toggle',
].join(', ')

/** 焦点のある要素が、縮めた見出しの隠した部分にあるか（移り方は問わない）。 */
function hasFocusInHiddenPart(header: Element | null) {
  const focused = document.activeElement
  if (!header || !focused || focused === header || !header.contains(focused)) return false
  if (focused.closest(HIDDEN_WHEN_CONDENSED)) return true
  for (let node: Element | null = focused; node && node !== header; node = node.parentElement) {
    if (getComputedStyle(node).clipPath === 'inset(50%)') return true
  }
  return false
}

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
  compact: boolean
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
  statusRef: Ref<HTMLSpanElement>
  /** 状態の行に 1 行で出す知らせ（拡大・起点の読み直しか、要確認。新しく出た方、利用者の決定 A・B）。 */
  statusNote: string | null
  snapshotBannerRef: (element: HTMLElement | null) => void
  emphasizeSavedNotice: boolean
  /** 増えるたびに「保存結果の詳細」を開く（次にすることの「保存結果を確かめる」）。 */
  savedDetailsRequest: number
  ref: Ref<HTMLElement>
}

function TimelineSavedNotice({
  savedView, timeZone, onReaggregate, summaryRef, openRequest, emphasized,
}: {
  savedView: NonNullable<Controller['savedView']>
  timeZone: string
  onReaggregate: () => void
  summaryRef: Props['snapshotBannerRef']
  openRequest: number
  emphasized: boolean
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
    <div className="timeline-saved-banner" data-entry-emphasis={emphasized || undefined}>
      <p ref={summaryRef} tabIndex={-1} role="note" aria-label="保存結果を表示中">
        <strong>保存結果を表示中</strong>（保存 {formatIsoInTimeZone(savedView.savedAt, timeZone, { omitSeconds: true })}）
      </p>
      <button type="button" className="btn btn--gray" onClick={onReaggregate}>現在のデータで再集計</button>
      <button type="button" className="btn btn--gray" data-preserve-entry-emphasis aria-expanded={open} aria-controls={detailsId}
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

/** 注記を「詳しく」に畳むか。2 件以上か、畳む印の注記があるとき。 */
function collapsesNotices(notices: readonly TimelineResultNotice[]): boolean {
  return notices.length > 1 || notices.some((n) => n.collapse)
}

/** 状態の行の「詳しく」。注記を畳むときだけ出す（畳んだ中身は {@link TimelineResultNoticeDetails}）。 */
function TimelineResultNoticeSummary({ notices, open, onToggle, detailsId }: {
  notices: readonly TimelineResultNotice[]
  open: boolean
  onToggle: () => void
  detailsId: string
}) {
  const labels = [...new Set(notices.filter((n) => !n.inStatus).map(({ label }) => label))]
  return (
    <span className="timeline-investigation-header__notice-summary">
      {labels.length > 0 && <span className="timeline-investigation-header__notice-labels">{labels.join('・')}（{notices.length} 件）</span>}
      <button type="button" className="btn btn--gray" data-preserve-entry-emphasis
        aria-expanded={open} aria-controls={detailsId} onClick={onToggle}>
        詳しく
      </button>
    </span>
  )
}

function TimelineResultNoticeDetails({ notices, hidden, detailsId }: {
  notices: readonly TimelineResultNotice[]
  hidden: boolean
  detailsId: string
}) {
  return (
    <section id={detailsId} hidden={hidden} className="timeline-notices" aria-label="表示結果の注記">
      {notices.map(({ message }) => <p key={message} className="timeline-truncated" role="note">{message}</p>)}
    </section>
  )
}

export function TimelineInvestigationHeader({
  c, active, compact, currentStep, stepStates, nextStep, next, hasDataAnchor, onSelectStep, onNavigate, onRefresh, onReaggregate,
  statusText, resultNotices, retryLaterReason, statusRef, statusNote, snapshotBannerRef, emphasizeSavedNotice, savedDetailsRequest, ref,
}: Props) {
  const menuRef = useRef<HTMLDetailsElement>(null)
  const [menuOpen, setMenuOpen] = useState(false)
  const menuId = useId()
  const nextTextId = useId()
  const nextRef = useRef<HTMLDivElement>(null)
  const [expandedNextText, setExpandedNextText] = useState<string | null>(null)
  const hasCompactNextToggle = compact && next.action !== null
  if (!hasCompactNextToggle && expandedNextText !== null) setExpandedNextText(null)
  const nextTextOpen = hasCompactNextToggle && expandedNextText === next.text
  // 注記の「詳しく」の開閉は、読み込んだ条件か注記が替わったら閉じ直す。
  const noticesKey = JSON.stringify([c.loadedConditionsKey, resultNotices.map(({ label, message }) => [label, message])])
  const [noticesView, setNoticesView] = useState({ key: noticesKey, open: false })
  const noticesOpen = noticesView.key === noticesKey && noticesView.open
  const setNoticesOpen = (open: boolean) => setNoticesView({ key: noticesKey, open })
  const noticesId = useId()
  const noticesCollapsed = collapsesNotices(resultNotices)
  const { topSentinelRef, bottomSentinelRef, stuck, pinned, togglePinned } = useStuckHeader(active)
  const errorId = useId()
  // 読み込みの失敗は見て分かるように、出ている間は縮めない。再読み込みを始めるとエラーは消えるが、
  // 読み込みが成功するまでは縮めない（押すたびに縮む・開くを繰り返さない）。
  const [failedSinceSuccess, setFailedSinceSuccess] = useState(false)
  if (c.error && !failedSinceSuccess) setFailedSinceSuccess(true)
  if (failedSinceSuccess && !c.error && !c.loading) setFailedSinceSuccess(false)
  // 保存済みの結果の知らせを出している間も縮めない（エラーと同じ扱い）。
  const canCondense = stuck && !c.error && !failedSinceSuccess && c.savedView === null
  // 隠した部分へ焦点が入ったら（キーボード・スクリプト・支援技術のどれでも）、焦点が見出しの外へ出るまで全体を見せる。
  const [focusExpanded, setFocusExpanded] = useState(false)
  const condensed = canCondense && !pinned && !focusExpanded
  const headerElement = () => topSentinelRef.current?.nextElementSibling ?? null
  const toggleExpanded = (event: MouseEvent<HTMLButtonElement>) => {
    if (!canCondense) return
    // Safari はボタンを押しても焦点を移さない。隠した操作に焦点を残したまま縮めないよう、開閉のボタンへ移す。
    event.currentTarget.focus({ preventScroll: true })
    if (focusExpanded && !pinned) setFocusExpanded(false)
    else togglePinned()
  }
  const expandForFocus = () => {
    if (condensed && hasFocusInHiddenPart(headerElement())) setFocusExpanded(true)
  }
  // 縮めるときに、焦点のある操作が隠す部分にあれば縮めない（見えない 1px に焦点を残さない）。描く前に直す。
  useLayoutEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- 縮めた形を描く前に、焦点の位置で開いた扱いに直す
    if (condensed && hasFocusInHiddenPart(topSentinelRef.current?.nextElementSibling ?? null)) setFocusExpanded(true)
  }, [condensed, topSentinelRef])
  // 縮め直すのは、焦点が見出しの外へ移り終えてから（ボタンが消えて焦点が戻る間や、ウィンドウの切り替えでは縮めない）。
  useEffect(() => {
    if (!focusExpanded) return
    let frame = 0
    const check = () => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => {
        const header = topSentinelRef.current?.nextElementSibling
        if (header && document.hasFocus() && !header.contains(document.activeElement)) setFocusExpanded(false)
      })
    }
    check()
    document.addEventListener('focusin', check)
    document.addEventListener('focusout', check)
    return () => {
      cancelAnimationFrame(frame)
      document.removeEventListener('focusin', check)
      document.removeEventListener('focusout', check)
    }
  })

  useEffect(() => {
    const menu = menuRef.current
    if (!active || !menu) return
    const closeOnOutsidePointer = (event: PointerEvent) => {
      if (!(event.target instanceof Node)) return
      if (menu.open && !menu.contains(event.target)) menu.open = false
      if (!nextRef.current?.contains(event.target)) setExpandedNextText(null)
    }
    document.addEventListener('pointerdown', closeOnOutsidePointer)
    return () => {
      document.removeEventListener('pointerdown', closeOnOutsidePointer)
      menu.open = false
    }
  }, [active])

  const closeMenu = () => {
    if (menuRef.current) menuRef.current.open = false
  }
  const destinationButtons = (step: Step, inMenu = false) => step.destinations
    .filter(({ id }) => id !== 'anchor' || hasDataAnchor)
    .map(({ id, label }) => (
      <button key={id} type="button" className="btn btn--gray" onClick={() => {
        if (inMenu) closeMenu()
        onNavigate(step.number, id)
      }}>
        {label}
      </button>
    ))
  const stepList = (inMenu: boolean) => (
    <ol className="timeline-investigation-header__steps" role="list" aria-label="調査の手順">
      {STEPS.map((step) => {
        const state = stepStates[step.number]
        const isNext = nextStep === step.number && state !== 'done'
        const stateText = STATE_TEXT[state] || (isNext ? '次はここ' : '')
        return (
          <li key={step.number} data-state={state} data-next={isNext || undefined}>
            <button type="button" className="btn timeline-investigation-header__step"
              aria-current={currentStep === step.number ? 'step' : undefined}
              onClick={() => {
                if (inMenu) closeMenu()
                onSelectStep(step.number)
              }}
            >
              <span className="timeline-investigation-header__step-number" aria-hidden="true">
                {STATE_SYMBOL[state] ?? step.number}
              </span>
              <span className="timeline-investigation-header__step-name">
                <span className="visually-hidden">{step.number} </span>{step.name}
              </span>
              <span className="timeline-investigation-header__step-state">{stateText && `（${stateText}）`}</span>
            </button>
            {step.destinations.length > 0 && (
              <div className={inMenu ? 'timeline-investigation-header__menu-destinations' : 'timeline-investigation-header__destinations'}>
                {destinationButtons(step, inMenu)}
              </div>
            )}
          </li>
        )
      })}
    </ol>
  )
  const currentStepName = STEPS[currentStep - 1].name
  const currentState = STATE_TEXT[stepStates[currentStep]] || (nextStep === currentStep ? '次はここ' : '')
  const currentStepLabel = `${currentStep} ${currentStepName}${currentState ? `（${currentState}）` : ''}`
  const primaryAction = next.action && (
    <button type="button" className="btn btn--filled timeline-investigation-header__next-primary"
      title={next.action.label} onClick={next.action.onClick}
    >{next.action.label}</button>
  )
  const { loadedRange, loadedRequest, savedView, timeZone } = c
  const displayedAnchor = loadedRequest ? loadedRequest.anchor : c.conditions.anchor
  const format = (iso: string) => formatIsoInTimeZone(iso, timeZone)

  return (
    <>
    {/* 固定の判定に使う番兵（useStuckHeader）。見出しを包まずに前後へ置く（親はパネルのまま）。 */}
    <div ref={topSentinelRef} className="timeline-investigation-header__sentinel" aria-hidden="true" />
    <section ref={ref} className="timeline-investigation-header" aria-label="調査の見出し"
      data-stuck={stuck || undefined} data-condensed={condensed || undefined} onFocus={expandForFocus}>
      <div className="timeline-investigation-header__conditions">
        <TimelineConditionSummary c={c} />
        <div className="timeline-investigation-header__actions">
          <button type="button" className="btn btn--gray" onClick={() => onNavigate(1, 'conditions')}>調査条件を変える</button>
          {displayedAnchor && (
            <button type="button" className="btn btn--gray" onClick={() => c.setAnchor(null)}>起点を解除</button>
          )}
          <button type="button" className="btn btn--gray" onClick={onRefresh}
            data-preserve-entry-emphasis={c.conditions.range.mode === 'rolling' || undefined}
            disabled={savedView !== null}
            title={savedView ? '保存済みの結果を表示中です。現在のデータにするには「現在のデータで再集計」を押してください' : undefined}
            aria-busy={c.loading ? 'true' : 'false'}
          >
            更新
          </button>
        </div>
      </div>
      <div className="timeline-investigation-header__navigation">
        {!compact && stepList(false)}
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
          <summary className="btn btn--gray" data-preserve-entry-emphasis aria-controls={menuOpen ? menuId : undefined}
            aria-label={compact ? `調査の手順 ${currentStepLabel}` : undefined}>
            {compact ? <><span className="timeline-investigation-header__menu-label">{currentStepLabel}</span> <span aria-hidden="true">▾</span></> : '移動先'}
          </summary>
          {menuOpen && (
            <div id={menuId} className="timeline-investigation-header__menu-options">
              {compact ? stepList(true) : STEPS.filter((step) => step.destinations.length > 0).map((step) => (
                <section key={step.number} aria-labelledby={`${menuId}-${step.number}`} className="timeline-investigation-header__menu-step">
                  <h3 id={`${menuId}-${step.number}`}>{step.number} {step.name}</h3>
                  {destinationButtons(step, true)}
                </section>
              ))}
            </div>
          )}
        </details>
      </div>
      <div ref={nextRef} className="timeline-investigation-header__next" role="group" aria-label="次にすること"
        onBlur={(event) => {
          if (!event.currentTarget.contains(event.relatedTarget)) setExpandedNextText(null)
        }}
        onKeyDown={(event) => {
          if (event.key === 'Escape' && nextTextOpen) {
            event.preventDefault()
            setExpandedNextText(null)
          }
        }}
      >
        {compact && primaryAction}
        {hasCompactNextToggle && (
          <button type="button" className="btn btn--gray timeline-investigation-header__next-toggle"
            data-preserve-entry-emphasis
            aria-expanded={nextTextOpen} aria-controls={nextTextId}
            aria-describedby={nextTextId} title={next.text}
            onClick={() => setExpandedNextText(nextTextOpen ? null : next.text)}
          >次にすること</button>
        )}
        {!compact && <span className="timeline-investigation-header__next-label" aria-hidden="true">次にすること</span>}
        <p id={nextTextId} className="timeline-investigation-header__next-text" title={next.text}
          data-inline={compact && !hasCompactNextToggle || undefined} hidden={hasCompactNextToggle && !nextTextOpen}
        >{next.text}</p>
        <p className="visually-hidden" aria-live="polite">{next.announcement}</p>
        {((!compact && primaryAction) || next.forward || next.returnToRow) && (
          <span className="timeline-investigation-header__next-buttons">
            {!compact && primaryAction}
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
        <div className={`timeline-investigation-header__status${statusNote ? ' timeline-investigation-header__status--with-note' : ''}`}>
          {loadedRange && !savedView && (
            <p className="timeline-loaded-range">
              読み込んだ期間: {format(loadedRange.from)} ～ {format(loadedRange.to)}（{timeZone}）
            </p>
          )}
          {/* 拡大・起点の知らせと要確認は、状態の行に 1 行で畳む（3.6 の高さを守る、利用者の決定 B）。 */}
          <p className={`timeline-status${statusNote ? ' timeline-status--with-note' : ''}`}>
            {/*
              読み込みの文（件数・再集計中…）を先に置き、知らせを後ろに置く。読み込みの文は頭の 9em（件数・再集計中…）を必ず残し、
              収まらない分は両方の後ろを長さに応じて省く（知らせの全文は「詳しく」、両方の全文は title）。
            */}
            <span ref={statusRef} tabIndex={-1} className="timeline-status__text"
              role="status" aria-label="タイムラインの読み込み" aria-live="polite" title={statusText}
            >
              {statusText}
            </span>
            {/* 兄弟のライブ領域にすると、読み込みの文が替わっても同じ知らせを読み直さない。 */}
            <span className={statusNote ? 'timeline-investigation-header__change-note' : 'visually-hidden'}
              role="status" aria-label="条件変更の知らせ" title={statusNote ?? undefined}
            >{statusNote}</span>
          </p>
          {noticesCollapsed && (
            <TimelineResultNoticeSummary notices={resultNotices} open={noticesOpen}
              onToggle={() => setNoticesOpen(!noticesOpen)} detailsId={noticesId}
            />
          )}
        </div>
        {c.notice && (
          <p ref={snapshotBannerRef} tabIndex={-1} className="timeline-truncated" role="note" aria-label="読み込みの注記"
            data-entry-emphasis={emphasizeSavedNotice || undefined}>
            {c.notice}
          </p>
        )}
        {savedView && (
          <TimelineSavedNotice key={savedView.snapshotId} savedView={savedView} timeZone={timeZone}
            summaryRef={snapshotBannerRef} onReaggregate={onReaggregate} openRequest={savedDetailsRequest} emphasized={emphasizeSavedNotice}
          />
        )}
        {c.error && (
          <div id={errorId} className="error-banner timeline-error" role="alert">
            <p>{retryLaterReason ?? c.error.message}</p>
            {c.error.kind !== 'invalid' && (
              <button type="button" className="btn btn--gray" onClick={onRefresh}>再読み込み</button>
            )}
          </div>
        )}
        {resultNotices.length > 0 && (
          <TimelineResultNoticeDetails notices={resultNotices} hidden={noticesCollapsed && !noticesOpen} detailsId={noticesId} />
        )}
      </section>
      {stuck && (
        // 見出しの最後に置き、ほかの要素の読み上げの順を変えない。縮めた中身は DOM に残り、読み上げで届く。
        // 縮めない間（エラー・保存結果）も消さずに押せない扱いにする（出入りで見出しの形を変えない）。
        <button type="button" className="btn btn--gray timeline-investigation-header__expand" data-preserve-entry-emphasis
          aria-label="調査の見出しの全体を表示" aria-expanded={canCondense ? !condensed : undefined}
          aria-disabled={canCondense ? undefined : 'true'} aria-describedby={c.error ? errorId : undefined}
          onClick={toggleExpanded}
        >
          全体を表示 <span aria-hidden="true">{condensed ? '▾' : '▴'}</span>
        </button>
      )}
    </section>
    <div ref={bottomSentinelRef} className="timeline-investigation-header__sentinel" aria-hidden="true" />
    </>
  )
}
