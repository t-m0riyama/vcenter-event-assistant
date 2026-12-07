import { useCallback, useState } from 'react'
import './EventTypeGuidesPanel.css'

import { apiDelete, apiGet, apiPatch, apiPost } from '../../api'
import {
  buildEventTypeGuidesExportPayload,
  eventTypeGuideListSchema,
  eventTypeGuidesFileSchema,
  eventTypeGuidesImportResponseSchema,
  type EventTypeGuideRow,
} from '../../api/schemas'
import { useAuth } from '../../auth/useAuth'
import { useConfirmDialog } from '../../hooks/useConfirmDialog'
import { toErrorMessage } from '../../utils/errors'
import { formatEventTypeGuideCollapsedPreview } from './EventTypeGuideCollapsedPreview'
import {
  formatEventTypeGuidesFileParseError,
  formatEventTypeGuidesImportApiError,
} from './eventTypeGuidesImportErrors'
import { EVENT_TYPE_GUIDES_DESTRUCTIVE_IMPORT_MESSAGES } from './importExport/confirmDestructiveImport'
import { useSettingsJsonImportExport } from './importExport/useSettingsJsonImportExport'
import { useSettingsListWithDrafts } from './useSettingsListCrud'
import { SettingsListRow } from '../../components/SettingsListRow'

type Draft = {
  general_meaning: string
  typical_causes: string
  remediation: string
  action_required: boolean
}

function rowToDraft(r: EventTypeGuideRow): Draft {
  return {
    general_meaning: r.general_meaning ?? '',
    typical_causes: r.typical_causes ?? '',
    remediation: r.remediation ?? '',
    action_required: r.action_required,
  }
}

/**
 * 設定タブ「イベント種別ガイド」: イベント種別ごとの意味・原因・対処の登録・編集。
 */
export function EventTypeGuidesPanel({
  onError,
  active = true,
}: {
  onError: (e: string | null) => void
  /** サブタブが表示中か。隠れたら削除の確認を取りやめにする */
  active?: boolean
}) {
  const { confirm, dialog: confirmDialog } = useConfirmDialog(active)
  // 追加・変更・削除・インポートは admin だけ。エクスポートは operator 以上で、viewer には出さない
  // （閲覧は全ロール）
  const { hasRole } = useAuth()
  const canEdit = hasRole('admin')
  const canExport = hasRole('operator')
  const [newType, setNewType] = useState('')
  const [newMeaning, setNewMeaning] = useState('')
  const [newCauses, setNewCauses] = useState('')
  const [newRemediation, setNewRemediation] = useState('')
  const [newActionRequired, setNewActionRequired] = useState(false)

  const fetchList = useCallback(async () => {
    const data = await apiGet<unknown>('/api/event-type-guides')
    return eventTypeGuideListSchema.parse(data)
  }, [])

  const rowsToDrafts = useCallback((rows: readonly EventTypeGuideRow[]) => {
    const d: Record<number, Draft> = {}
    for (const r of rows) {
      d[r.id] = rowToDraft(r)
    }
    return d
  }, [])

  const { list, drafts: draft, setDrafts: setDraft, load } = useSettingsListWithDrafts({
    onError,
    fetchList,
    rowsToDrafts,
  })

  const {
    overwriteExisting, setOverwriteExisting,
    deleteNotInImport, setDeleteNotInImport,
    exportToFile, fileInputRef, onImportFileChange, openImportFilePicker,
  } = useSettingsJsonImportExport({
    exportFilenamePrefix: 'vea-event-type-guides',
    buildExportPayload: () => buildEventTypeGuidesExportPayload(list),
    fileSchema: eventTypeGuidesFileSchema,
    getImportItemCount: (file) => file.guides.length,
    buildImportRequestBody: (file, options) => ({
      overwrite_existing: options.overwriteExisting,
      delete_guides_not_in_import: options.deleteNotInImport,
      guides: file.guides,
    }),
    importPath: '/api/event-type-guides/import',
    importResponseSchema: eventTypeGuidesImportResponseSchema,
    destructiveMessages: EVENT_TYPE_GUIDES_DESTRUCTIVE_IMPORT_MESSAGES,
    confirm,
    formatFileParseError: formatEventTypeGuidesFileParseError,
    formatImportApiError: formatEventTypeGuidesImportApiError,
    onError,
    onImportComplete: load,
  })

  const add = async () => {
    const et = newType.trim()
    if (!et) {
      onError('イベント種別を入力してください')
      return
    }
    onError(null)
    try {
      await apiPost('/api/event-type-guides', {
        event_type: et,
        general_meaning: newMeaning.trim() || null,
        typical_causes: newCauses.trim() || null,
        remediation: newRemediation.trim() || null,
        action_required: newActionRequired,
      })
      setNewType('')
      setNewMeaning('')
      setNewCauses('')
      setNewRemediation('')
      setNewActionRequired(false)
      await load()
    } catch (e) {
      onError(toErrorMessage(e))
    }
  }

  const save = async (id: number) => {
    onError(null)
    const row = draft[id]
    if (!row) return
    try {
      await apiPatch(`/api/event-type-guides/${id}`, {
        general_meaning: row.general_meaning.trim() || null,
        typical_causes: row.typical_causes.trim() || null,
        remediation: row.remediation.trim() || null,
        action_required: row.action_required,
      })
      await load()
    } catch (e) {
      onError(toErrorMessage(e))
    }
  }

  const remove = async (guide: EventTypeGuideRow) => {
    const ok = await confirm({
      title: 'イベント種別ガイドの削除',
      message: (
        <>
          <p>イベント種別「{guide.event_type}」のガイドを削除しますか？</p>
          <p>意味・原因・対処方法の説明と、「対処が必要」の強調表示がなくなります。この操作は元に戻せません。</p>
        </>
      ),
      confirmLabel: '削除する',
      danger: true,
    })
    if (!ok) return
    onError(null)
    try {
      await apiDelete(`/api/event-type-guides/${guide.id}`)
      await load()
    } catch (e) {
      onError(toErrorMessage(e))
    }
  }

  return (
    <div className="panel">
      <p className="hint">
        イベント種別（event_type。収集したイベントの種別文字列と完全に一致するもの）ごとに、一般的な意味・想定される原因・対処方法をサーバーに保存します。「対処が必要」をオンにすると、概要タブとイベント一覧で該当する行を強調表示します。
      </p>

      {canExport && (
        <>
          <h2>{canEdit ? 'エクスポート・インポート' : 'エクスポート'}</h2>
          <p className="hint">
            {canEdit
              ? 'ガイドを JSON 形式でエクスポート・インポートできます。下の「インポート時のオプション」は、「ファイルからインポート」の場合にのみ適用されます。'
              : 'ガイドを JSON 形式でエクスポートできます。'}
          </p>
          {canEdit && (
            <>
              <fieldset className="score-rules-import-options">
                <legend className="score-rules-import-options__legend">インポート時のオプション</legend>
                <div className="form-grid score-rules-form score-rules-import-options__grid">
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={overwriteExisting}
                      onChange={(ev) => setOverwriteExisting(ev.target.checked)}
                      aria-label="既存の同一イベント種別を上書き"
                    />
                    既存の同一イベント種別を上書き
                  </label>
                  <label className="check">
                    <input
                      type="checkbox"
                      checked={deleteNotInImport}
                      onChange={(ev) => setDeleteNotInImport(ev.target.checked)}
                      aria-label="ファイルに含まれないイベント種別のガイドを削除"
                    />
                    ファイルに含まれないイベント種別のガイドを削除
                  </label>
                </div>
              </fieldset>
            </>
          )}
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
                  aria-label="イベント種別ガイド JSON を選択"
                  onChange={(ev) => void onImportFileChange(ev)}
                />
                <button
                  type="button"
                  className="btn btn--filled"
                  onClick={openImportFilePicker}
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
          <div className="form-grid score-rules-form event-type-guides-form">
            <label>
              イベント種別（完全一致）
              <input
                value={newType}
                onChange={(e) => setNewType(e.target.value)}
                placeholder="例: vim.event.VmPoweredOnEvent"
                autoComplete="off"
              />
            </label>
            <label>
              一般的な意味
              <textarea
                value={newMeaning}
                onChange={(e) => setNewMeaning(e.target.value)}
                rows={3}
                maxLength={8000}
                placeholder="このイベントが示すこと"
              />
            </label>
            <label>
              想定される原因
              <textarea
                value={newCauses}
                onChange={(e) => setNewCauses(e.target.value)}
                rows={3}
                maxLength={8000}
              />
            </label>
            <label>
              対処方法
              <textarea
                value={newRemediation}
                onChange={(e) => setNewRemediation(e.target.value)}
                rows={3}
                maxLength={8000}
              />
            </label>
            <label className="check">
              <input
                type="checkbox"
                checked={newActionRequired}
                onChange={(e) => setNewActionRequired(e.target.checked)}
                aria-label="対処が必要（一覧で強調）"
              />
              対処が必要（一覧で強調）
            </label>
          </div>
          <button type="button" className="btn btn--filled" onClick={() => void add()}>
            追加
          </button>
        </>
      )}

      <h2>一覧</h2>
      <p className="hint settings-list__hint">
        {canEdit
          ? '行をクリックすると展開され、内容の編集・保存・削除を行えます。'
          : '行をクリックすると展開され、内容を確認できます。'}
      </p>
      <ul className="settings-list event-type-guides-list">
        {list.map((r) => {
          const d = draft[r.id] ?? rowToDraft(r)
          const preview = formatEventTypeGuideCollapsedPreview(d, { maxChars: 200 })
          const summaryAria = `${r.event_type}、${d.action_required ? '要対処' : '対処不要'}`
          return (
            <SettingsListRow
              key={r.id}
              title={r.event_type}
              badges={
                d.action_required ? <span className="settings-row__badge settings-row__badge--danger">要対処</span> : null
              }
              preview={preview}
              ariaLabel={summaryAria}
            >
              <div className="settings-row__fields event-type-guides-edit-cells">
                <label className="check">
                  <input
                    type="checkbox"
                    checked={draft[r.id]?.action_required ?? false}
                    disabled={!canEdit}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        [r.id]: { ...(prev[r.id] ?? rowToDraft(r)), action_required: e.target.checked },
                      }))
                    }
                    aria-label={`${r.event_type} は対処が必要`}
                  />
                  対処が必要（一覧で強調）
                </label>
                <label>
                  一般的な意味
                  <textarea
                    className="event-type-guides-textarea"
                    readOnly={!canEdit}
                    aria-label={`${r.event_type} の一般的な意味`}
                    value={draft[r.id]?.general_meaning ?? ''}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        [r.id]: { ...(prev[r.id] ?? rowToDraft(r)), general_meaning: e.target.value },
                      }))
                    }
                    rows={2}
                    maxLength={8000}
                  />
                </label>
                <label>
                  想定される原因
                  <textarea
                    className="event-type-guides-textarea"
                    readOnly={!canEdit}
                    aria-label={`${r.event_type} の想定される原因`}
                    value={draft[r.id]?.typical_causes ?? ''}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        [r.id]: { ...(prev[r.id] ?? rowToDraft(r)), typical_causes: e.target.value },
                      }))
                    }
                    rows={2}
                    maxLength={8000}
                  />
                </label>
                <label>
                  対処方法
                  <textarea
                    className="event-type-guides-textarea"
                    readOnly={!canEdit}
                    aria-label={`${r.event_type} の対処方法`}
                    value={draft[r.id]?.remediation ?? ''}
                    onChange={(e) =>
                      setDraft((prev) => ({
                        ...prev,
                        [r.id]: { ...(prev[r.id] ?? rowToDraft(r)), remediation: e.target.value },
                      }))
                    }
                    rows={2}
                    maxLength={8000}
                  />
                </label>
              </div>
              {canEdit && (
                <>
                  <div className="settings-row__actions">
                    <button type="button" className="btn btn--filled" onClick={() => void save(r.id)}>
                      保存
                    </button>
                    <button type="button" className="btn btn--danger" onClick={() => void remove(r)}>
                      削除
                    </button>
                  </div>
                </>
              )}
            </SettingsListRow>
          )
        })}
      </ul>
      {confirmDialog}
    </div>
  )
}
