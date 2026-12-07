/**
 * チャットのサンプル質問を追加・編集・削除し、JSON でエクスポート・インポートする設定パネル。
 */
import { useCallback, useRef, useState } from 'react'

import type { ChatSamplePromptRow } from '../chat/chatSamplePromptTypes'
import { getInitialChatSamplePromptsSnapshot } from '../chat/defaultChatSamplePrompts'
import { downloadJsonFile } from '../../utils/downloadJsonFile'
import { toErrorMessage } from '../../utils/errors'
import { randomId } from '../../utils/randomId'
import { useChatSamplePrompts } from '../../preferences/useChatSamplePrompts'
import { SettingsListRow } from '../../components/SettingsListRow'
import { useConfirmDialog } from '../../hooks/useConfirmDialog'
import {
  buildChatSamplePromptsExportPayload,
  chatSamplePromptsFileSchema,
  mergeChatSamplePromptsImport,
  type ChatSamplePromptsFile,
} from './chatSamplePromptsFile'
import { formatChatSamplePromptsFileParseError } from './chatSamplePromptsImportErrors'
import {
  CHAT_SAMPLE_PROMPTS_DESTRUCTIVE_IMPORT_MESSAGES,
  destructiveImportConfirmOptions,
} from './importExport/confirmDestructiveImport'

/** チャットサンプルプロンプト設定パネル。 */
export function ChatSamplePromptsPanel({
  onError,
  active = true,
}: {
  onError: (e: string | null) => void
  /** サブタブが表示中か。隠れたら確認を取りやめにする */
  active?: boolean
}) {
  const { chatSamplePrompts, setChatSamplePrompts } = useChatSamplePrompts()
  const { confirm, dialog: confirmDialog } = useConfirmDialog(active)
  const [overwriteExisting, setOverwriteExisting] = useState(true)
  const [deleteSamplesNotInImport, setDeleteSamplesNotInImport] = useState(false)
  /** この画面で追加した行（最初から開いて、すぐ編集できるようにする）。 */
  const [addedIds, setAddedIds] = useState<ReadonlySet<string>>(() => new Set())
  const fileInputRef = useRef<HTMLInputElement>(null)

  const addRow = useCallback(() => {
    const row: ChatSamplePromptRow = {
      id: randomId(),
      label: '新しいサンプル',
      text: 'ここに質問文を入力してください。',
    }
    setChatSamplePrompts([...chatSamplePrompts, row])
    setAddedIds((prev) => new Set(prev).add(row.id))
  }, [chatSamplePrompts, setChatSamplePrompts])

  const updateRow = useCallback(
    (id: string, patch: Partial<Pick<ChatSamplePromptRow, 'label' | 'text'>>) => {
      setChatSamplePrompts(
        chatSamplePrompts.map((r) => (r.id === id ? { ...r, ...patch } : r)),
      )
    },
    [chatSamplePrompts, setChatSamplePrompts],
  )

  const removeRow = useCallback(
    (id: string) => {
      setChatSamplePrompts(chatSamplePrompts.filter((r) => r.id !== id))
    },
    [chatSamplePrompts, setChatSamplePrompts],
  )

  const resetToInitialSamples = useCallback(async () => {
    const ok = await confirm({
      title: '既定のサンプルに戻す',
      message: (
        <>
          <p>サンプルの質問を、アプリに同梱の既定のサンプルに戻しますか？</p>
          <p>編集した内容と追加したサンプルはすべて失われます。この操作は元に戻せません。</p>
        </>
      ),
      confirmLabel: '既定に戻す',
      danger: true,
    })
    if (!ok) return
    onError(null)
    setChatSamplePrompts(getInitialChatSamplePromptsSnapshot())
  }, [confirm, onError, setChatSamplePrompts])

  const exportToFile = () => {
    onError(null)
    try {
      const payload = buildChatSamplePromptsExportPayload(chatSamplePrompts)
      const name = `vea-chat-sample-prompts-${new Date().toISOString().slice(0, 10)}.json`
      downloadJsonFile(name, payload)
    } catch (e) {
      onError(toErrorMessage(e))
    }
  }

  const onImportFileChange = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0]
    e.target.value = ''
    if (!file) return

    let parsedFile: ChatSamplePromptsFile
    try {
      const text = await file.text()
      const json: unknown = JSON.parse(text)
      parsedFile = chatSamplePromptsFileSchema.parse(json)
    } catch (err) {
      onError(formatChatSamplePromptsFileParseError(err))
      return
    }

    const confirmOptions = destructiveImportConfirmOptions(
      deleteSamplesNotInImport,
      parsedFile.samples.length,
      file.name,
      CHAT_SAMPLE_PROMPTS_DESTRUCTIVE_IMPORT_MESSAGES,
    )
    if (confirmOptions && !(await confirm(confirmOptions))) return

    onError(null)
    try {
      const merged = mergeChatSamplePromptsImport(chatSamplePrompts, parsedFile.samples, {
        overwriteExisting,
        deleteNotInImport: deleteSamplesNotInImport,
      })
      setChatSamplePrompts(merged)
    } catch (err) {
      onError(toErrorMessage(err))
    }
  }

  return (
    <div className="panel">
      <p className="hint">
        チャットタブの「サンプルの質問」に表示する行を編集します。設定はこのブラウザの localStorage に保存されます。既定の行も、ここから編集・削除できます。
      </p>

      <h2>エクスポート・インポート</h2>
      <p className="hint">
        サンプルの一覧を JSON 形式でエクスポート・インポートできます。下の「インポート時のオプション」は、「ファイルからインポート」の場合にのみ適用されます。
      </p>
      <fieldset className="score-rules-import-options">
        <legend className="score-rules-import-options__legend">インポート時のオプション</legend>
        <div className="form-grid score-rules-form score-rules-import-options__grid">
          <label className="check">
            <input
              type="checkbox"
              checked={overwriteExisting}
              onChange={(ev) => setOverwriteExisting(ev.target.checked)}
              aria-label="既存の同一 id を上書き"
            />
            既存の同一 id を上書き
          </label>
          <label className="check">
            <input
              type="checkbox"
              checked={deleteSamplesNotInImport}
              onChange={(ev) => setDeleteSamplesNotInImport(ev.target.checked)}
              aria-label="ファイルに含まれない id のサンプルを削除"
            />
            ファイルに含まれない id のサンプルを削除
          </label>
        </div>
      </fieldset>
      <div className="score-rules-file-actions">
        <button type="button" className="btn btn--gray" onClick={exportToFile}>
          ファイルにエクスポート
        </button>
        <input
          ref={fileInputRef}
          type="file"
          accept="application/json,.json"
          className="hidden-file-input"
          aria-label="プロンプトスニペット JSON を選択"
          onChange={(ev) => void onImportFileChange(ev)}
        />
        <button
          type="button"
          className="btn btn--filled"
          onClick={() => fileInputRef.current?.click()}
        >
          ファイルからインポート
        </button>
      </div>

      <h2>一覧</h2>
      <p className="hint settings-list__hint">
        ラベルと本文の両方が入力されている行のみ、チャットタブのサンプルとして表示されます。行をクリックすると展開され、内容を編集できます（変更は直ちに保存されます）。
      </p>
      <p className="hint settings-list__hint">
        「既定に戻す」を押すと、一覧はアプリに同梱されている初期のサンプルのみに置き換えられます（編集・追加した行は失われます）。
      </p>
      <div className="chat-custom-samples-actions">
        <button type="button" className="btn btn--gray" onClick={addRow}>
          サンプルを追加
        </button>
        <button type="button" className="btn btn--gray" onClick={() => void resetToInitialSamples()}>
          既定に戻す
        </button>
      </div>
      <ul className="settings-list chat-custom-samples-list">
        {chatSamplePrompts.map((row) => {
          const label = row.label.trim()
          const incomplete = !label || !row.text.trim()
          return (
            <SettingsListRow
              key={row.id}
              title={label || '（表示ラベルなし）'}
              badges={
                incomplete ? (
                  <span className="settings-row__badge settings-row__badge--caution">チャットに表示されません</span>
                ) : null
              }
              preview={row.text.trim() || undefined}
              ariaLabel={`${label || '表示ラベルなし'}${incomplete ? '、チャットに表示されません' : ''}`}
              defaultOpen={addedIds.has(row.id)}
            >
              <div className="settings-row__fields">
                <label>
                  表示ラベル
                  <input
                    type="text"
                    value={row.label}
                    onChange={(e) => {
                      updateRow(row.id, { label: e.target.value })
                    }}
                    aria-label={`サンプル ${row.id} の表示ラベル`}
                  />
                </label>
                <label>
                  質問本文
                  <textarea
                    value={row.text}
                    rows={8}
                    onChange={(e) => {
                      updateRow(row.id, { text: e.target.value })
                    }}
                    aria-label={`サンプル ${row.id} の質問本文`}
                  />
                </label>
              </div>
              <div className="settings-row__actions">
                <button
                  type="button"
                  className="btn btn--danger"
                  onClick={() => {
                    removeRow(row.id)
                  }}
                >
                  削除
                </button>
              </div>
            </SettingsListRow>
          )
        })}
      </ul>
      {chatSamplePrompts.length === 0 && (
        <p className="hint">サンプルはありません。「サンプルを追加」から作成できます。</p>
      )}
      {confirmDialog}
    </div>
  )
}
