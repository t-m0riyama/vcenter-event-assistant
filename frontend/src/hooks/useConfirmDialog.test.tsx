/**
 * @vitest-environment happy-dom
 */
import { act, fireEvent, render, screen } from '@testing-library/react'
import { StrictMode } from 'react'
import { describe, expect, it } from 'vitest'

import type { ConfirmOptions } from '../components/ConfirmDialog'
import { useConfirmDialog } from './useConfirmDialog'

const OPTIONS: ConfirmOptions = {
  title: 'vCenter の削除',
  message: <p>vCenter「lab」を削除しますか？</p>,
  confirmLabel: '削除する',
  danger: true,
}

function Harness({ onResult, active = true }: { readonly onResult: (ok: boolean) => void; readonly active?: boolean }) {
  const { confirm, dialog } = useConfirmDialog(active)
  return (
    <>
      <button type="button" onClick={() => void confirm(OPTIONS).then(onResult)}>
        開く
      </button>
      {dialog}
    </>
  )
}

function open() {
  const results: boolean[] = []
  const view = render(<Harness onResult={(ok) => results.push(ok)} />)
  fireEvent.click(screen.getByRole('button', { name: '開く' }))
  return { results, view }
}

describe('useConfirmDialog', () => {
  it('対象を書いた文と操作名のボタンを出し、最初のフォーカスはキャンセルに置く', () => {
    open()
    const dialog = screen.getByRole('alertdialog', { name: 'vCenter の削除' })
    expect(dialog).toHaveAccessibleDescription('vCenter「lab」を削除しますか？')
    expect(screen.getByRole('button', { name: '削除する' })).toHaveClass('btn--danger')
    expect(screen.getByRole('button', { name: 'キャンセル' })).toHaveFocus()
  })

  it('確定で true を返して閉じる', async () => {
    const { results } = open()
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '削除する' })))
    expect(results).toEqual([true])
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })

  it('キャンセルで false を返して閉じる', async () => {
    const { results } = open()
    await act(async () => fireEvent.click(screen.getByRole('button', { name: 'キャンセル' })))
    expect(results).toEqual([false])
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })

  it('Esc などでダイアログが閉じられたら false を返す', async () => {
    const { results } = open()
    const dialog = screen.getByRole('alertdialog') as HTMLDialogElement
    await act(async () => {
      dialog.close()
      dialog.dispatchEvent(new Event('close'))
    })
    expect(results).toEqual([false])
  })

  it('開いたまま画面を離れたら false を返す', async () => {
    const { results, view } = open()
    view.unmount()
    await act(async () => {})
    expect(results).toEqual([false])
  })

  it('開いたままパネルが隠れたら（タブの移動）、false を返して閉じる', async () => {
    const results: boolean[] = []
    const view = render(<Harness onResult={(ok) => results.push(ok)} />)
    fireEvent.click(screen.getByRole('button', { name: '開く' }))
    expect(screen.getByRole('alertdialog')).toBeInTheDocument()
    await act(async () => view.rerender(<Harness onResult={(ok) => results.push(ok)} active={false} />))
    expect(results).toEqual([false])
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  })

  it('StrictMode でも、開いた確認を取りやめにせず、確定で true を返す', async () => {
    const results: boolean[] = []
    render(
      <StrictMode>
        <Harness onResult={(ok) => results.push(ok)} />
      </StrictMode>,
    )
    fireEvent.click(screen.getByRole('button', { name: '開く' }))
    expect(screen.getByRole('alertdialog')).toBeInTheDocument()
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '削除する' })))
    expect(results).toEqual([true])
  })

  it('開いたまま次の確認を開いたら、前の確認には false を返し、新しい確認だけを残す', async () => {
    const { results } = open()
    fireEvent.click(screen.getByRole('button', { name: '開く', hidden: true }))
    expect(screen.getAllByRole('alertdialog')).toHaveLength(1)
    await act(async () => fireEvent.click(screen.getByRole('button', { name: '削除する' })))
    expect(results).toEqual([false, true])
  })
})
