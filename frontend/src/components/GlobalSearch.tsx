import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type FocusEvent as ReactFocusEvent,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type ReactElement,
} from 'react'

import type { SearchResponse } from '../api/schemas'
import { SEARCH_QUERY_MAX_LENGTH, SEARCH_QUERY_MIN_LENGTH, searchAll } from '../api/search'
import { INCIDENT_STATUS_LABELS } from '../panels/incidents/incidentLabels'
import { ENTITY_TYPE_LABELS } from '../panels/timeline/timelineLabels'
import { searchTargetHash, type SearchTarget } from '../routing/searchTargets'
import { toErrorMessage } from '../utils/errors'
import './GlobalSearch.css'

/** 打ち終わってから問い合わせるまでの待ち（ミリ秒）。 */
const DEBOUNCE_MS = 200

type Option = {
  readonly key: string
  readonly target: SearchTarget
  /** Shift+Enter で開く先（対象の詳細）。対象の候補だけ持つ。 */
  readonly detail: SearchTarget | null
  readonly label: string
  readonly primary: string
  readonly secondary: string
  readonly removed: boolean
}

type Group = { readonly id: 'entities' | 'event-types' | 'incidents'; readonly title: string; readonly total: number; readonly options: Option[] }

type Results =
  | { readonly status: 'idle' }
  | { readonly status: 'loading'; readonly query: string }
  | { readonly status: 'ready'; readonly query: string; readonly groups: Group[] }
  | { readonly status: 'error'; readonly query: string; readonly message: string }

function toGroups(data: SearchResponse): Group[] {
  const entities: Option[] = data.entities.items.map((e) => {
    const kind = ENTITY_TYPE_LABELS[e.entity_type] ?? e.entity_type
    return {
      key: `entity:${e.vcenter_id}:${e.moid}`,
      target: { kind: 'entity', vcenterId: e.vcenter_id, moid: e.moid, name: e.name },
      detail: { kind: 'entity-detail', vcenterId: e.vcenter_id, moid: e.moid },
      label: e.name,
      primary: e.name,
      secondary: `${kind}・${e.vcenter_name}`,
      removed: e.removed_at !== null,
    }
  })
  const eventTypes: Option[] = data.event_types.items.map((t) => ({
    key: `event-type:${t.event_type}`,
    target: { kind: 'event-type', eventType: t.event_type },
    detail: null,
    label: t.event_type,
    primary: t.event_type,
    secondary: t.description ?? '',
    removed: false,
  }))
  const incidents: Option[] = data.incidents.items.map((i) => ({
    key: `incident:${i.id}`,
    target: { kind: 'incident', id: i.id },
    detail: null,
    label: i.title,
    primary: i.title,
    secondary: INCIDENT_STATUS_LABELS[i.status],
    removed: false,
  }))
  return [
    { id: 'entities' as const, title: '対象', total: data.entities.total, options: entities },
    { id: 'event-types' as const, title: 'イベント種別', total: data.event_types.total, options: eventTypes },
    { id: 'incidents' as const, title: 'インシデント', total: data.incidents.total, options: incidents },
  ].filter((group) => group.options.length > 0)
}

function groupHeading(group: Group): string {
  return group.total > group.options.length
    ? `${group.title}（${group.total.toLocaleString('ja-JP')} 件中 ${group.options.length} 件）`
    : `${group.title}（${group.options.length} 件）`
}

/** 文字を打つ欄・モーダルのダイアログの中か。`/` を奪わない場所。 */
function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false
  if (target.isContentEditable) return true
  return target.closest('input, textarea, select, [contenteditable=""], [contenteditable="true"]') !== null
}

function modalOpen(): boolean {
  return document.querySelector('dialog[open], [role="dialog"][aria-modal="true"], [role="alertdialog"][aria-modal="true"]') !== null
}

/**
 * Mac か。Mac では Ctrl+K を奪わない（入力欄の行末までの削除に使うため）。⌘K はどの OS でも欄へ移る。
 * `navigator.userAgentData` が無いブラウザ（Safari・Firefox）では `navigator.platform` で見る。
 */
function isMacPlatform(): boolean {
  const nav = navigator as Navigator & { userAgentData?: { platform?: string } }
  const platform = nav.userAgentData?.platform || nav.platform || ''
  return /mac|iphone|ipad|ipod/i.test(platform)
}

/** 文字数（コードポイントで数える。API の文字数の検査と合わせ、サロゲートペアの 1 文字を 2 文字と数えない）。 */
function codePointLength(text: string): number {
  return [...text].length
}

/** C0 の制御文字（NUL・タブ・改行など）か DEL を含むか（API の検査と同じ）。 */
function hasControlCharacters(text: string): boolean {
  // eslint-disable-next-line no-control-regex
  return /[\u0000-\u001f\u007f]/.test(text)
}

/** 修飾キー付き・中ボタンのクリックか。リンクではブラウザに任せる（新しいタブで開くなど）。 */
function modifiedClick(event: ReactMouseEvent): boolean {
  return event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey
}

/** 欄が見えているか（狭い幅では開くボタンを押すまで CSS で隠す）。 */
function visible(element: HTMLElement): boolean {
  return element.getClientRects().length > 0 || element.offsetParent !== null
}

function SearchIcon(): ReactElement {
  return (
    <svg width="18" height="18" viewBox="0 0 18 18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true" focusable="false">
      <circle cx="7.5" cy="7.5" r="5.5" />
      <line x1="11.6" y1="11.6" x2="16" y2="16" />
    </svg>
  )
}

/**
 * ヘッダーの横断検索（Issue #552）。対象・イベント種別・インシデントを 1 つの欄で探す。
 *
 * - ARIA の combobox（リストの候補）。フォーカスは欄に置いたまま、`aria-activedescendant` で候補を指す。
 * - Enter で開く（対象はタイムライン、種別はイベント一覧、インシデントは詳細）。Shift+Enter で対象の詳細を開く。
 *   出ている候補が今の語の結果でない（打ってから問い合わせの結果が届くまで）間の Enter では選ばず、「検索中」と知らせる。
 * - 対象の行の右端に、マウスで押す「詳細」のリンクを置く。キーボードで対象を選んでいる間は、候補の一覧の下にも
 *   その対象の詳細へのリンクを出す（Tab で届く、支援技術から見えるほうの入口）。
 * - `/`（文字を打つ欄の外）と ⌘K（どこでも）で欄へ移る。Ctrl+K は Mac 以外だけ（どこでも）。
 *   モーダルのダイアログの間は効かない。
 * - 狭い幅では欄を隠して虫眼鏡のボタンだけを置き、押すとヘッダーの行に重ねて欄を出す（ヘッダーを高くしない）。
 * - フォーカスが欄とポップアップの外へ出たら、候補も重ねた欄も閉じる（開くボタンへ戻ったときも。重ねた欄が
 *   ボタンを隠したままにしない）。
 */
export function GlobalSearch({ onNavigate }: { onNavigate: (hash: string) => void }): ReactElement {
  const baseId = useId()
  const listboxId = `${baseId}-listbox`
  const statusId = `${baseId}-status`
  const hintId = `${baseId}-hint`
  const rootRef = useRef<HTMLDivElement>(null)
  const fieldRef = useRef<HTMLDivElement>(null)
  const popupRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const openButtonRef = useRef<HTMLButtonElement>(null)
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<Results>({ status: 'idle' })
  const [expanded, setExpanded] = useState(false)
  const [activeIndex, setActiveIndex] = useState(-1)
  /** 選んでいる候補をキーボードで選んだか（マウスを載せただけなら偽。候補の下の詳細へのリンクはこのときだけ出す）。 */
  const [activeByKeyboard, setActiveByKeyboard] = useState(false)
  /** 結果が今の語に追いつく前に Enter を押したか（「検索中」と知らせる）。 */
  const [enterWhileSearching, setEnterWhileSearching] = useState(false)
  /** 失敗の後の「検索を再試行」の回数。問い合わせの効果の依存に混ぜて、同じ語で問い合わせ直す。 */
  const [retryCount, setRetryCount] = useState(0)
  /** 狭い幅で欄を出しているか。 */
  const [overlayOpen, setOverlayOpen] = useState(false)
  const [focusRequest, setFocusRequest] = useState(0)
  const mac = isMacPlatform()
  const commandKLabel = mac ? '⌘K' : 'Ctrl+K'

  const trimmed = query.trim()
  const trimmedLength = codePointLength(trimmed)
  const tooShort = trimmedLength > 0 && trimmedLength < SEARCH_QUERY_MIN_LENGTH
  /** 制御文字を含む（API が 422 で断るので問い合わせない。貼り付けたタブなど）。 */
  const hasControlChars = !tooShort && hasControlCharacters(trimmed)
  const invalid = tooShort || hasControlChars

  useEffect(() => {
    setEnterWhileSearching(false)
  }, [trimmed, results])

  useEffect(() => {
    if (codePointLength(trimmed) < SEARCH_QUERY_MIN_LENGTH || hasControlCharacters(trimmed)) {
      setResults({ status: 'idle' })
      return
    }
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      setResults({ status: 'loading', query: trimmed })
      searchAll(trimmed, controller.signal).then(
        (data) => {
          if (controller.signal.aborted) return
          setResults({ status: 'ready', query: trimmed, groups: toGroups(data) })
          setActiveIndex(-1)
        },
        (error: unknown) => {
          if (controller.signal.aborted) return
          setResults({ status: 'error', query: trimmed, message: toErrorMessage(error) })
        },
      )
    }, DEBOUNCE_MS)
    // 語が変わったら待ちを取り消し、出した問い合わせも打ち切る（古い応答で新しい結果を上書きしない）
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [trimmed, retryCount])

  const options = useMemo(() => (results.status === 'ready' ? results.groups.flatMap((g) => g.options) : []), [results])
  const active = activeIndex >= 0 ? options[activeIndex] ?? null : null
  const optionId = (index: number) => `${baseId}-option-${index}`
  const popupShown = expanded && (invalid || results.status !== 'idle' || enterWhileSearching)
  const listShown = popupShown && results.status === 'ready' && options.length > 0
  /** 出ている結果が今の語のものか（打ってから問い合わせの結果が届くまでは、前の語の結果が出ている）。 */
  const resultsCurrent = results.status === 'ready' && results.query === trimmed

  const close = useCallback(() => {
    setExpanded(false)
    setActiveIndex(-1)
  }, [])

  /** 欄とポップアップの外へフォーカスが出たら、候補も重ねた欄も閉じる。 */
  const onFocusLeave = (event: ReactFocusEvent<HTMLDivElement>) => {
    const inside = (node: Node | null) =>
      node !== null && Boolean(fieldRef.current?.contains(node) || popupRef.current?.contains(node))
    const next = event.relatedTarget as Node | null
    if (next === null) {
      // 行き先が無い: ウィンドウの切り替え（欄にフォーカスが残る）か、body へ落ちた（選んだ後・部品が消えた）か。
      // 1 拍おいて、フォーカスが欄とポップアップの外にあるときだけ閉じる（別のアプリから戻ったら欄がそのまま）
      window.setTimeout(() => {
        if (inside(document.activeElement)) return
        close()
        setOverlayOpen(false)
      }, 0)
      return
    }
    // 開くボタンは根の要素の中だが、重ねた欄の下に隠れるので「外」として扱う
    if (inside(next)) return
    close()
    setOverlayOpen(false)
  }

  const focusInput = useCallback(() => {
    const input = inputRef.current
    if (input === null) return
    if (visible(input)) input.focus()
    if (document.activeElement === input) {
      input.select()
      return
    }
    // 狭い幅で欄が隠れている。重ねて出してからフォーカスを移す
    setOverlayOpen(true)
    setFocusRequest((n) => n + 1)
  }, [])

  useEffect(() => {
    if (focusRequest === 0) return
    inputRef.current?.focus()
  }, [focusRequest])

  // ショートカットの聞き手は、欄を DOM に入れたのと同じ同期の処理の中で付ける（useLayoutEffect）。useEffect は描いた
  // 後に遅れて動くので、負荷が高いと「欄は見えているのに / や Ctrl+K が効かない」間ができる（CI の E2E で、欄が
  // 見えた直後の Ctrl+K が body に落ちた。CPU を 20 倍遅くすると 20 回中 7 回再現した）
  useLayoutEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || modalOpen()) return
      // Mac の Ctrl+K は入力欄の行末までの削除なので奪わない（⌘K だけ）。ほかの OS では Ctrl+K も奪う
      const modifier = mac ? event.metaKey && !event.ctrlKey : event.ctrlKey || event.metaKey
      const commandK = modifier && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'k'
      const slash = event.key === '/' && !event.ctrlKey && !event.metaKey && !event.altKey && !event.isComposing
        && !isTypingTarget(event.target)
      if (!commandK && !slash) return
      event.preventDefault()
      focusInput()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [focusInput, mac])

  useEffect(() => {
    if (!expanded && !overlayOpen) return
    const onPointerDown = (event: PointerEvent) => {
      if (rootRef.current?.contains(event.target as Node)) return
      close()
      setOverlayOpen(false)
    }
    document.addEventListener('pointerdown', onPointerDown)
    return () => document.removeEventListener('pointerdown', onPointerDown)
  }, [close, expanded, overlayOpen])

  useEffect(() => {
    if (activeIndex < 0) return
    document.getElementById(optionId(activeIndex))?.scrollIntoView?.({ block: 'nearest' })
    // optionId は baseId から決まる
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeIndex])

  const choose = (target: SearchTarget) => {
    setQuery('')
    setResults({ status: 'idle' })
    close()
    setOverlayOpen(false)
    // 移った先のパネルの見出しへフォーカスを移せるよう、欄から外す
    inputRef.current?.blur()
    onNavigate(searchTargetHash(target))
  }

  const onKeyDown = (event: ReactKeyboardEvent<HTMLInputElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return
    switch (event.key) {
      case 'ArrowDown':
      case 'ArrowUp': {
        event.preventDefault()
        if (!expanded) {
          setExpanded(true)
          return
        }
        if (options.length === 0) return
        const step = event.key === 'ArrowDown' ? 1 : -1
        setActiveByKeyboard(true)
        setActiveIndex((current) => {
          if (current < 0) return step === 1 ? 0 : options.length - 1
          return (current + step + options.length) % options.length
        })
        return
      }
      case 'Enter': {
        if (trimmedLength < SEARCH_QUERY_MIN_LENGTH || hasControlChars) return
        if (!resultsCurrent) {
          // 前の語の結果が出ている（または問い合わせ中）。その候補を開かず、検索中と知らせる
          event.preventDefault()
          // 今の語で失敗しているなら、失敗の知らせと「検索を再試行」がもう出ている
          if (results.status === 'error' && results.query === trimmed) return
          setExpanded(true)
          setEnterWhileSearching(true)
          return
        }
        if (!listShown) return
        event.preventDefault()
        const option = active ?? options[0]
        if (option === undefined) return
        choose(event.shiftKey && option.detail !== null ? option.detail : option.target)
        return
      }
      case 'Escape': {
        if (popupShown) {
          event.preventDefault()
          close()
        } else if (query !== '') {
          event.preventDefault()
          setQuery('')
        } else if (overlayOpen) {
          event.preventDefault()
          setOverlayOpen(false)
          openButtonRef.current?.focus()
        }
        return
      }
    }
  }

  const statusText = (() => {
    if (!popupShown) return ''
    if (tooShort) return `検索語が短すぎます（${SEARCH_QUERY_MIN_LENGTH} 文字以上）`
    if (hasControlChars) return '制御文字を含む語は探せません'
    if (enterWhileSearching) return '検索中'
    switch (results.status) {
      case 'loading':
        return '検索しています'
      case 'error':
        return ''
      case 'ready':
        return options.length === 0 ? '一致する候補はありません' : `${options.length} 件の候補`
      default:
        return ''
    }
  })()

  const retry = () => {
    // 押したボタンは問い合わせ中に消える。フォーカスを body へ落とさないよう、先に欄へ戻す
    inputRef.current?.focus()
    setRetryCount((n) => n + 1)
  }

  /** 詳細へのリンクを押したとき。修飾キー付き・中ボタンはブラウザに任せる（新しいタブで開く）。 */
  const onDetailClick = (event: ReactMouseEvent<HTMLAnchorElement>, detail: SearchTarget) => {
    if (modifiedClick(event)) return
    event.preventDefault()
    choose(detail)
  }

  let optionIndex = 0
  return (
    <div className="global-search" ref={rootRef} data-open={overlayOpen ? '' : undefined} onBlur={onFocusLeave}>
      <button
        ref={openButtonRef}
        type="button"
        className="global-search__open-button"
        aria-label="検索を開く"
        aria-expanded={overlayOpen}
        title={`検索（/ または ${commandKLabel}）`}
        onClick={() => {
          setOverlayOpen(true)
          setFocusRequest((n) => n + 1)
        }}
      >
        <SearchIcon />
      </button>
      <div className="global-search__field" ref={fieldRef}>
        <span className="global-search__icon"><SearchIcon /></span>
        <input
          ref={inputRef}
          type="search"
          role="combobox"
          aria-label="横断検索"
          aria-autocomplete="list"
          aria-expanded={listShown}
          aria-controls={listShown ? listboxId : undefined}
          aria-activedescendant={listShown && active !== null ? optionId(activeIndex) : undefined}
          aria-describedby={hintId}
          autoComplete="off"
          spellCheck={false}
          maxLength={SEARCH_QUERY_MAX_LENGTH}
          placeholder="対象・種別・インシデントを検索"
          value={query}
          onChange={(event) => {
            setQuery(event.target.value)
            setExpanded(true)
            setActiveIndex(-1)
          }}
          onFocus={() => { if (query.trim() !== '') setExpanded(true) }}
          onKeyDown={onKeyDown}
        />
        <kbd className="global-search__kbd" aria-hidden="true">/</kbd>
        <span id={hintId} hidden>
          ↑↓ で候補を選び Enter で開きます。対象は Shift+Enter で詳細を開きます。/ または {commandKLabel} でこの欄へ移れます。
        </span>
      </div>
      {popupShown && (
        // 押し下げで欄のフォーカスを外さない。外すと候補が閉じて、押した先のクリックが届かない（Safari はリンクや
        // ボタンにフォーカスを移さない）。押し下げを止めてもクリックの既定の動き（リンクを新しいタブで開くなど）は残る
        <div className="global-search__popup" ref={popupRef} onMouseDown={(event) => event.preventDefault()}>
          {!invalid && enterWhileSearching && (
            <p className="global-search__message">検索中です。結果が出たら、もう一度 Enter を押してください</p>
          )}
          {tooShort && <p className="global-search__message">{SEARCH_QUERY_MIN_LENGTH} 文字以上入力してください</p>}
          {hasControlChars && <p className="global-search__message">タブや改行などの制御文字を含む語は探せません</p>}
          {!invalid && !enterWhileSearching && results.status === 'loading' && <p className="global-search__message">検索しています…</p>}
          {!invalid && results.status === 'error' && (
            <div className="global-search__error">
              <p className="global-search__message global-search__message--error" role="alert">
                検索できませんでした: {results.message}
              </p>
              {/* 再試行はほかのパネルにも並ぶので、名前で検索のものと分かるようにする（frontend.md の retryLabel の規則） */}
              <button type="button" className="btn btn--gray global-search__retry" onClick={retry}>
                検索を再試行
              </button>
            </div>
          )}
          {!invalid && results.status === 'ready' && options.length === 0 && (
            <p className="global-search__message">「{results.query}」に一致するものはありません</p>
          )}
          {listShown && results.status === 'ready' && (
            <>
              <div id={listboxId} role="listbox" aria-label="検索結果" className="global-search__listbox">
                {results.groups.map((group) => {
                  const headingId = `${baseId}-group-${group.id}`
                  return (
                    <div key={group.id} role="group" aria-labelledby={headingId} className="global-search__group">
                      <div id={headingId} role="presentation" className="global-search__group-heading">{groupHeading(group)}</div>
                      {group.options.map((option) => {
                        const index = optionIndex++
                        const selected = index === activeIndex
                        const detail = option.detail
                        // 行は option と「詳細」のリンクを並べる包み。listbox と group が持てるのは option と group
                        // だけで、option の子は表示だけの扱いになる（リンクとして伝わらない）。そこで包みは
                        // presentation にして option を group の子のままにし、リンクは option の外に置いて
                        // aria-hidden と tabindex="-1" で支援技術と Tab の順から外す。リンクはマウスのための
                        // Shift+Enter の写しで、キーボードと支援技術には、選んだ対象の詳細へのリンクを一覧の下に出す
                        return (
                          <div
                            key={option.key}
                            role="presentation"
                            className="global-search__row"
                            onMouseMove={() => {
                              if (!selected) setActiveIndex(index)
                              setActiveByKeyboard(false)
                            }}
                          >
                            <div
                              id={optionId(index)}
                              role="option"
                              aria-selected={selected}
                              className="global-search__option"
                              onClick={() => choose(option.target)}
                            >
                              <span className="global-search__option-primary">
                                {option.primary}
                                {option.removed && <span className="badge badge--gray global-search__removed">削除済み</span>}
                              </span>
                              {option.secondary && <span className="global-search__option-secondary">{option.secondary}</span>}
                            </div>
                            {detail !== null && (
                              <a
                                className="global-search__row-detail"
                                href={searchTargetHash(detail)}
                                aria-hidden="true"
                                tabIndex={-1}
                                title={`${option.label} の詳細を開く`}
                                onClick={(event) => onDetailClick(event, detail)}
                              >
                                詳細
                              </a>
                            )}
                          </div>
                        )
                      })}
                    </div>
                  )
                })}
              </div>
              <div className="global-search__footer">
                {activeByKeyboard && active?.detail ? (
                  <a
                    className="global-search__detail-link"
                    href={searchTargetHash(active.detail)}
                    onClick={(event) => onDetailClick(event, active.detail!)}
                    onKeyDown={(event) => {
                      if (event.key !== 'Escape') return
                      event.preventDefault()
                      // 先に欄へ戻す（欄の onFocus が候補を開くので、閉じるのはその後）
                      inputRef.current?.focus()
                      close()
                    }}
                  >
                    {active.label} の詳細を開く
                  </a>
                ) : (
                  <span>Enter で開く・Shift+Enter で対象の詳細</span>
                )}
              </div>
            </>
          )}
        </div>
      )}
      {/*
        候補の数などの読み上げ。ヘッダーにあってどの画面にも常に出るので role="status" は付けない（画面ごとの
        「作成しました」などの status と並び、ページで status が 1 つという前提を崩す）。読み上げは role="status"
        と同じ aria-live="polite"・aria-atomic="true" で保つ。live 領域は中身が変わる前から DOM にある必要があり、
        出し入れすると最初の知らせを読み上げないことがあるので、常に置いて中身だけを変える
      */}
      <div id={statusId} aria-live="polite" aria-atomic="true" className="visually-hidden" data-global-search-status="">
        {statusText}
      </div>
    </div>
  )
}
