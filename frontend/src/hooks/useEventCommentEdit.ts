import { useCallback, useRef, useState } from 'react'
import type { Dispatch, SetStateAction } from 'react'

import { apiPatch } from '../api'
import type { EventRow } from '../api/schemas'
import { eventRowSchema } from '../api/schemas'
import { toErrorMessage } from '../utils/errors'

export type UseEventCommentEditConfig = {
  onError: (msg: string | null) => void
  setRows?: Dispatch<SetStateAction<EventRow[]>>
  /** 保存に成功した直後に呼ぶ（サーバが返した行）。一覧の取得中の応答で保存した値を戻さないために使う。 */
  onSaved?: (updated: EventRow) => void
  /** テスト差し替え用。未指定時は apiPatch を使用。 */
  patchComment?: (eventId: number, commentDraft: string) => Promise<EventRow>
}

/**
 * イベント一覧の運用メモ（user_comment）編集状態と保存処理。
 */
export function useEventCommentEdit(config: UseEventCommentEditConfig) {
  const { onError, setRows, onSaved, patchComment = defaultPatchComment } = config
  const [editingCommentId, setEditingCommentId] = useState<number | null>(null)
  const [commentDraft, setCommentDraft] = useState('')
  /** 保存中。連打で 2 つの保存の応答の順序が入れ替わり、古いメモが表示に残らないようにする。 */
  const [savingComment, setSavingComment] = useState(false)
  const savingRef = useRef(false)

  const beginCommentEdit = useCallback((event: EventRow) => {
    setEditingCommentId(event.id)
    setCommentDraft(event.user_comment ?? '')
  }, [])

  const cancelCommentEdit = useCallback(() => {
    setEditingCommentId(null)
    setCommentDraft('')
  }, [])

  const resetCommentEdit = useCallback(() => {
    setEditingCommentId(null)
    setCommentDraft('')
  }, [])

  const saveComment = useCallback(
    async (eventId: number) => {
      if (savingRef.current) return
      savingRef.current = true
      setSavingComment(true)
      onError(null)
      try {
        const updated = await patchComment(eventId, commentDraft)
        onSaved?.(updated)
        if (setRows) {
          setRows((prev) => prev.map((r) => (r.id === eventId ? { ...r, ...updated } : r)))
        }
        resetCommentEdit()
      } catch (e) {
        onError(toErrorMessage(e))
      } finally {
        savingRef.current = false
        setSavingComment(false)
      }
    },
    [commentDraft, onError, onSaved, patchComment, resetCommentEdit, setRows],
  )

  return {
    editingCommentId,
    commentDraft,
    setCommentDraft,
    savingComment,
    beginCommentEdit,
    cancelCommentEdit,
    resetCommentEdit,
    saveComment,
  }
}

async function defaultPatchComment(eventId: number, commentDraft: string): Promise<EventRow> {
  const raw = await apiPatch<unknown>(`/api/events/${eventId}`, {
    user_comment: commentDraft.trim() === '' ? null : commentDraft,
  })
  return eventRowSchema.parse(raw)
}
