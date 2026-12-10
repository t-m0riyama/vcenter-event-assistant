import { useEffect, useId, useRef, useState, type FormEvent, type RefObject } from 'react'

import type { SearchEntity } from '../api/schemas'
import { SEARCH_QUERY_MAX_LENGTH, SEARCH_QUERY_MIN_LENGTH, searchAll } from '../api/search'
import { useFieldErrors } from '../hooks/useFieldErrors'
import { findSymptom, SYMPTOMS, symptomTimelineHash, type Symptom, type SymptomTarget } from '../panels/timeline/symptoms'
import { ENTITY_TYPE_LABELS } from '../panels/timeline/timelineLabels'
import { toErrorMessage } from '../utils/errors'
import './SymptomStart.css'

/** 打ち終わってから問い合わせるまでの待ち（ミリ秒。横断検索と同じ）。 */
const DEBOUNCE_MS = 200

type Candidate = SymptomTarget & { readonly entityType: string; readonly vcenterName: string; readonly removed: boolean }

type Search =
  | { readonly status: 'idle' }
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly candidates: readonly Candidate[]; readonly total: number }
  | { readonly status: 'error'; readonly message: string }

/** 問い合わせた語と、その結果。語が今の入力と違えば、結果を出さない（入力を変えたらすぐ前の候補を消す）。 */
type Fetched = { readonly query: string; readonly search: Search }

function typeLabel(entityType: string): string {
  return ENTITY_TYPE_LABELS[entityType] ?? entityType
}

function candidateLabel(candidate: Candidate): string {
  return `${candidate.name}（${typeLabel(candidate.entityType)}・${candidate.vcenterName}）`
}

function toCandidates(items: readonly SearchEntity[], symptom: Symptom): Candidate[] {
  // サーバーで症状の種類に絞って探す。古いサーバーが絞らずに返しても、ほかの種類は出さない
  return items
    .filter((item) => (symptom.targetTypes as readonly string[]).includes(item.entity_type))
    .map((item) => ({
      vcenterId: item.vcenter_id,
      moid: item.moid,
      name: item.name,
      entityType: item.entity_type,
      vcenterName: item.vcenter_name,
      removed: item.removed_at !== null,
    }))
}

/** 症状の対象を名前の一部で探す欄（横断検索の `/api/search` で、症状の対象の種類の対象だけを探す）。 */
function TargetPicker({ symptom, target, onPick }: {
  symptom: Symptom
  target: Candidate | null
  onPick: (target: Candidate | null) => void
}) {
  const inputId = useId()
  const [query, setQuery] = useState('')
  const [fetched, setFetched] = useState<Fetched>({ query: '', search: { status: 'idle' } })
  const [retry, setRetry] = useState(0)
  const trimmed = query.trim()
  const tooShort = [...trimmed].length < SEARCH_QUERY_MIN_LENGTH
  // 短い語では問い合わせず、前の結果も出さない。語を変えたら、新しい結果が届くまで「検索中」にする
  const search: Search = tooShort ? { status: 'idle' } : fetched.query === trimmed ? fetched.search : { status: 'loading' }
  const types = symptom.targetTypes.map(typeLabel).join('・')

  useEffect(() => {
    if (tooShort) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      setFetched({ query: trimmed, search: { status: 'loading' } })
      searchAll(trimmed, controller.signal, symptom.targetTypes).then(
        (data) => {
          if (controller.signal.aborted) return
          setFetched({ query: trimmed, search: { status: 'ready', candidates: toCandidates(data.entities.items, symptom), total: data.entities.total } })
        },
        (error: unknown) => {
          if (!controller.signal.aborted) setFetched({ query: trimmed, search: { status: 'error', message: toErrorMessage(error) } })
        },
      )
    }, DEBOUNCE_MS)
    return () => {
      window.clearTimeout(timer)
      controller.abort()
    }
  }, [trimmed, tooShort, symptom, retry])

  if (target) {
    return (
      <div className="symptom-start__target">
        <p>選んだ対象: <strong>{candidateLabel(target)}</strong>{target.removed && '（削除済み）'}</p>
        <button type="button" className="btn btn--gray" onClick={() => onPick(null)}>対象を選び直す</button>
      </div>
    )
  }
  return (
    <div className="symptom-start__target">
      <label htmlFor={inputId}>対象を探す（{types}）</label>
      <input
        id={inputId}
        type="search"
        value={query}
        maxLength={SEARCH_QUERY_MAX_LENGTH}
        autoComplete="off"
        placeholder={`${types}の名前の一部`}
        onChange={(event) => setQuery(event.target.value)}
      />
      <p className="hint">対象を選ばずに開くと、すべての vCenter のすべての対象で開きます。</p>
      <div aria-live="polite">
        {search.status === 'loading' && <p className="hint">検索中…</p>}
        {search.status === 'ready' && search.total === 0 && (
          <p className="hint">名前に「{trimmed}」を含む{types}は見つかりません。名前を見直してください。</p>
        )}
        {search.status === 'ready' && search.total > search.candidates.length && (
          <p className="hint">候補が多いので、名前をもっと入れてください（{search.total} 件のうち {search.candidates.length} 件を表示）。</p>
        )}
      </div>
      {search.status === 'error' && (
        <div className="symptom-start__error">
          <p className="field-error" role="alert">対象を検索できませんでした。{search.message}</p>
          <button type="button" className="btn btn--gray" onClick={() => setRetry((n) => n + 1)}>対象の検索を再試行</button>
        </div>
      )}
      {search.status === 'ready' && search.candidates.length > 0 && (
        <ul className="symptom-start__candidates" aria-label="対象の候補">
          {search.candidates.map((candidate) => (
            <li key={`${candidate.vcenterId}:${candidate.moid}`}>
              <button type="button" className="btn btn--gray" onClick={() => onPick(candidate)}>
                {candidateLabel(candidate)}
                {candidate.removed && <span className="symptom-start__removed">削除済み</span>}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}

/** 症状と対象を選ぶダイアログ。「タイムラインを開く」で、症状の条件のタイムラインの URL を渡して閉じる。 */
function SymptomStartDialog({ onOpen, onClose }: { onOpen: (hash: string) => void; onClose: () => void }) {
  const dialogRef = useRef<HTMLDialogElement>(null)
  const titleId = useId()
  const legendId = useId()
  const [symptomId, setSymptomId] = useState<string | null>(null)
  const [target, setTarget] = useState<Candidate | null>(null)
  const { fieldProps, fieldError, clear, show } = useFieldErrors(['symptom'] as const)
  const symptom = findSymptom(symptomId)
  const firstRadioId = fieldProps('symptom').id

  useEffect(() => {
    const el = dialogRef.current
    if (el && !el.open) el.showModal?.()
  }, [])

  const close = () => {
    const el = dialogRef.current
    if (el?.open) el.close()
    else onClose()
  }

  const choose = (next: Symptom) => {
    setSymptomId(next.id)
    clear('symptom')
    if (target && !(next.targetTypes as readonly string[]).includes(target.entityType)) setTarget(null)
  }

  const submit = (event: FormEvent) => {
    event.preventDefault()
    if (!symptom) {
      show({ symptom: '症状を選んでください。' })
      return
    }
    onOpen(symptomTimelineHash(symptom, symptom.targetTypes.length > 0 ? target : null))
    close()
  }

  const { 'aria-invalid': invalid, 'aria-describedby': describedBy } = fieldProps('symptom')
  return (
    <dialog ref={dialogRef} className="dialog symptom-start" aria-labelledby={titleId} onClose={onClose}>
      <form noValidate onSubmit={submit}>
        <div className="dialog__header">
          <h2 id={titleId} className="dialog__title">症状から調査を始める</h2>
        </div>
        <div className="dialog__body">
          <p className="hint">
            症状を選ぶと、その症状で確かめることが多い期間・種別に絞ったタイムラインを開きます。原因は判定しません。
          </p>
          <div className="form-grid__field">
            <p id={legendId} className="symptom-start__legend">どんな症状ですか</p>
            <div role="radiogroup" aria-labelledby={legendId} aria-invalid={invalid} aria-describedby={describedBy}
              className="symptom-start__symptoms">
              {SYMPTOMS.map((item, index) => (
                <label key={item.id} className="symptom-start__symptom">
                  <input
                    type="radio"
                    name="symptom"
                    value={item.id}
                    id={index === 0 ? firstRadioId : undefined}
                    checked={symptomId === item.id}
                    onChange={() => choose(item)}
                  />
                  {item.label}
                </label>
              ))}
            </div>
            {fieldError('symptom')}
          </div>
          {symptom && (
            <>
              <p className="hint">{symptom.hint}</p>
              {symptom.targetTypes.length > 0 && (
                <TargetPicker key={symptom.id} symptom={symptom} target={target} onPick={setTarget} />
              )}
            </>
          )}
        </div>
        <div className="dialog__footer">
          <button type="button" className="btn btn--gray" onClick={close}>キャンセル</button>
          <button type="submit" className="btn btn--filled">タイムラインを開く</button>
        </div>
      </form>
    </dialog>
  )
}

/** ハッシュで開く（同じ URL を開き直しても取り込ませる。横断検索と同じ）。 */
function navigateToHash(hash: string) {
  if (window.location.hash === hash) {
    window.dispatchEvent(new HashChangeEvent('hashchange', { oldURL: window.location.href, newURL: window.location.href }))
  } else {
    window.location.hash = hash
  }
}

/**
 * 症状から調査を始める入口（Issue #554）。概要とタイムラインに置く。
 * `onNavigate` は App の画面の移り方（履歴に残し、移った先の見出しへフォーカスを移す）。無ければハッシュを書き換える。
 */
export function SymptomStartButton({ onNavigate, className = 'btn btn--gray', buttonRef: outerRef }: {
  onNavigate?: (hash: string) => void
  className?: string
  /** ボタンの要素（外からフォーカスを移すとき）。無ければ中で持つ。 */
  buttonRef?: RefObject<HTMLButtonElement | null>
}) {
  const [open, setOpen] = useState(false)
  const innerRef = useRef<HTMLButtonElement>(null)
  const buttonRef = outerRef ?? innerRef
  return (
    <>
      <button ref={buttonRef} type="button" className={className} aria-haspopup="dialog" onClick={() => setOpen(true)}>
        症状から調査を始める
      </button>
      {open && (
        <SymptomStartDialog
          onOpen={(hash) => (onNavigate ?? navigateToHash)(hash)}
          onClose={() => {
            setOpen(false)
            if (buttonRef.current?.isConnected && buttonRef.current.checkVisibility?.() !== false) buttonRef.current.focus()
          }}
        />
      )}
    </>
  )
}
