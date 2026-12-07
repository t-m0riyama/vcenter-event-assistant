/**
 * @vitest-environment happy-dom
 */
import { renderHook, act } from '@testing-library/react'
import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { z } from 'zod'

import { useSettingsJsonImportExport } from './useSettingsJsonImportExport'
import { SCORE_RULES_DESTRUCTIVE_IMPORT_MESSAGES } from './confirmDestructiveImport'

const fileSchema = z.object({
  format: z.literal('test'),
  version: z.number(),
  rules: z.array(z.object({ event_type: z.string(), score_delta: z.number() })),
})

describe('useSettingsJsonImportExport', () => {
  const onError = vi.fn()
  const onImportComplete = vi.fn().mockResolvedValue(undefined)
  const downloadJsonFile = vi.fn()
  const confirm = vi.fn(async () => true)

  beforeEach(() => {
    onError.mockReset()
    onImportComplete.mockReset().mockResolvedValue(undefined)
    downloadJsonFile.mockReset()
    confirm.mockReset().mockResolvedValue(true)
    // ブラウザ標準の confirm() は使わない
    vi.stubGlobal('confirm', vi.fn(() => false))
  })

  afterEach(() => {
    vi.unstubAllGlobals()
    vi.restoreAllMocks()
  })

  function makeConfig() {
    return {
      exportFilenamePrefix: 'vea-test-rules',
      buildExportPayload: () => ({ format: 'test', version: 1, rules: [] }),
      fileSchema,
      getImportItemCount: (file: z.infer<typeof fileSchema>) => file.rules.length,
      buildImportRequestBody: (
        file: z.infer<typeof fileSchema>,
        options: { overwriteExisting: boolean; deleteNotInImport: boolean },
      ) => ({
        overwrite_existing: options.overwriteExisting,
        delete_rules_not_in_import: options.deleteNotInImport,
        rules: file.rules,
      }),
      importPath: '/api/event-score-rules/import',
      importResponseSchema: z.object({ rules_count: z.number() }),
      destructiveMessages: SCORE_RULES_DESTRUCTIVE_IMPORT_MESSAGES,
      confirm,
      formatFileParseError: () => 'parse error',
      formatImportApiError: () => 'api error',
      onError,
      onImportComplete,
      downloadJsonFile,
    }
  }

  it('exportToFile が payload を JSON ダウンロードする', () => {
    const { result } = renderHook(() => useSettingsJsonImportExport(makeConfig()))
    act(() => {
      result.current.exportToFile()
    })
    expect(onError).toHaveBeenCalledWith(null)
    expect(downloadJsonFile).toHaveBeenCalledWith(
      expect.stringMatching(/^vea-test-rules-\d{4}-\d{2}-\d{2}\.json$/),
      { format: 'test', version: 1, rules: [] },
    )
  })

  it('有効な import ファイルで API POST 後に onImportComplete を呼ぶ', async () => {
    const apiPost = vi.fn().mockResolvedValue({ rules_count: 1 })
    const { result } = renderHook(() =>
      useSettingsJsonImportExport({ ...makeConfig(), apiPost }),
    )

    const file = new File(
      [JSON.stringify({ format: 'test', version: 1, rules: [{ event_type: 'a', score_delta: 1 }] })],
      'rules.json',
      { type: 'application/json' },
    )
    const input = document.createElement('input')
    input.type = 'file'
    const dt = new DataTransfer()
    dt.items.add(file)
    input.files = dt.files

    await act(async () => {
      await result.current.onImportFileChange({ target: input } as React.ChangeEvent<HTMLInputElement>)
    })

    expect(apiPost).toHaveBeenCalledWith('/api/event-score-rules/import', {
      overwrite_existing: true,
      delete_rules_not_in_import: false,
      rules: [{ event_type: 'a', score_delta: 1 }],
    })
    expect(onImportComplete).toHaveBeenCalled()
  })

  function fileEvent(rules: { event_type: string; score_delta: number }[]) {
    const file = new File([JSON.stringify({ format: 'test', version: 1, rules })], 'rules.json', { type: 'application/json' })
    const input = document.createElement('input')
    input.type = 'file'
    const dt = new DataTransfer()
    dt.items.add(file)
    input.files = dt.files
    return { target: input } as React.ChangeEvent<HTMLInputElement>
  }

  it('「ファイルに含まれない項目を削除」がオフなら確認せずに送る', async () => {
    const apiPost = vi.fn().mockResolvedValue({ rules_count: 1 })
    const { result } = renderHook(() => useSettingsJsonImportExport({ ...makeConfig(), apiPost }))
    await act(async () => {
      await result.current.onImportFileChange(fileEvent([{ event_type: 'a', score_delta: 1 }]))
    })
    expect(confirm).not.toHaveBeenCalled()
    expect(apiPost).toHaveBeenCalled()
    expect(globalThis.confirm).not.toHaveBeenCalled()
  })

  it('空のファイルで削除をオンにしたら、確認も送信もせずに知らせる（サーバーは 422 で断る）', async () => {
    const apiPost = vi.fn()
    const { result } = renderHook(() => useSettingsJsonImportExport({ ...makeConfig(), apiPost }))
    act(() => result.current.setDeleteNotInImport(true))
    await act(async () => {
      await result.current.onImportFileChange(fileEvent([]))
    })
    expect(confirm).not.toHaveBeenCalled()
    expect(apiPost).not.toHaveBeenCalled()
    expect(onError).toHaveBeenLastCalledWith(expect.stringContaining('ファイル「rules.json」にはスコアルールが含まれていません。'))
  })

  it.each([
    [true, 1],
    [false, 0],
  ])('削除を伴う取り込みは、アプリの確認ダイアログで確かめる（確定: %s → 送信 %i 回）', async (ok, posts) => {
    confirm.mockResolvedValue(ok)
    const apiPost = vi.fn().mockResolvedValue({ rules_count: 1 })
    const { result } = renderHook(() => useSettingsJsonImportExport({ ...makeConfig(), apiPost }))
    act(() => result.current.setDeleteNotInImport(true))
    await act(async () => {
      await result.current.onImportFileChange(fileEvent([{ event_type: 'a', score_delta: 1 }]))
    })
    expect(confirm).toHaveBeenCalledWith(expect.objectContaining({ title: 'スコアルールの取り込み', confirmLabel: '取り込む', danger: true }))
    expect(apiPost).toHaveBeenCalledTimes(posts)
    if (ok) expect(apiPost.mock.calls[0][1]).toMatchObject({ delete_rules_not_in_import: true })
    expect(globalThis.confirm).not.toHaveBeenCalled()
  })
})
