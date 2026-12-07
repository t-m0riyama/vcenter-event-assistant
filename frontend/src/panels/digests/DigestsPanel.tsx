import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import './DigestsPanel.css'

import ReactMarkdown from 'react-markdown'
import { apiGet } from '../../api'
import { rehypePlugins, remarkPlugins } from '../../markdown/gfmSanitizedMarkdownPlugins'
import { parseDigestListResponse, type DigestRead } from '../../api/schemas'
import { formatIsoDateOnlyInTimeZone, formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { useTimeZone } from '../../datetime/useTimeZone'
import { downloadTextFile } from '../../utils/downloadTextFile'
import { buildDigestDownloadFilename } from './buildDigestDownloadFilename'
import { digestStatusLabel, resolveDigestEffectiveStatus } from './digestStatusDisplay'
import { getDigestBodyMarkdownForDisplay } from './getDigestBodyMarkdownForDisplay'
import { ListState } from '../../components/ListState'
import { Pagination } from '../../components/Pagination'
import { useListLoad, type ListQuery } from '../../hooks/useListLoad'
import { DIGEST_KIND_FILTERS, DIGEST_KIND_FILTER_LABELS, digestKindLabel, type DigestKindFilter } from './digestKind'

/** 1 ページあたりのダイジェスト件数（`GET /api/digests` の `limit`） */
export const DIGEST_LIST_PAGE_SIZE = 50

function SelectedDigestDetail({
  selected,
  formatRange,
  formatDigestInstant,
}: {
  selected: DigestRead
  formatRange: (fromIso: string, toIso: string) => string
  formatDigestInstant: (iso: string) => string
}) {
  const bodyMd = getDigestBodyMarkdownForDisplay(selected)
  const effectiveStatus = resolveDigestEffectiveStatus(selected)
  return (
    <>
      <p className="digests-detail-meta">
        {formatRange(selected.period_start, selected.period_end)} · 作成{' '}
        {formatDigestInstant(selected.created_at)}
      </p>
      <p className="digests-detail-download">
        <button
          type="button"
          className="btn btn--gray"
          onClick={() => {
            downloadTextFile(
              buildDigestDownloadFilename(selected),
              getDigestBodyMarkdownForDisplay(selected),
            )
          }}
        >
          Markdown をダウンロード
        </button>
      </p>
      {selected.llm_model != null && (
        <p className="digest-llm-meta">LLM 要約あり（{selected.llm_model}）</p>
      )}
      {selected.error_message != null && selected.error_message.trim() !== '' && (
        <div className="digest-aux-warning" role="status">
          {selected.error_message}
        </div>
      )}
      {effectiveStatus === 'ok_llm_failed' && (
        <p className="hint digest-status-hint" role="status">
          テンプレート本文は保存済みですが、LLM 要約は生成できませんでした。
        </p>
      )}
      {effectiveStatus === 'error' && (
        <p className="hint" role="status">
          このダイジェストはエラーで保存されています。
        </p>
      )}
      {bodyMd.trim() ? (
        <div className="digest-markdown">
          <ReactMarkdown remarkPlugins={remarkPlugins} rehypePlugins={rehypePlugins}>
            {bodyMd}
          </ReactMarkdown>
        </div>
      ) : (
        <p className="hint">（本文なし）</p>
      )}
    </>
  )
}

/**
 * 保存済みダイジェストの一覧・本文（Markdown）を表示するパネル。
 */
export function DigestsPanel({ onError, active = true }: { onError: (e: string | null) => void; active?: boolean }) {
  const { timeZone } = useTimeZone()
  const [items, setItems] = useState<DigestRead[]>([])
  const [total, setTotal] = useState(0)
  const [offset, setOffset] = useState(0)
  const [selectedKind, setSelectedKind] = useState<DigestKindFilter>('all')
  const [selectedId, setSelectedId] = useState<number | null>(null)

  const listQuery = useMemo((): ListQuery<ReturnType<typeof parseDigestListResponse>> => {
    const q = new URLSearchParams({
      limit: String(DIGEST_LIST_PAGE_SIZE),
      offset: String(offset),
    })
    if (selectedKind !== 'all') q.set('kind', selectedKind)
    return {
      key: q.toString(),
      fetch: async (signal) => parseDigestListResponse(await apiGet<unknown>(`/api/digests?${q.toString()}`, signal)),
    }
  }, [offset, selectedKind])
  const list = useListLoad(listQuery, {
    onData: (data) => {
      // 保持期間の削除などで今のページが範囲の外になったら、残っている最後のページに戻す（ページが必ず変わるので取り直しになる）
      const lastOffset = Math.max(0, Math.ceil(data.total / DIGEST_LIST_PAGE_SIZE) - 1) * DIGEST_LIST_PAGE_SIZE
      if (offset > lastOffset) {
        setSelectedId(null)
        setOffset(lastOffset)
        return true
      }
      setItems(data.items)
      setTotal(data.total)
    },
    onClear: () => {
      setItems([])
      setTotal(0)
      // 読み込みの間に残っていた前の一覧で選んだ行を、取り直せたときに選んだままにしない
      setSelectedId(null)
    },
    onStart: () => onError(null),
  })
  const { status, load, reloadIfFailed } = list
  const loading = status === 'loading'

  // 失敗したままタブを離れて戻ったら取り直す（開き直した瞬間だけ）
  const wasActiveRef = useRef(active)
  useEffect(() => {
    if (active && !wasActiveRef.current) reloadIfFailed()
    wasActiveRef.current = active
  }, [active, reloadIfFailed])

  const selected = useMemo(
    () => items.find((d) => d.id === selectedId) ?? null,
    [items, selectedId],
  )

  const canPrev = offset > 0
  const canNext = offset + DIGEST_LIST_PAGE_SIZE < total
  const emptyMessage =
    selectedKind === 'all'
      ? '保存済みのダイジェストはありません。'
      : `${DIGEST_KIND_FILTER_LABELS[selectedKind]}の保存済みダイジェストはありません。`

  const formatDigestInstant = useCallback(
    (iso: string) => formatIsoInTimeZone(iso, timeZone, { omitSeconds: true }),
    [timeZone],
  )

  const formatListPeriodStartDate = useCallback(
    (iso: string) => formatIsoDateOnlyInTimeZone(iso, timeZone),
    [timeZone],
  )

  const formatRange = useCallback(
    (fromIso: string, toIso: string) =>
      `${formatDigestInstant(fromIso)} 〜 ${formatDigestInstant(toIso)}`,
    [formatDigestInstant],
  )

  return (
    <div className="panel digests-panel">
      {/* 種別のボタンと「再読み込み」を同じ行に置き、縦方向の中心を揃える。 */}
      <div className="digests-panel-header">
        <div className="digests-kind-filter" role="group" aria-label="ダイジェスト種別">
          {DIGEST_KIND_FILTERS.map((kind) => (
            <button
              key={kind}
              type="button"
              className={selectedKind === kind ? 'btn btn--gray is-active' : 'btn btn--gray'}
              aria-pressed={selectedKind === kind}
              onClick={() => {
                setSelectedKind(kind)
                setOffset(0)
                setSelectedId(null)
              }}
            >
              {DIGEST_KIND_FILTER_LABELS[kind]}
            </button>
          ))}
        </div>
        <button type="button" className="btn btn--gray digests-refresh" onClick={() => void load({ background: true, force: true })}>
          再読み込み
        </button>
      </div>
      {/* 取得が終わるまで「全 0 件」を出さない */}
      <p className="digests-count-hint" role="status">
        {loading ? '読み込み中…' : status === 'error' ? (
          <>全 — 件<span className="visually-hidden">（件数不明）</span></>
        ) : `全 ${total} 件`}
      </p>

      <ListState list={list} noun="ダイジェスト" hasRows={items.length > 0} timeZone={timeZone} empty={emptyMessage}>
        <div className="digests-layout">
          <div className="digests-list-column">
            <div data-testid="digests-list-scroll-region" className="digests-list-scroll">
              <nav aria-label="ダイジェスト一覧">
                <ul className="digests-list">
                  {items.map((d) => {
                    const effectiveStatus = resolveDigestEffectiveStatus(d)
                    return (
                    <li key={d.id}>
                      <button
                        type="button"
                        className={selectedId === d.id ? 'digests-row is-selected' : 'digests-row'}
                        onClick={() => {
                          setSelectedId(d.id)
                        }}
                      >
                        <span className="digests-row-kind">{digestKindLabel(d.kind)}</span>
                        <span className="digests-row-range">
                          {formatListPeriodStartDate(d.period_start)}
                        </span>
                        <span
                          className={`digest-status-badge digest-status-badge--${effectiveStatus}`}
                          title={d.status}
                        >
                          {digestStatusLabel(effectiveStatus)}
                        </span>
                        <span className="digests-row-created">
                          作成 {formatDigestInstant(d.created_at)}
                        </span>
                      </button>
                    </li>
                    )
                  })}
                </ul>
              </nav>
            </div>
            <Pagination
              position="bottom"
              total={total}
              start={offset + 1}
              end={Math.min(offset + DIGEST_LIST_PAGE_SIZE, total)}
              canPrev={canPrev}
              canNext={canNext}
              onPrev={() => {
                setSelectedId(null)
                setOffset((o) => Math.max(0, o - DIGEST_LIST_PAGE_SIZE))
              }}
              onNext={() => {
                setSelectedId(null)
                setOffset((o) => o + DIGEST_LIST_PAGE_SIZE)
              }}
              loading={loading}
              totalUnknown={status === 'error'}
            />
          </div>

          <div className="digests-detail digests-detail--sticky">
            {selected ? (
              <SelectedDigestDetail
                selected={selected}
                formatRange={formatRange}
                formatDigestInstant={formatDigestInstant}
              />
            ) : (
              <p className="hint">左の一覧からダイジェストを選んでください。</p>
            )}
          </div>
        </div>
      </ListState>
    </div>
  )
}
