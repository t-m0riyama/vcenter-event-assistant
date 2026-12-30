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

const json = (data: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(data), { status, headers: { 'Content-Type': 'application/json', ...headers } })
const gets = () => requests.filter(({ method }) => method === 'GET').length
const changes = () => requests.filter(({ method }) => method !== 'GET')

beforeEach(() => {
  localStorage.clear()
  list = { settings_readable: true, unreadable_collectors: [], vcenters: [vcenter([row('192.0.2.1')])] }
  requests = []
  onChange = async () => new Response('{}', { status: 200 })
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit = {}) => {
    const method = init.method ?? 'GET'
    requests.push({ method, url, body: init.body ? JSON.parse(String(init.body)) : undefined })
    return method === 'GET' ? json(list) : onChange()
  }))
})
afterEach(() => vi.unstubAllGlobals())

const tree = (generation = 1) => (
  <TimeZoneProvider><LogHostLinks generation={generation} headingRef={{ current: null }} /></TimeZoneProvider>
)
const rowOf = async (host: string) => (await screen.findByText(host)).closest('li')!
const hostSelect = () => screen.getByLabelText('結ぶ ESXi ホスト')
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
    ['ambiguous', '接続先が重複', '収集の設定で、接続先の表記を分けるか、片方を外してください', false],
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
    expect(await screen.findByText(/この vCenter には、ログを集めているホストの表記がありません/)).toBeInTheDocument()
    list.vcenters = []
    rerender(tree(2))
    expect(await screen.findByText('vCenter が登録されていません。')).toBeInTheDocument()
  })
})
