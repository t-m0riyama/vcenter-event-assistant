import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { expect } from 'vitest'

/**
 * アプリの確認ダイアログ（hooks/useConfirmDialog.tsx）を待って、ボタンを押す。開いていた確認を返す。
 * 見出しを渡すと、その確認だけを待つ。
 */
export async function answerConfirm(label: string, title?: string): Promise<HTMLElement> {
  const dialog = await screen.findByRole('alertdialog', title ? { name: title } : {})
  fireEvent.click(within(dialog).getByRole('button', { name: label }))
  await waitFor(() => expect(dialog).not.toBeInTheDocument())
  return dialog
}
