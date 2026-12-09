import { useCallback, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type ReactElement } from 'react'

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
 *   マウスでは、選んでいる対象の詳細へのリンクを候補の一覧の外に置く（option の中にリンクは置けない）。
 * - `/`（文字を打つ欄の外）と Ctrl+K・⌘K（どこでも）で欄へ移る。モーダルのダイアログの間は効かない。
 * - 狭い幅では欄を隠して虫眼鏡のボタンだけを置き、押すとヘッダーの行に重ねて欄を出す（ヘッダーを高くしない）。
 */
export function GlobalSearch({ onNavigate }: { onNavigate: (hash: string) => void }): ReactElement {
  const baseId = useId()
  const listboxId = `${baseId}-listbox`
  const statusId = `${baseId}-status`
  const hintId = `${baseId}-hint`
  const rootRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const openButtonRef = useRef<HTMLButtonElement>(null)
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<Results>({ status: 'idle' })
  const [expanded, setExpanded] = useState(false)
  const [activeIndex, setActiveIndex] = useState(-1)
  /** 狭い幅で欄を出しているか。 */
  const [overlayOpen, setOverlayOpen] = useState(false)
  const [focusRequest, setFocusRequest] = useState(0)

  const trimmed = query.trim()
  const tooShort = trimmed.length > 0 && trimmed.length < SEARCH_QUERY_MIN_LENGTH

  useEffect(() => {
    if (trimmed.length < SEARCH_QUERY_MIN_LENGTH) {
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
  }, [trimmed])

  const options = useMemo(() => (results.status === 'ready' ? results.groups.flatMap((g) => g.options) : []), [results])
  const active = activeIndex >= 0 ? options[activeIndex] ?? null : null
  const optionId = (index: number) => `${baseId}-option-${index}`
  const popupShown = expanded && (tooShort || results.status !== 'idle')
  const listShown = popupShown && results.status === 'ready' && options.length > 0

  const close = useCallback(() => {
    setExpanded(false)
    setActiveIndex(-1)
  }, [])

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

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented || modalOpen()) return
      const commandK = (event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === 'k'
      const slash = event.key === '/' && !event.ctrlKey && !event.metaKey && !event.altKey && !event.isComposing
        && !isTypingTarget(event.target)
      if (!commandK && !slash) return
      event.preventDefault()
      focusInput()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [focusInput])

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
        setActiveIndex((current) => {
          if (current < 0) return step === 1 ? 0 : options.length - 1
          return (current + step + options.length) % options.length
        })
        return
      }
      case 'Enter': {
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

  let optionIndex = 0
  return (
    <div className="global-search" ref={rootRef} data-open={overlayOpen ? '' : undefined}>
      <button
        ref={openButtonRef}
        type="button"
        className="global-search__open-button"
        aria-label="検索を開く"
        aria-expanded={overlayOpen}
        title="検索（/ または Ctrl+K）"
        onClick={() => {
          setOverlayOpen(true)
          setFocusRequest((n) => n + 1)
        }}
      >
        <SearchIcon />
      </button>
      <div className="global-search__field">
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
          onBlur={(event) => {
            // Tab などで検索の外へ移ったら閉じる（候補の下の詳細へのリンクへ移るときは閉じない）
            if (rootRef.current?.contains(event.relatedTarget as Node | null)) return
            close()
          }}
          onKeyDown={onKeyDown}
        />
        <kbd className="global-search__kbd" aria-hidden="true">/</kbd>
        <span id={hintId} hidden>↑↓ で候補を選び Enter で開きます。対象は Shift+Enter で詳細を開きます。/ または Ctrl+K でこの欄へ移れます。</span>
      </div>
      {popupShown && (
        <div className="global-search__popup">
          {tooShort && <p className="global-search__message">{SEARCH_QUERY_MIN_LENGTH} 文字以上入力してください</p>}
          {!tooShort && results.status === 'loading' && <p className="global-search__message">検索しています…</p>}
          {!tooShort && results.status === 'error' && (
            <p className="global-search__message global-search__message--error" role="alert">
              検索できませんでした: {results.message}
            </p>
          )}
          {!tooShort && results.status === 'ready' && options.length === 0 && (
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
                        return (
                          <div
                            key={option.key}
                            id={optionId(index)}
                            role="option"
                            aria-selected={selected}
                            className="global-search__option"
                            onMouseDown={(event) => event.preventDefault()}
                            onMouseMove={() => { if (!selected) setActiveIndex(index) }}
                            onClick={() => choose(option.target)}
                          >
                            <span className="global-search__option-primary">
                              {option.primary}
                              {option.removed && <span className="badge badge--gray global-search__removed">削除済み</span>}
                            </span>
                            {option.secondary && <span className="global-search__option-secondary">{option.secondary}</span>}
                          </div>
                        )
                      })}
                    </div>
                  )
                })}
              </div>
              <div className="global-search__footer">
                {active?.detail ? (
                  <a
                    className="global-search__detail-link"
                    href={searchTargetHash(active.detail)}
                    onClick={(event) => {
                      event.preventDefault()
                      choose(active.detail!)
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
      <div id={statusId} role="status" className="visually-hidden">{statusText}</div>
    </div>
  )
}
