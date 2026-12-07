import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { INITIAL_CHAT_SAMPLE_PROMPTS } from '../chat/defaultChatSamplePrompts'
import {
  CHAT_CUSTOM_SAMPLE_PROMPTS_STORAGE_KEY,
  CHAT_SAMPLE_PROMPTS_STORAGE_KEY,
} from '../../preferences/chatSamplePromptsStorage'
import { ChatSamplePromptsProvider } from '../../preferences/ChatSamplePromptsProvider'
import { ChatSamplePromptsPanel } from './ChatSamplePromptsPanel'

describe('ChatSamplePromptsPanel', () => {
  afterEach(() => {
    localStorage.removeItem(CHAT_SAMPLE_PROMPTS_STORAGE_KEY)
    localStorage.removeItem(CHAT_CUSTOM_SAMPLE_PROMPTS_STORAGE_KEY)
    vi.restoreAllMocks()
  })

  it('サンプルを追加すると localStorage に保存され、一覧に行が増える', async () => {
    render(
      <ChatSamplePromptsProvider>
        <ChatSamplePromptsPanel onError={vi.fn()} />
      </ChatSamplePromptsProvider>,
    )

    fireEvent.click(screen.getByRole('button', { name: 'サンプルを追加' }))

    await waitFor(() => {
      const raw = localStorage.getItem(CHAT_SAMPLE_PROMPTS_STORAGE_KEY)
      expect(raw).toBeTruthy()
      const parsed = JSON.parse(String(raw)) as { label: string }[]
      expect(parsed.length).toBe(INITIAL_CHAT_SAMPLE_PROMPTS.length + 1)
      expect(parsed.some((r) => r.label === '新しいサンプル')).toBe(true)
    })
    // 既存の行は折りたたみ、追加した行だけ開いてすぐ編集できる
    const added = screen.getByLabelText(/^新しいサンプル$/).closest('details')
    expect(added).toHaveAttribute('open')
    const first = screen.getByLabelText(`サンプル ${INITIAL_CHAT_SAMPLE_PROMPTS[0].id} の表示ラベル`).closest('details')
    expect(first).not.toHaveAttribute('open')
  })

  it('既定 id の行を削除できる', async () => {
    const targetId = INITIAL_CHAT_SAMPLE_PROMPTS[0].id
    localStorage.setItem(CHAT_SAMPLE_PROMPTS_STORAGE_KEY, JSON.stringify([...INITIAL_CHAT_SAMPLE_PROMPTS]))

    render(
      <ChatSamplePromptsProvider>
        <ChatSamplePromptsPanel onError={vi.fn()} />
      </ChatSamplePromptsProvider>,
    )

    const labelInput = screen.getByLabelText(`サンプル ${targetId} の表示ラベル`)
    const row = labelInput.closest('li')
    expect(row).toBeTruthy()
    fireEvent.click(within(row as HTMLElement).getByRole('button', { name: '削除' }))

    await waitFor(() => {
      const raw = localStorage.getItem(CHAT_SAMPLE_PROMPTS_STORAGE_KEY)
      const parsed = JSON.parse(String(raw)) as { id: string }[]
      expect(parsed.some((r) => r.id === targetId)).toBe(false)
    })
  })

  function renderPanel(active = true) {
    return render(
      <ChatSamplePromptsProvider>
        <ChatSamplePromptsPanel onError={vi.fn()} active={active} />
      </ChatSamplePromptsProvider>,
    )
  }

  function storedSamples() {
    return JSON.parse(String(localStorage.getItem(CHAT_SAMPLE_PROMPTS_STORAGE_KEY))) as unknown
  }

  const extra = { id: 'custom-x', label: 'X', text: 'Y' }

  it('既定に戻すは、アプリの確認ダイアログで確かめてから初期サンプルのみにする', async () => {
    vi.spyOn(window, 'confirm').mockReturnValue(false)
    localStorage.setItem(CHAT_SAMPLE_PROMPTS_STORAGE_KEY, JSON.stringify([...INITIAL_CHAT_SAMPLE_PROMPTS, extra]))
    renderPanel()

    fireEvent.click(screen.getByRole('button', { name: '既定に戻す' }))
    const dialog = await screen.findByRole('alertdialog', { name: '既定のサンプルに戻す' })
    expect(dialog).toHaveTextContent('編集した内容と追加したサンプルはすべて失われます。この操作は元に戻せません。')
    fireEvent.click(within(dialog).getByRole('button', { name: '既定に戻す' }))

    await waitFor(() => expect(storedSamples()).toEqual([...INITIAL_CHAT_SAMPLE_PROMPTS]))
    expect(window.confirm).not.toHaveBeenCalled()
  })

  it('既定に戻すの確認でキャンセルしたら一覧は変わらない', async () => {
    const before = [...INITIAL_CHAT_SAMPLE_PROMPTS, extra]
    localStorage.setItem(CHAT_SAMPLE_PROMPTS_STORAGE_KEY, JSON.stringify(before))
    renderPanel()

    fireEvent.click(screen.getByRole('button', { name: '既定に戻す' }))
    const dialog = await screen.findByRole('alertdialog', { name: '既定のサンプルに戻す' })
    fireEvent.click(within(dialog).getByRole('button', { name: 'キャンセル' }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    expect(screen.getByLabelText('サンプル custom-x の表示ラベル')).toBeInTheDocument()
    expect(storedSamples()).toEqual(before)
  })

  it('確認を開いたままサブタブを離れたら、確認を取りやめにして一覧を変えない', async () => {
    const before = [...INITIAL_CHAT_SAMPLE_PROMPTS, extra]
    localStorage.setItem(CHAT_SAMPLE_PROMPTS_STORAGE_KEY, JSON.stringify(before))
    const view = renderPanel()
    fireEvent.click(screen.getByRole('button', { name: '既定に戻す' }))
    await screen.findByRole('alertdialog', { name: '既定のサンプルに戻す' })
    view.rerender(
      <ChatSamplePromptsProvider>
        <ChatSamplePromptsPanel onError={vi.fn()} active={false} />
      </ChatSamplePromptsProvider>,
    )
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    view.rerender(
      <ChatSamplePromptsProvider>
        <ChatSamplePromptsPanel onError={vi.fn()} active />
      </ChatSamplePromptsProvider>,
    )
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
    expect(storedSamples()).toEqual(before)
  })

  it.each([
    ['取り込む', [{ id: 'from-file', label: 'F', text: 'G' }]],
    ['キャンセル', null],
  ])('削除を伴う取り込みは、ファイル名と件数を示して確かめる（%s）', async (label, expected) => {
    const before = [...INITIAL_CHAT_SAMPLE_PROMPTS, extra]
    localStorage.setItem(CHAT_SAMPLE_PROMPTS_STORAGE_KEY, JSON.stringify(before))
    renderPanel()
    fireEvent.click(screen.getByLabelText('ファイルに含まれない id のサンプルを削除'))
    const file = new File(
      [JSON.stringify({ format: 'vea-chat-sample-prompts', version: 1, exported_at: '2026-12-07T00:00:00Z', samples: [{ id: 'from-file', label: 'F', text: 'G' }] })],
      'samples.json',
      { type: 'application/json' },
    )
    fireEvent.change(screen.getByLabelText('プロンプトスニペット JSON を選択'), { target: { files: [file] } })
    const dialog = await screen.findByRole('alertdialog', { name: 'サンプルの質問の取り込み' })
    expect(dialog).toHaveTextContent('ファイル「samples.json」の 1 件を取り込みますか？')
    expect(dialog).toHaveTextContent('ファイルに含まれない id のサンプルは削除されます。この操作は元に戻せません。')
    fireEvent.click(within(dialog).getByRole('button', { name: label }))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument())
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(storedSamples()).toEqual(expected ?? before)
  })
})
