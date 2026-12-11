import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { formatIsoInTimeZone } from '../../datetime/formatIsoInTimeZone'
import { GENERATED, ORIGINAL_HOST } from '../../test/incidentLlmFixtures'
import { LlmResult } from './LlmResult'

describe('LlmResult', () => {
  it('3 つの区画ごとに文を出し、元の名前に戻した文をそのまま出す。文の無い区画はそう書く', () => {
    render(<LlmResult text={GENERATED} dropped={0} timeZone="UTC" />)
    const result = screen.getByRole('region', { name: 'LLM の文（調査の要約）' })
    const summary = within(result).getByRole('list', { name: '期間のまとめ' })
    expect(summary).toHaveTextContent(`${ORIGINAL_HOST} の接続が切れました。`)
    expect(within(result).getByRole('list', { name: '疑う点' })).toHaveTextContent('管理ネットワークの断を疑います。')
    expect(within(result).getByText('次に確かめること').parentElement).toHaveTextContent('この区画の文はありません。')
  })

  it('根拠は時刻があればタイムラインへのリンク、無ければ文字だけ。切った文には印を付ける', () => {
    render(<LlmResult text={GENERATED} dropped={0} timeZone="UTC" />)
    const suspects = screen.getByRole('list', { name: '疑う点' })
    const link = within(suspects).getByRole('link', { name: /2026-03-22 00:10 UTC イベント/ })
    expect(link.getAttribute('href')).toMatch(/^#\/timeline/)
    expect(link.getAttribute('href')).toContain(encodeURIComponent('2026-03-22T00:10:00.000Z'))
    expect(within(suspects).getByText('保存した結果').tagName).not.toBe('A')
    expect(suspects).toHaveTextContent('（300 字で切りました）')
    expect(screen.getByRole('list', { name: '期間のまとめ' })).not.toHaveTextContent('300 字で切りました')
  })

  it('LLM が書いた文であること・原因を断定しないこと・名前は根拠で確かめることと、モデルと生成の時刻を出す', () => {
    render(<LlmResult text={GENERATED} dropped={0} timeZone="UTC" />)
    const result = screen.getByRole('region', { name: 'LLM の文（調査の要約）' })
    expect(result).toHaveTextContent('LLM が書いた文です')
    expect(result).toHaveTextContent('原因を断定するものではありません')
    expect(result).toHaveTextContent('根拠の行のリンクで確かめてください')
    expect(result).toHaveTextContent('openai / gpt-test')
    expect(result).toHaveTextContent(`生成: ${formatIsoInTimeZone(GENERATED.generated_at, 'UTC')}（alice）`)
    expect(result).not.toHaveTextContent('表示していません')
  })

  it('捨てた項目の数を出す', () => {
    render(<LlmResult text={GENERATED} dropped={2} timeZone="UTC" />)
    expect(screen.getByText('LLM の出力のうち 2 件は、根拠が無い・形が崩れていたため表示していません。')).toBeInTheDocument()
  })

  it('文の無い区画は、検証で捨てた項目があればそれも書く（見つからなかったのとは分ける）。数の分からない文では書かない', () => {
    const { unmount } = render(<LlmResult text={GENERATED} dropped={2} timeZone="UTC" />)
    expect(screen.getByText('次に確かめること').parentElement).toHaveTextContent('この区画の文はありません（検証で捨てた項目があります）。')
    unmount()
    render(<LlmResult text={GENERATED} dropped={null} timeZone="UTC" />)
    expect(screen.getByText('次に確かめること').parentElement).toHaveTextContent('この区画の文はありません。')
    expect(screen.queryByText(/表示していません/)).toBeNull()
  })

  it('根拠のリンクは今のタイムラインの条件を置き換えることを、本文とリンクの title で知らせる', () => {
    render(<LlmResult text={GENERATED} dropped={0} timeZone="UTC" />)
    const result = screen.getByRole('region', { name: 'LLM の文（調査の要約）' })
    expect(result).toHaveTextContent('根拠のリンクを開くと、今のタイムラインの期間と条件を、その行の時刻の前後に置き換えます')
    const link = within(result).getAllByRole('link')[0]
    expect(link).toHaveAttribute('title', expect.stringContaining('今のタイムラインの条件を置き換えます'))
  })

  it('見出しは読み上げの移動先にできる（tabIndex=-1）', () => {
    render(<LlmResult text={GENERATED} dropped={0} timeZone="UTC" />)
    expect(screen.getByRole('heading', { name: 'LLM の文（調査の要約）' })).toHaveAttribute('tabindex', '-1')
  })

  it('Markdown のリンクや HTML を含む文も、文字のまま出してリンクや要素にしない', () => {
    const text = {
      ...GENERATED,
      body: {
        period_summary: [{ text: '<b>太字</b> [x](javascript:alert(1)) <img src=x onerror=alert(1)>', refs: ['S1'], truncated: false }],
        suspects: [], next_checks: [],
      },
    }
    const { container } = render(<LlmResult text={text} dropped={0} timeZone="UTC" />)
    const summary = screen.getByRole('list', { name: '期間のまとめ' })
    expect(summary).toHaveTextContent('<b>太字</b> [x](javascript:alert(1))')
    expect(container.querySelector('b, img')).toBeNull()
    expect(within(summary).queryAllByRole('link')).toHaveLength(0)
  })
})
