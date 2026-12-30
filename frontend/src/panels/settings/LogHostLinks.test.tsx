import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { LogHost, LogHostList, VCenterLogHosts } from '../../api/schemas/logHosts'
import { TimeZoneProvider } from '../../datetime/TimeZoneProvider'
import { answerConfirm } from '../../test/confirmDialog'
import { LogHostLinks } from './LogHostLinks'

const VC = '11111111-1111-4111-8111-111111111111'
const ESX1 = { host_moid: 'host-1', host_name: 'esx01.example.net' }
const ESX2 = { host_moid: 'host-2', host_name: 'esx02.example.net' }

function link(host: string, target = ESX1): NonNullable<LogHost['link']> {
  return { id: `link-${host}`, revision: `rev-${host}`, vcenter_id: VC, host, ...target }
}
function row(host: string, extra: Partial<LogHost> = {}): LogHost {
  return { host, link: null, link_status: null, ambiguous: false, candidates: [], ...extra }
}
function vcenter(hosts: LogHost[], extra: Partial<VCenterLogHosts> = {}): VCenterLogHosts {
  return {
    vcenter_id: VC, vcenter_name: '東京', inventory_synced: true, inventory_hosts: [ESX1, ESX2],
    hosts, hosts_total: hosts.length, ...extra,
  }
}

let list: LogHostList
let requests: { method: string; url: string; body: unknown }[]
/** 変更の要求への応答。既定は成功。 */
let onChange: () => Promise<Response>
/** 一覧の要求への応答。既定は `list`。 */
let onRead: () => Promise<Response>

const json = (data: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json', ...headers } })
const gets = () => requests.filter(({ method }) => method === 'GET').length
const changes = () => requests.filter(({ method }) => method !== 'GET')

beforeEach(() => {
  localStorage.clear()
  list = { settings_readable: true, unreadable_collectors: [], vcenters: [vcenter([row('192.0.2.1')])] }
  requests = []
  onChange = async () => new Response('{}', { status: 200 })
  onRead = async () => json(list)
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit = {}) => {
    const method = init.method ?? 'GET'
    requests.push({ method, url, body: init.body ? JSON.parse(String(init.body)) : undefined })
    return method === 'GET' ? onRead() : onChange()
  }))
})
afterEach(() => vi.unstubAllGlobals())

const tree = (generation = 1, active = true) => (
  <TimeZoneProvider><LogHostLinks generation={generation} active={active} headingRef={{ current: null }} /></TimeZoneProvider>
)
const rowOf = async (host: string) => (await screen.findByText(host)).closest('li')!
const hostSelect = () => screen.getByLabelText('結ぶ ESXi ホスト')
const openEditor = async (host: string) =>
  fireEvent.click(within(await rowOf(host)).getByRole('button', { name: /の対応を付け(る|替える)$/ }))
async function reload() {
  const before = gets()
  fireEvent.click(screen.getByRole('button', { name: 'ログのホストの一覧を読み直す' }))
  await waitFor(() => expect(gets()).toBe(before + 1))
}
const linked = (host: string, target = ESX1) => row(host, { link: link(host, target), link_status: 'ok' })
async function choose(host: string, action: string, moid: string) {
  fireEvent.click(within(await rowOf(host)).getByRole('button', { name: `${host}（東京）の${action}` }))
  fireEvent.change(hostSelect(), { target: { value: moid } })
  fireEvent.click(screen.getByRole('button', { name: '内容を確かめる' }))
}

describe('ログのホストの対応', () => {
  it('候補があっても選んだ状態にせず、名前と moid を確かめてから付ける', async () => {
    list.vcenters = [vcenter([row('esx01', { candidates: [{ ...ESX1, match: 'short_name' }] })])]
    render(tree())
    const item = await rowOf('esx01')
    expect(item).toHaveTextContent('候補: esx01.example.net（host-1） — 短い名前だけ一致。確認が必要')
    fireEvent.click(within(item).getByRole('button', { name: 'esx01（東京）の対応を付ける' }))
    expect(hostSelect()).toHaveValue('')
    expect(hostSelect()).toHaveFocus()
    expect(screen.getByRole('button', { name: '内容を確かめる' })).toBeDisabled()
    fireEvent.change(hostSelect(), { target: { value: 'host-1' } })
    fireEvent.click(screen.getByRole('button', { name: '内容を確かめる' }))
    expect(await screen.findByRole('alertdialog')).toHaveTextContent('esx01.example.net（host-1）')
    expect(changes()).toEqual([])

    list.vcenters = [vcenter([row('esx01', { link: link('esx01'), link_status: 'ok' })])]
    const dialog = await answerConfirm('対応を付ける')
    expect(dialog).toHaveTextContent('短い名前だけが一致しています')
    expect(dialog).toHaveTextContent('過去のログの表示も変わります')
    expect(changes()).toEqual([
      { method: 'PUT', url: '/api/log-hosts/links', body: { vcenter_id: VC, host: 'esx01', host_moid: 'host-1' } },
    ])
    expect(await screen.findByText('対応を付けました。')).toBeInTheDocument()
    expect(await rowOf('esx01')).toHaveTextContent('esx01.example.net（host-1）')
    await waitFor(() => expect(screen.getByRole('button', { name: 'esx01（東京）の対応を付け替える' })).toHaveFocus())
  })

  it('確認で取りやめると、何も送らない', async () => {
    render(tree())
    await choose('192.0.2.1', '対応を付ける', 'host-2')
    await answerConfirm('キャンセル')
    expect(changes()).toEqual([])
    expect(hostSelect()).toHaveValue('host-2')
  })

  it('同じ名前のホストは moid で見分けられ、選んだ方を送る', async () => {
    const twin = { host_moid: 'host-9', host_name: ESX1.host_name }
    list.vcenters = [vcenter([row('192.0.2.1')], { inventory_hosts: [ESX1, twin] })]
    render(tree())
    await choose('192.0.2.1', '対応を付ける', 'host-9')
    expect(await answerConfirm('対応を付ける')).toHaveTextContent('esx01.example.net（host-9）')
    expect(changes()[0].body).toMatchObject({ host_moid: 'host-9' })
  })

  it('付け替えと、外す操作は、今の revision を送る', async () => {
    list.vcenters = [vcenter([row('192.0.2.1', { link: link('192.0.2.1'), link_status: 'ok' })])]
    render(tree())
    await choose('192.0.2.1', '対応を付け替える', 'host-2')
    const replace = await answerConfirm('付け替える')
    expect(replace).toHaveTextContent('esx01.example.net（host-1）')
    expect(replace).toHaveTextContent('esx02.example.net（host-2）')
    expect(replace).toHaveTextContent('過去のログの表示も変わります')
    await screen.findByText('対応を付け替えました。')

    list.vcenters = [vcenter([])]
    fireEvent.click(screen.getByRole('button', { name: '192.0.2.1（東京）の対応を外す' }))
    expect(await answerConfirm('対応を外す')).toHaveTextContent('過去のログの表示も変わります')
    // 行が消えても、結果は区画の上に残る。
    expect(await screen.findByText('192.0.2.1（東京）: 対応を外しました。')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByRole('heading', { name: 'ログのホストの対応' })).toHaveFocus())
    expect(changes()).toEqual([
      { method: 'PUT', url: '/api/log-hosts/links', body: { vcenter_id: VC, host: '192.0.2.1', host_moid: 'host-2', revision: 'rev-192.0.2.1' } },
      { method: 'DELETE', url: '/api/log-hosts/links/link-192.0.2.1?revision=rev-192.0.2.1', body: undefined },
    ])
  })

  it.each([
    ['ok', '使用中', 'この表記のログを、結んだホストのログとして使っています', true],
    ['unverified', '使用中（未確認あり）', '収集の設定を読めないため', true],
    ['host_missing', 'ホストが見つからない', '別のホストになったのなら付け替え', true],
    ['instance_changed', '確かめ直しが必要', '同じホストでも、付け直すと使えるようになります', true],
    ['ambiguous', '接続先が重複', '外したほうの過去のログも、結んだホストのログとして扱います', false],
    ['vcenter_log', 'vCenter のログ', '対応を外してください', false],
  ] as const)('状態が %s の行に、起きていることとすることを出し、できる操作だけを出す', async (status, label, text, canLink) => {
    list.vcenters = [vcenter([row('log-1', {
      link: link('log-1'), link_status: status, ambiguous: status === 'ambiguous',
      candidates: status === 'vcenter_log' ? [] : [{ ...ESX1, match: 'name' }],
    })])]
    render(tree())
    const item = await rowOf('log-1')
    expect(within(item).getByText(label)).toBeInTheDocument()
    expect(item).toHaveTextContent(text)
    if (['instance_changed', 'ambiguous', 'vcenter_log'].includes(status)) {
      expect(item).toHaveTextContent('ホストで絞ったタイムラインに、この表記のログは出ません')
    }
    expect(within(item).queryAllByRole('button', { name: /対応を付け替える$/ })).toHaveLength(canLink ? 1 : 0)
    expect(within(item).getByRole('button', { name: /対応を外す$/ })).toBeEnabled()
  })

  it('対応の無い、接続先が重なる表記では、理由だけを出す', async () => {
    list.vcenters = [vcenter([row('dup', { ambiguous: true, candidates: [{ ...ESX1, match: 'name' }] })])]
    render(tree())
    const item = await rowOf('dup')
    expect(item).toHaveTextContent('どのホストのログかを見分けられないため、対応を付けられません')
    expect(within(item).queryByRole('button')).toBeNull()
    expect(item).not.toHaveTextContent('候補')
  })

  it('インベントリが未同期の vCenter では、理由を出して外す操作だけを残す', async () => {
    list.vcenters = [vcenter(
      [row('old', { link: link('old'), link_status: 'host_missing' }), row('new')],
      { inventory_synced: false, inventory_hosts: [] },
    )]
    render(tree())
    const item = await rowOf('old')
    expect(screen.getByText(/インベントリがまだ同期されていないため、対応を付けられません/)).toBeInTheDocument()
    // 同期の前は、消えたとは言えない。
    expect(item).toHaveTextContent('結んだホストがあるかを確かめられません')
    expect(item).not.toHaveTextContent('ホストが見つからない')
    expect(screen.getAllByRole('button', { name: /（東京）の/ }).map((button) => button.textContent)).toEqual(['対応を外す'])
  })

  it.each([
    [['vea.remote.logs'], '読めない設定: vea.remote.logs'],
    [[], '収集の設定を読めない'],
  ])('収集の設定を読めないとき（%j）は、一覧の上と確定の前に知らせる', async (collectors, text) => {
    list = { ...list, settings_readable: false, unreadable_collectors: collectors }
    render(tree())
    await rowOf('192.0.2.1')
    expect(screen.getByRole('note')).toHaveTextContent(text)
    await choose('192.0.2.1', '対応を付ける', 'host-1')
    const dialog = await answerConfirm('キャンセル')
    expect(dialog).toHaveTextContent('接続先の重なりと、vCenter のログでないことを確かめきれていません')
    if (collectors.length) expect(dialog).toHaveTextContent(text)
  })

  it('上限で省いた表記の数を出す', async () => {
    list.vcenters = [vcenter([row('192.0.2.1')], { hosts_total: 13 })]
    render(tree())
    expect(await screen.findByText(/全 13 件のうち 1 件を表示しています。.*12 件を省きました/)).toBeInTheDocument()
  })

  it('サーバーが断った表記には、直す場所を出す', async () => {
    onChange = async () => json({ detail: [
      { type: 'value_error', loc: ['body', 'host'], msg: 'Value error, 制御文字は使えません' },
    ] }, 422)
    render(tree())
    await choose('192.0.2.1', '対応を付ける', 'host-1')
    await answerConfirm('対応を付ける')
    const alert = await within(await rowOf('192.0.2.1')).findByRole('alert')
    expect(alert).toHaveTextContent('この表記には対応を付けられません（制御文字は使えません）')
    expect(alert).toHaveTextContent('収集の設定で、接続先の表記を直してください')
  })

  it.each([
    [409, 'log_host_link_stale'], [409, 'log_host_link_exists'], [404, 'log_host_link_not_found'],
  ])('ほかの操作で変わっていたら（%i %s）、一覧を読み直して知らせる', async (status, code) => {
    onChange = async () => json({ detail: '読み直してください。' }, status, { 'X-VEA-Error-Code': code })
    render(tree())
    await choose('192.0.2.1', '対応を付ける', 'host-1')
    list.vcenters = [vcenter([row('192.0.2.1', { link: link('192.0.2.1', ESX2), link_status: 'ok' })])]
    await answerConfirm('対応を付ける')
    expect(await screen.findByRole('alert')).toHaveTextContent('ほかの操作で対応が変わっていました')
    expect(await rowOf('192.0.2.1')).toHaveTextContent('esx02.example.net（host-2）')
  })

  it('通信が切れたら、反映されたか分からないことを伝え、読み直せるまで次の変更をさせない', async () => {
    onChange = async () => { throw new TypeError('Failed to fetch') }
    render(tree())
    await choose('192.0.2.1', '対応を付ける', 'host-1')
    vi.mocked(fetch).mockImplementation(async () => { throw new TypeError('Failed to fetch') })
    await answerConfirm('対応を付ける')
    expect(await within(await rowOf('192.0.2.1')).findByRole('alert')).toHaveTextContent('操作が反映されたかはわかりません')
    expect(await screen.findByText(/^ログのホストの一覧を取得できませんでした/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '192.0.2.1（東京）の対応を付ける' })).toBeDisabled()

    vi.mocked(fetch).mockImplementation(async () => json(list))
    fireEvent.click(screen.getByRole('button', { name: 'ログのホストの一覧を再試行' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '192.0.2.1（東京）の対応を付ける' })).toBeEnabled())
  })

  it('要求の間は、同じ変更を重ねて送らない', async () => {
    let answer!: (response: Response) => void
    onChange = () => new Promise((resolve) => { answer = resolve })
    list.vcenters = [vcenter([row('192.0.2.1', { link: link('192.0.2.1'), link_status: 'ok' })])]
    render(tree())
    const remove = await screen.findByRole('button', { name: '192.0.2.1（東京）の対応を外す' })
    fireEvent.click(remove)
    await answerConfirm('対応を外す')
    await waitFor(() => expect(changes()).toHaveLength(1))
    expect(remove).toBeDisabled()
    answer(new Response(null, { status: 204 }))
    await screen.findByText('対応を外しました。')
    expect(changes()).toHaveLength(1)
  })

  it('収集の構成の世代が替わると、一覧を取り直す', async () => {
    const { rerender } = render(tree(1))
    await rowOf('192.0.2.1')
    expect(gets()).toBe(1)
    list.vcenters = [vcenter([row('192.0.2.7')])]
    rerender(tree(2))
    expect(await rowOf('192.0.2.7')).toBeInTheDocument()
    expect(gets()).toBe(2)
  })

  it('vCenter やホストの表記が無いときは、その旨を出す', async () => {
    list.vcenters = [vcenter([])]
    const { rerender } = render(tree(1))
    expect(await screen.findByText('対応を付けられる、ESXi のログのホストの表記がありません（vCenter のログには、対応を付けません）。')).toBeInTheDocument()
    list.vcenters = []
    rerender(tree(2))
    expect(await screen.findByText('vCenter が登録されていません。')).toBeInTheDocument()
  })

  it('ほかの行の対応を外しても、編集中の行と選択を残し、フォーカスは外した行へ戻す', async () => {
    list.vcenters = [vcenter([row('a1'), linked('c1')])]
    render(tree())
    await openEditor('a1')
    fireEvent.change(hostSelect(), { target: { value: 'host-2' } })
    const remove = screen.getByRole('button', { name: 'c1（東京）の対応を外す' })
    remove.focus()
    fireEvent.click(remove)
    list.vcenters = [vcenter([row('a1'), row('c1')])]
    await answerConfirm('対応を外す')
    await screen.findByText('対応を外しました。')
    expect(hostSelect()).toHaveValue('host-2')
    await waitFor(() => expect(screen.getByRole('button', { name: 'c1（東京）の対応を付ける' })).toHaveFocus())
  })

  it.each([
    ['成功の知らせは、読み直した一覧と食い違いうるので消す', async () => new Response(null, { status: 204 }), '対応を外しました。', 0],
    ['失敗の知らせは残す', async () => { throw new TypeError('Failed to fetch') }, /操作が反映されたかはわかりません/, 1],
  ] as const)('手で読み直すと、%s', async (_label, answer, text, left) => {
    onChange = answer
    list.vcenters = [vcenter([linked('b1')])]
    render(tree())
    fireEvent.click(await screen.findByRole('button', { name: 'b1（東京）の対応を外す' }))
    await answerConfirm('対応を外す')
    await screen.findByText(text)
    list.vcenters = [vcenter([linked('b1', ESX2)])]
    await reload()
    await screen.findByText('結んだホスト: esx02.example.net（host-2）')
    expect(screen.queryAllByText(text)).toHaveLength(left)
  })

  it.each([
    ['一覧から消えた', []],
    ['接続先が重なった', [row('a1', { ambiguous: true })]],
    ['vCenter のログになった', [row('a1', { link: link('a1'), link_status: 'vcenter_log' })]],
  ])('編集中の行が、読み直しで%sら編集欄を閉じ、元に戻っても勝手に開かない', async (_label, changed) => {
    list.vcenters = [vcenter([row('a1'), row('z9')])]
    render(tree())
    await openEditor('a1')
    list.vcenters = [vcenter([...changed, row('z9')])]
    await reload()
    await waitFor(() => expect(screen.queryByLabelText('結ぶ ESXi ホスト')).toBeNull())
    list.vcenters = [vcenter([row('a1'), row('z9')])]
    await reload()
    expect(await screen.findByRole('button', { name: 'a1（東京）の対応を付ける' })).toBeInTheDocument()
    expect(screen.queryByLabelText('結ぶ ESXi ホスト')).toBeNull()
  })

  it('一覧を出せなくなったら編集欄を閉じ、再試行で戻っても勝手に開かない', async () => {
    const { rerender } = render(tree(1))
    await openEditor('192.0.2.1')
    onRead = async () => json({}, 503)
    rerender(tree(2))
    const retry = await screen.findByRole('button', { name: 'ログのホストの一覧を再試行' })
    onRead = async () => json(list)
    fireEvent.click(retry)
    await rowOf('192.0.2.1')
    expect(screen.queryByLabelText('結ぶ ESXi ホスト')).toBeNull()
  })

  it('選んだホストがインベントリから消えたら、選んでいないことにする', async () => {
    render(tree())
    await openEditor('192.0.2.1')
    fireEvent.change(hostSelect(), { target: { value: 'host-2' } })
    expect(screen.getByRole('button', { name: '内容を確かめる' })).toBeEnabled()
    list.vcenters = [vcenter([row('192.0.2.1')], { inventory_hosts: [ESX1] })]
    await reload()
    await waitFor(() => expect(screen.getByRole('button', { name: '内容を確かめる' })).toBeDisabled())
    expect(hostSelect()).toHaveValue('')
  })

  it('変更の前に始まった取得には合流せず、変更の後の一覧を出す', async () => {
    list.vcenters = [vcenter([linked('b1')])]
    const { rerender } = render(tree(1, true))
    const remove = await screen.findByRole('button', { name: 'b1（東京）の対応を外す' })
    const old = json(list)
    let answerOld!: () => void
    onRead = () => new Promise((resolve) => { answerOld = () => resolve(old) })
    rerender(tree(1, false))
    rerender(tree(1, true))
    await waitFor(() => expect(gets()).toBe(2))
    onRead = async () => json({ ...list, vcenters: [vcenter([row('b1')])] })
    fireEvent.click(remove)
    await answerConfirm('対応を外す')
    // 変更の前の応答は、後から届いても使わない。
    await waitFor(() => expect(changes()).toHaveLength(1))
    answerOld()
    await screen.findByText('対応を外しました。')
    expect(await rowOf('b1')).toHaveTextContent('対応なし')
    expect(gets()).toBe(3)
  })

  it('画面が隠れたら確認を取りやめ、表示に戻ったら一覧を取り直す', async () => {
    list.vcenters = [vcenter([linked('b1')])]
    const { rerender } = render(tree(1, true))
    fireEvent.click(await screen.findByRole('button', { name: 'b1（東京）の対応を外す' }))
    await screen.findByRole('alertdialog')
    rerender(tree(1, false))
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull())
    expect(changes()).toEqual([])
    list.vcenters = [vcenter([linked('b1', ESX2)])]
    rerender(tree(1, true))
    expect(await screen.findByText('結んだホスト: esx02.example.net（host-2）')).toBeInTheDocument()
  })

  it('「やめる」で閉じると、開いたボタンへフォーカスを戻す', async () => {
    render(tree())
    await openEditor('192.0.2.1')
    fireEvent.click(screen.getByRole('button', { name: 'やめる' }))
    await waitFor(() => expect(screen.getByRole('button', { name: '192.0.2.1（東京）の対応を付ける' })).toHaveFocus())
  })

  it('応答を待つ間に利用者が別の場所へ移っていたら、フォーカスを奪わない', async () => {
    let answer!: (response: Response) => void
    onChange = () => new Promise((resolve) => { answer = resolve })
    render(<>{tree()}<input aria-label="別の欄" /></>)
    await choose('192.0.2.1', '対応を付ける', 'host-1')
    await answerConfirm('対応を付ける')
    await waitFor(() => expect(changes()).toHaveLength(1))
    screen.getByLabelText('別の欄').focus()
    answer(json({}))
    await screen.findByText('対応を付けました。')
    await waitFor(() => expect(screen.getByRole('button', { name: '192.0.2.1（東京）の対応を付ける' })).toBeEnabled())
    expect(screen.getByLabelText('別の欄')).toHaveFocus()
  })

  it('表記のほかの項目が断られたときは、表記のせいにしない', async () => {
    onChange = async () => json({ detail: [{ type: 'value_error', loc: ['body', 'host_moid'], msg: 'Value error, 制御文字は使えません' }] }, 422)
    render(tree())
    await choose('192.0.2.1', '対応を付ける', 'host-1')
    await answerConfirm('対応を付ける')
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('制御文字は使えません')
    expect(alert).not.toHaveTextContent('この表記には対応を付けられません')
  })

  it('同期済みでも ESXi ホストが無い vCenter では、その理由を出す', async () => {
    list.vcenters = [vcenter([row('192.0.2.1')], { inventory_hosts: [] })]
    render(tree())
    expect(await screen.findByText('インベントリに ESXi ホストが無いため、対応を付けられません。')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /の対応を付ける$/ })).toBeNull()
  })
})
