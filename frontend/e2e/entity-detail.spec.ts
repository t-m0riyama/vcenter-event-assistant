import { expect, test, type Page } from './fixtures'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

const VC = '11111111-1111-4111-8111-111111111111'
const TIMELINE_HASH = `#/timeline?range=6h&vcenter_id=${VC}&entity_moid=host-10`
const ENTITY_HASH = `#/entity/${VC}/host-10`

const summary = {
  target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01', removed_at: null },
  vcenter: { id: VC, name: 'vc-main' },
  status: 'ok',
  last_success_at: '2026-12-09T00:00:00Z',
  recorded_since: '2026-12-01T00:00:00Z',
  last_seen_name: null,
}

const alarmSource = { vcenter_id: VC, vcenter_name: 'vc-main', status: 'ready', last_success_at: '2026-12-09T00:00:00Z', red_count: 1, yellow_count: 0 }
const activeAlarms = {
  vcenters: [alarmSource],
  items: [{
    vcenter_id: VC, alarm_key: 'k-1', alarm_name: 'Host CPU usage', alarm_moid: 'alarm-1', entity_name: 'esx-01',
    entity_moid: 'host-10', entity_type: 'HostSystem', severity: 'red', triggered_at: '2026-12-09T00:10:00Z', acknowledged: false,
  }],
  next_cursor: null,
}
const firingAlerts = {
  enabled_rule_count: 2,
  items: [{
    rule_id: 7, rule_name: 'CPU 高負荷', rule_type: 'metric_threshold', alert_level: 'critical',
    context_key: `${VC}:host-10`, fired_at: '2026-12-09T00:20:00Z',
  }],
}

async function mockApis(page: Page) {
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: VIEW_RESPONSE_EXAMPLE }))
  await page.route('**/api/entities/summary?*', (route) => route.fulfill({ json: summary }))
  // アラームの区画（PR C）。対象の moid で絞った要求だけに答え、ほかの画面の要求は空にする
  await page.route('**/api/alarms/active?*', (route) => route.fulfill({
    json: new URL(route.request().url()).searchParams.get('entity_moid') === 'host-10'
      ? activeAlarms
      : { vcenters: [alarmSource], items: [], next_cursor: null },
  }))
  await page.route('**/api/alarms/history?*', (route) => route.fulfill({ json: { items: [], next_cursor: null, red_count: 0, yellow_count: 0 } }))
  await page.route('**/api/entities/alerts?*', (route) => route.fulfill({ json: firingAlerts }))
  // イベントと構成の差分の区画（PR D）。moid で絞った要求だけに答え、ほかの画面の一覧はサーバーに任せる
  await page.route('**/api/events?*', (route) => (new URL(route.request().url()).searchParams.get('entity_moid') === 'host-10'
    ? route.fulfill({ json: targetEvents })
    : route.continue()))
  await page.route('**/api/inventory/config-diffs?*', (route) => route.fulfill({ json: {
    target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01' }, status: 'ok', total: 0, items: [],
    first_success_at: '2026-12-01T00:00:00Z', recorded_since: '2026-12-01T00:00:00Z', last_success_at: '2026-12-09T00:00:00Z',
  } }))
  // 関係する対象と過去のインシデントの区画（PR F）。時点を渡さない詳細画面の要求にだけ答え、タイムラインの要求はサーバーに任せる
  await page.route('**/api/inventory/impact?*', (route) => (new URL(route.request().url()).searchParams.has('at')
    ? route.continue()
    : route.fulfill({ json: hostImpact })))
  await page.route('**/api/entities/incidents?*', (route) => route.fulfill({ json: targetIncidents }))
  // 現在の状態の区画（PR G）。ホストの今の値・センサー・ハードウェア・割り当てたライセンスと、期間の変化
  await page.route('**/api/inventory/entity-states?*', (route) => {
    const params = new URL(route.request().url()).searchParams
    const key = params.get('key')
    const items = key === 'host.sensor' ? hostSensors
      : key === 'host.hardware_status' ? []
        : key === 'host.pnic' ? hostPnics
        : key === 'vcenter.license' ? (params.get('element') === 'host-10' ? [hostLicense] : [])
          : params.get('entity_moid') === 'host-10' ? hostStates : []
    return route.fulfill({ json: { ...(key === 'host.pnic' ? pnicRecording : stateRecording), target: { moid: params.get('entity_moid'), entity_type: 'HostSystem', name: 'esx-01' }, items } })
  })
  await page.route('**/api/inventory/entity-state-changes?*', (route) => (new URL(route.request().url()).searchParams.get('key') === 'host.pnic'
    ? route.fulfill({ json: {
      ...pnicRecording, target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01' }, recorded_since: pnicRecording.first_success_at,
      items: hostPnicChanges, total: hostPnicChanges.length, next_cursor: null,
    } })
    : route.fulfill({ json: {
    ...stateRecording, target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01' }, recorded_since: '2026-12-01T00:00:00Z',
    items: [{
      id: 1, vcenter_id: VC, entity_moid: 'host-10', entity_type: 'HostSystem', entity_name: 'esx-01',
      key: 'host.boot', key_label: 'ホストの起動時刻', element: '', kind: 'reboot',
      old_value: { boot_time: '2026-11-01T00:00:00Z' }, new_value: { boot_time: '2026-12-09T01:00:00Z' }, truncated: false,
      occurred_at: '2026-12-09T01:00:00Z', changed_after: '2026-12-09T00:55:00Z', observed_at: '2026-12-09T01:05:00Z',
    }],
    total: 1, next_cursor: null,
  } })))
}

const stateRecording = {
  status: 'ok', first_success_at: '2026-12-01T00:00:00Z', last_started_at: '2026-12-09T05:55:00Z',
  last_success_at: '2026-12-09T05:56:00Z', last_failure_at: null, last_error: null, last_warning: null, last_warning_at: null,
}
const stateItem = (key: string, keyLabel: string, value: unknown, extra: Record<string, unknown> = {}) => ({
  key, key_label: keyLabel, element: '', value, truncated: false, verified_at: '2026-12-09T05:56:00Z', carried_over: false, ...extra,
})
const hostStates = [
  stateItem('host.connection', '接続の状態', { connection_state: 'connected' }),
  stateItem('host.overall_status', 'ホストの全体の状態', { status: 'yellow' }),
  stateItem('host.maintenance', 'メンテナンスモード', { in_maintenance: false }, { carried_over: true, verified_at: '2026-12-09T04:00:00Z' }),
]
const hostSensors = [
  stateItem('host.sensor', 'センサー', { name: 'Fan 1', type: 'fan', health: 'green' }, { element: 'fan-1' }),
  stateItem('host.sensor', 'センサー', { name: 'PSU 2', type: 'power', health: 'red' }, { element: 'psu-2' }),
]
// 物理 NIC のリンク（Issue #567）。成否の記録がほかのキーと別で、既定では無効
const pnicLink = { link: 'up', speed_mb: 10_000, duplex: true, configured_speed_mb: null, configured_duplex: null, max_speed_mb: 10_000 }
const pnicDisabled = { ...stateRecording, status: 'disabled', first_success_at: null, last_started_at: null, last_success_at: null }
let pnicRecording: Record<string, unknown> = pnicDisabled
let hostPnics: unknown[] = []
let hostPnicChanges: unknown[] = []
test.beforeEach(() => {
  pnicRecording = pnicDisabled
  hostPnics = []
  hostPnicChanges = []
})
const hostLicense = stateItem('vcenter.license', 'ライセンス', {
  license_name: 'vSphere 8 Enterprise Plus', edition_key: 'esx.enterprisePlus.cpuPackage', evaluation: false, target: 'host',
  entity_name: 'esx-01', expires_at: null, expiration: 'none',
}, { element: 'host-10' })

const hostImpact = {
  target: { moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01' },
  at: '2026-12-09T00:00:00Z', status: 'ok', recorded_since: '2026-12-01T00:00:00Z', last_success_at: '2026-12-09T00:00:00Z',
  observed_before: '2026-12-09T00:00:00Z', observed_after: null, changes: null,
  groups: [
    { relation: 'cluster', items: [{ moid: 'domain-c1', entity_type: 'ClusterComputeResource', name: 'cl01', removed: false }], total: 1 },
    { relation: 'vms', items: [
      { moid: 'vm-1', entity_type: 'VirtualMachine', name: 'vm-01', removed: false },
      { moid: 'vm-2', entity_type: 'VirtualMachine', name: 'vm-02', removed: true },
    ], total: 2 },
  ],
}
const INCIDENT_ID = '33333333-3333-4333-8333-333333333333'
const targetIncidents = {
  total: 1,
  items: [{
    id: INCIDENT_ID, title: 'esx-01 の切断', status: 'resolved', level: 'critical', assignee: null,
    started_at: null, resolved_at: '2026-12-08T02:00:00Z', created_by: 'u', updated_by: 'u',
    created_at: '2026-12-08T01:00:00Z', updated_at: '2026-12-08T02:00:00Z', revision: '44444444-4444-4444-8444-444444444444',
    event_count: 3, alert_count: 1, snapshot_count: 0, log_count: 0, entity_event_count: 2, entity_alert_count: 1,
  }],
}

const eventRow = (id: number, eventType: string, entityMatch: 'primary' | 'related') => ({
  id, vcenter_id: VC, occurred_at: `2026-12-09T0${id}:00:00Z`, event_type: eventType, message: 'm', severity: 'warning',
  notable_score: 30, notable_tags: [], user_name: null, entity_name: entityMatch === 'primary' ? 'esx-01' : 'vm-01',
  entity_type: 'HostSystem', entity_moid: entityMatch === 'primary' ? 'host-10' : 'vm-1', user_comment: null,
  type_guide: null, entity_match: entityMatch,
})
const targetEvents = {
  total: 2,
  items: [eventRow(2, 'VmMigratedEvent', 'related'), eventRow(1, 'HostConnectionLostEvent', 'primary')],
}

/** フォーカスが body に落ちていない（隠れたパネルの中でもない）ことを確かめる。 */
async function expectFocusVisible(page: Page) {
  await expect.poll(() => page.evaluate(() => {
    const el = document.activeElement
    if (el === null || el === document.body) return 'body'
    return el.closest('[hidden]') === null ? 'visible' : 'hidden'
  })).toBe('visible')
}

const heading = (page: Page) => page.getByRole('heading', { level: 2, name: '対象の詳細: esx-01（ホスト）' })
const tabNav = (page: Page) => page.getByRole('navigation', { name: 'メインタブ' })

test('タイムラインから入り、ブラウザの戻る・タブ・画面の「戻る」で行き来できる', async ({ page }) => {
  await mockApis(page)
  await page.goto(`/${TIMELINE_HASH}`)
  const target = page.getByRole('region', { name: '絞った対象の影響範囲と変更' })
  const link = target.getByRole('link', { name: '対象の詳細を開く' })
  await expect(link).toHaveAttribute('href', `${ENTITY_HASH}?range=6h`)
  await link.click()

  await expect(page).toHaveURL(new RegExp(`${ENTITY_HASH}\\?range=6h$`))
  await expect(heading(page)).toBeFocused()
  await expect(page.getByRole('combobox', { name: '期間' })).toHaveValue('6h')
  // タブの並びには出さず、どのタブにも選択の印が無い
  await expect(tabNav(page).getByRole('button', { name: '対象の詳細' })).toHaveCount(0)
  await expect(tabNav(page).locator('[aria-current="page"]')).toHaveCount(0)

  // ブラウザの戻るでタイムラインへ、進むで詳細画面へ
  await page.goBack()
  await expect(page).toHaveURL(/#\/timeline\?/)
  await expect(tabNav(page).getByRole('button', { name: 'タイムライン' })).toHaveAttribute('aria-current', 'page')
  await page.goForward()
  await expect(heading(page)).toBeVisible()

  // 期間を変えても URL を書き換えるだけで、タイムラインのパネルは URL を奪わない
  await page.getByRole('combobox', { name: '期間' }).selectOption('1h')
  await expect(page).toHaveURL(new RegExp(`${ENTITY_HASH}\\?range=1h$`))
  // 「書き換えられないこと」を確かめるので、待つ合図が無い。タイムラインの effect が走りきるだけの時間を置く
  await page.waitForTimeout(300)
  await expect(page).toHaveURL(new RegExp(`${ENTITY_HASH}\\?range=1h$`))
  await expect(page.getByRole('link', { name: 'タイムラインで見る' })).toHaveAttribute('href', /range=1h/)

  // 画面の「戻る」は、入る直前の画面（タイムライン）へ
  await page.getByRole('button', { name: '戻る' }).click()
  await expect(page).toHaveURL(/#\/timeline\?/)
  await expect(tabNav(page).getByRole('button', { name: 'タイムライン' })).toHaveAttribute('aria-current', 'page')
  // 押したボタンは隠れた詳細画面に残る。フォーカスは移った先へ移す（body に落とさない）
  await expectFocusVisible(page)

  // 詳細画面からタブを押すと履歴に積む。ブラウザの戻るで詳細画面に帰れる
  await page.goBack()
  await expect(heading(page)).toBeVisible()
  await tabNav(page).getByRole('button', { name: 'イベント' }).click()
  await expect(page).toHaveURL(/#\/events$/)
  await page.goBack()
  await expect(page).toHaveURL(new RegExp(`${ENTITY_HASH}\\?range=1h$`))
  await expect(heading(page)).toBeVisible()
  // ブラウザの戻るで入り直したときは、その直前の画面（イベント）が「戻る」の行き先になる
  await page.getByRole('button', { name: '戻る' }).click()
  await expect(page).toHaveURL(/#\/events$/)
  await expect(tabNav(page).getByRole('button', { name: 'イベント' })).toHaveAttribute('aria-current', 'page')
  await expectFocusVisible(page)
})

test('イベント一覧の対象名から入り、「戻る」でイベント一覧に帰る。範囲外の種類の名前はリンクにしない（PR H）', async ({ page }) => {
  await mockApis(page)
  // 一覧の要求（moid で絞らないもの）にだけ答える。後から足した route が先に当たる
  await page.route('**/api/events?*', (route) => (new URL(route.request().url()).searchParams.has('entity_moid')
    ? route.fallback()
    : route.fulfill({ json: { total: 2, items: [
      { ...eventRow(1, 'HostConnectionLostEvent', 'primary'), entity_match: undefined },
      { ...eventRow(2, 'VmFolderEvent', 'primary'), entity_name: 'Discovered virtual machine', entity_type: 'Folder', entity_moid: 'group-v3', entity_match: undefined },
    ] } })))
  await page.goto('/#/events')
  const link = page.getByRole('link', { name: 'esx-01 の詳細を開く' })
  await expect(link).toHaveAttribute('href', ENTITY_HASH)
  // 範囲外の種類（フォルダ）は名前を文字だけで出す。行の「タイムライン」は残る
  await expect(page.getByText('Discovered virtual machine')).toBeVisible()
  await expect(page.getByRole('link', { name: /の詳細を開く$/ })).toHaveCount(1)
  await expect(page.getByRole('link', { name: /をタイムラインで見る$/ })).toHaveCount(2)

  await link.click()
  await expect(page).toHaveURL(new RegExp(`${ENTITY_HASH}$`))
  await expect(heading(page)).toBeFocused()
  await expect(page.getByRole('combobox', { name: '期間' })).toHaveValue('24h')
  await page.getByRole('button', { name: '戻る' }).click()
  await expect(page).toHaveURL(/#\/events$/)
  await expect(tabNav(page).getByRole('button', { name: 'イベント' })).toHaveAttribute('aria-current', 'page')
})

test('条件つきの URL で入ったイベント一覧で絞り込みとページを変え、詳細画面と往復しても残る（PR H のレビュー）', async ({ page }) => {
  await mockApis(page)
  await mockPagedEvents(page)
  const LINKED = `#/events?vcenter_id=${VC}&from=2026-12-09T00:00:00.000Z&to=2026-12-09T06:00:00.000Z`
  await page.goto(`/${LINKED}`)
  const panel = page.locator('main .panel:visible')
  const status = panel.getByRole('status').first()
  await expect(status).toHaveText('全 120 件中 1–50 件を表示')
  const entityFilter = panel.getByRole('textbox', { name: '対象（含む）' })
  if (!(await entityFilter.isVisible())) await panel.getByText(/^絞り込み/).first().click()
  await entityFilter.fill('esx')
  await expect(status).toHaveText('全 120 件中 1–50 件を表示')
  await panel.getByRole('navigation', { name: 'ページ切り替え（上）' }).getByRole('button', { name: '次へ' }).click()
  await expect(status).toHaveText('全 120 件中 51–100 件を表示')

  // 画面の「戻る」で帰る
  await panel.getByRole('link', { name: 'esx-01 の詳細を開く' }).first().click()
  await expect(heading(page)).toBeFocused()
  await page.getByRole('button', { name: '戻る' }).click()
  await expect(page).toHaveURL(new RegExp(`${LINKED.replace(/[?.]/g, '\\$&')}$`))
  await expect(status).toHaveText('全 120 件中 51–100 件を表示')
  await expect(entityFilter).toHaveValue('esx')
  await expectFocusVisible(page)

  // ブラウザの戻るで帰っても同じ
  await panel.getByRole('link', { name: 'esx-01 の詳細を開く' }).first().click()
  await expect(heading(page)).toBeVisible()
  await page.goBack()
  await expect(tabNav(page).getByRole('button', { name: 'イベント' })).toHaveAttribute('aria-current', 'page')
  await expect(status).toHaveText('全 120 件中 51–100 件を表示')
  await expect(entityFilter).toHaveValue('esx')
})

/** 横断検索（PR #623）の候補。対象は詳細画面（Shift+Enter）、種別はイベント一覧を開く。 */
async function mockSearch(page: Page) {
  await page.route('**/api/search?*', (route) => route.fulfill({ json: {
    query: 'esx',
    entities: { items: [{ vcenter_id: VC, vcenter_name: 'vc-main', moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01', removed_at: null }], total: 1 },
    event_types: { items: [{ event_type: 'HostConnectionLostEvent', description: null }], total: 1 },
    incidents: { items: [], total: 0 },
  } }))
}

/** 一覧の要求に、ページ（offset）ごとの行と 120 件の総数で答える。 */
async function mockPagedEvents(page: Page) {
  await page.route('**/api/events?*', (route) => {
    const params = new URL(route.request().url()).searchParams
    if (params.has('entity_moid')) return route.fallback()
    const offset = Number(params.get('offset') ?? 0)
    return route.fulfill({ json: { total: 120, items: Array.from({ length: 50 }, (_, i) => ({
      ...eventRow(1, 'HostConnectionLostEvent', 'primary'), id: 1000 - offset - i, entity_match: undefined,
    })) } })
  })
}

test('横断検索で詳細画面を開いて戻っても、一覧の条件・絞り込み・ページが残る。詳細画面から同じ種別を選ぶと種別だけに戻す', async ({ page }) => {
  await mockApis(page)
  await mockSearch(page)
  await mockPagedEvents(page)
  await page.setViewportSize({ width: 1366, height: 768 })
  const LINKED = `#/events?vcenter_id=${VC}&from=2026-12-09T00:00:00.000Z&to=2026-12-09T06:00:00.000Z`
  await page.goto(`/${LINKED}`)
  const panel = page.locator('main .panel:visible')
  const status = panel.getByRole('status').first()
  await expect(status).toHaveText('全 120 件中 1–50 件を表示')
  const entityFilter = panel.getByRole('textbox', { name: '対象（含む）' })
  if (!(await entityFilter.isVisible())) await panel.getByText(/^絞り込み/).first().click()
  await entityFilter.fill('esx')
  await panel.getByRole('navigation', { name: 'ページ切り替え（上）' }).getByRole('button', { name: '次へ' }).click()
  await expect(status).toHaveText('全 120 件中 51–100 件を表示')

  const search = page.getByRole('combobox', { name: '横断検索' })
  const results = page.getByRole('listbox', { name: '検索結果' })
  const openFromSearch = async (option: RegExp, shift: boolean) => {
    await page.keyboard.press('ControlOrMeta+k')
    await expect(search).toBeFocused()
    await page.keyboard.type('esx')
    await expect(results.getByRole('option', { name: option })).toBeVisible()
    if (shift) {
      await page.keyboard.press('ArrowDown')
      await page.keyboard.press('Shift+Enter')
    } else {
      await results.getByRole('option', { name: option }).click()
    }
  }

  // 対象の候補を Shift+Enter で詳細画面へ。画面の「戻る」で、入る前の一覧（条件・絞り込み・ページ）へ帰る
  await openFromSearch(/esx-01/, true)
  await expect(page).toHaveURL(new RegExp(`${ENTITY_HASH}$`))
  await expect(heading(page)).toBeFocused()
  await expect(search).toHaveValue('')
  await page.getByRole('button', { name: '戻る' }).click()
  await expect(page).toHaveURL(new RegExp(`${LINKED.replace(/[?.]/g, '\\$&')}$`))
  await expect(status).toHaveText('全 120 件中 51–100 件を表示')
  await expect(entityFilter).toHaveValue('esx')
  await expectFocusVisible(page)

  // 種別の候補で開いた一覧で絞り込みを足し、詳細画面へ移ってから同じ種別を選ぶと、種別だけの条件に戻す
  await openFromSearch(/HostConnectionLostEvent/, false)
  await expect(page).toHaveURL(/#\/events\?event_type=HostConnectionLostEvent&min_score=0$/)
  const typeFilter = panel.getByLabel('種別（含む）')
  await expect(typeFilter).toHaveValue('HostConnectionLostEvent')
  await expect(entityFilter).toHaveValue('')
  await entityFilter.fill('esx')
  await openFromSearch(/esx-01/, true)
  await expect(heading(page)).toBeFocused()
  await openFromSearch(/HostConnectionLostEvent/, false)
  await expect(page).toHaveURL(/#\/events\?event_type=HostConnectionLostEvent&min_score=0$/)
  await expect(typeFilter).toHaveValue('HostConnectionLostEvent')
  await expect(entityFilter).toHaveValue('')
})

test('タイムライン（条件つき）→ 詳細画面 →「タイムライン」のタブで、タイムラインの条件が URL ごと戻る', async ({ page }) => {
  await mockApis(page)
  await page.goto(`/${TIMELINE_HASH}`)
  await expect(page).toHaveURL(/#\/timeline\?/)
  const conditions = new URL(page.url()).hash
  expect(conditions).toContain('entity_moid=host-10')
  await page.getByRole('region', { name: '絞った対象の影響範囲と変更' }).getByRole('link', { name: '対象の詳細を開く' }).click()
  await expect(heading(page)).toBeVisible()

  await tabNav(page).getByRole('button', { name: 'タイムライン' }).click()
  await expect(tabNav(page).getByRole('button', { name: 'タイムライン' })).toHaveAttribute('aria-current', 'page')
  await expect.poll(() => new URL(page.url()).hash).toBe(conditions)
  await expect(page.getByRole('region', { name: '絞った対象の影響範囲と変更' })).toBeVisible()
})

test('インシデントの詳細 → 詳細画面 →「インシデント」のタブで、詳細が開いたまま URL も詳細に戻る', async ({ page }) => {
  await mockApis(page)
  const title = `E2E 対象の詳細 ${Date.now()}`
  const created = await page.request.post('/api/incidents', {
    data: { title },
    headers: { 'X-Requested-With': 'XMLHttpRequest' },
  })
  expect(created.status()).toBe(201)
  const { incident: { id } } = (await created.json()) as { incident: { id: string } }

  await page.goto(`/#/incidents/${id}`)
  await expect(page.getByRole('heading', { name: title })).toBeVisible()
  // 入口のリンクと同じく、ハッシュの代入で詳細画面へ移る
  await page.evaluate((hash) => { window.location.hash = hash }, ENTITY_HASH)
  await expect(heading(page)).toBeVisible()

  await tabNav(page).getByRole('button', { name: 'インシデント' }).click()
  await expect(page).toHaveURL(new RegExp(`#/incidents/${id}$`))
  await expect(page.getByRole('heading', { name: title })).toBeVisible()
})

test('URL を新しいタブで開くと同じ対象を開き、「戻る」は概要へ移る', async ({ page, context }) => {
  await mockApis(page)
  const opened = await context.newPage()
  await mockApis(opened)
  await opened.goto(`/${ENTITY_HASH}`)
  await expect(heading(opened)).toBeVisible()
  await expect(opened.getByRole('group', { name: '対象の情報' })).toContainText('vc-main')
  await opened.getByRole('button', { name: '戻る' }).click()
  await expect(opened).toHaveURL(/#\/summary$/)
  await expect(tabNav(opened).getByRole('button', { name: /^概要/ })).toHaveAttribute('aria-current', 'page')
  await opened.close()
})

test('アラームの区画: 対象で絞った現在のアラームと発火中のアラートを出し、見出しの件数と合う。行からタイムラインを開ける', async ({ page }) => {
  await mockApis(page)
  const alerts: string[] = []
  page.on('request', (request) => {
    if (request.url().includes('/api/entities/alerts')) alerts.push(request.url())
  })
  await page.goto(`/${ENTITY_HASH}?range=6h`)
  await expect(heading(page)).toBeVisible()
  const facts = page.getByRole('group', { name: '対象の情報' })
  await expect(facts).toContainText('現在の重大アラーム1 件')
  await expect(facts).toContainText('発火中のアラート1 件')

  const section = page.getByRole('region', { name: 'アラームとアラート' })
  const firing = section.getByRole('region', { name: '発火中のアラート' })
  await expect(firing.getByRole('row', { name: /CPU 高負荷/ })).toContainText('指標のしきい値')
  expect(new URL(alerts[0]).searchParams.get('entity_moid')).toBe('host-10')
  expect(new URL(alerts[0]).searchParams.get('vcenter_id')).toBe(VC)

  // 現在のアラームは閉じた開閉の中にある。開くと行とタイムラインへのリンクがある
  await section.getByText('現在のアラーム', { exact: false }).first().click()
  const current = section.getByRole('region', { name: '現在のアラーム' })
  await expect(current.getByRole('link', { name: /Host CPU usage.*タイムラインで開く/ })).toHaveAttribute('href', /entity_moid=host-10/)

  await firing.getByRole('link', { name: /CPU 高負荷.*タイムラインで開く/ }).click()
  await expect(page).toHaveURL(/#\/timeline\?/)
  const hash = new URLSearchParams(new URL(page.url()).hash.split('?')[1])
  expect(hash.get('vcenter_id')).toBe(VC)
  expect(hash.get('entity_moid')).toBe('host-10')
  expect(hash.get('anchor')).toBe('2026-12-09T00:20:00.000Z')
  expect(hash.has('entity')).toBe(false)
})

test('アラームの区画: 発火中のアラートの取得に失敗したら区画の中で理由と再試行を出す', async ({ page }) => {
  await mockApis(page)
  let fail = true
  await page.route('**/api/entities/alerts?*', (route) => (fail
    ? route.fulfill({ status: 500, json: { detail: 'boom' } })
    : route.fulfill({ json: firingAlerts })))
  await page.goto(`/${ENTITY_HASH}`)
  const firing = page.getByRole('region', { name: '発火中のアラート' })
  await expect(firing).toContainText('発火中のアラートを取得できませんでした。')
  // 1 つの区画の失敗で、見出しとほかの区画は消えない（計画書 11 章）
  await expect(heading(page)).toBeVisible()
  const section = page.getByRole('region', { name: 'アラームとアラート' })
  await expect(section.locator('summary', { hasText: '現在のアラーム' })).toContainText('重大 1 件')
  await expect(section.locator('summary', { hasText: '選択期間のアラーム' })).toBeVisible()
  await expect(page.getByRole('group', { name: '対象の情報' })).toContainText('現在の重大アラーム1 件')
  fail = false
  await firing.getByRole('button', { name: '発火中のアラートを再試行' }).click()
  await expect(firing.getByRole('row', { name: /CPU 高負荷/ })).toBeVisible()
  await expect(page.getByRole('group', { name: '対象の情報' })).toContainText('発火中のアラート1 件')
})

test('イベントの区画: 対象の件数・種類・関連の印を出し、イベント一覧とタイムラインを対象で絞って開ける', async ({ page }) => {
  await mockApis(page)
  const sectionRequest = page.waitForRequest((request) => {
    const url = new URL(request.url())
    return url.pathname === '/api/events' && url.searchParams.get('entity_moid') === 'host-10'
  })
  await page.goto(`/${ENTITY_HASH}?range=6h`)
  const sectionWindow = new URL((await sectionRequest).url()).searchParams
  const section = page.getByRole('region', { name: '直近のイベントと構成の差分' })
  const events = section.getByRole('region', { name: '直近のイベント' })
  await expect(events).toContainText('スコア 1 以上のイベント: 2 件')
  await expect(events.getByRole('row', { name: /VmMigratedEvent/ })).toContainText('関連')
  await expect(section.getByRole('region', { name: '構成の差分' })).toContainText('この期間に観測した構成の差分はありません')

  const timeline = new URLSearchParams((await events.getByRole('link', { name: 'タイムラインですべて見る' }).getAttribute('href'))!.split('?')[1])
  // タイムラインも区画と同じ固定の窓で開く
  expect(Object.fromEntries(timeline)).toEqual({
    from: sectionWindow.get('from'), to: sectionWindow.get('to'), vcenter_id: VC, entity_moid: 'host-10', min_score: '1',
  })

  const listRequest = page.waitForRequest((request) => {
    const url = new URL(request.url())
    return url.pathname === '/api/events' && url.searchParams.get('entity_moid') === 'host-10'
  })
  await events.getByRole('link', { name: 'イベント一覧ですべて見る' }).click()
  await expect(page).toHaveURL(/#\/events\?.*entity_moid=host-10/)
  const sent = new URL((await listRequest).url()).searchParams
  expect(sent.get('vcenter_id')).toBe(VC)
  expect(sent.get('min_score')).toBe('1')
  await expect(page.getByText(/対象を moid host-10 で絞っています/)).toBeVisible()
  await expect(page.getByRole('row', { name: /HostConnectionLostEvent/ })).toBeVisible()
  await page.getByRole('button', { name: '対象の絞り込みを外す' }).click()
  await expect(page.getByText(/対象を moid host-10 で絞っています/)).toHaveCount(0)
})

test('イベントの区画: データストアでは構成の差分を読まず、記録していないことを書く', async ({ page }) => {
  await mockApis(page)
  let diffRequests = 0
  page.on('request', (request) => {
    if (request.url().includes('/api/inventory/config-diffs')) diffRequests += 1
  })
  await page.route('**/api/entities/summary?*', (route) => route.fulfill({ json: {
    ...summary, target: { ...summary.target, entity_type: 'Datastore', name: 'ds-01' },
  } }))
  await page.goto(`/${ENTITY_HASH}`)
  const section = page.getByRole('region', { name: '直近のイベントと構成の差分' })
  await expect(section.getByRole('region', { name: '構成の差分' })).toContainText('この種類（データストア）の構成の差分は記録していません。')
  await expect(section.getByRole('region', { name: '直近のイベント' })).toContainText('スコア 1 以上のイベント: 2 件')
  expect(diffRequests).toBe(0)
})

test('イベントの区画: 分散ポートグループでは構成の差分を読み、前後の値と実機で未確認の注記を出す（Issue #567）', async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-12-09T06:00:00Z'))
  await mockApis(page)
  const target = { moid: 'dvportgroup-1', entity_type: 'DistributedVirtualPortgroup', name: `dvpg-${'long-name-'.repeat(8)}` }
  await page.route('**/api/entities/summary?*', (route) => route.fulfill({ json: { ...summary, target: { ...target, removed_at: null } } }))
  const diff = {
    vcenter_id: VC, entity_moid: target.moid, entity_name: target.name, category: 'dvs_portgroup', category_label: '分散ポートグループ',
    element: null, element_label: null, truncated: false, changed_after: '2026-12-09T01:00:00Z', observed_at: '2026-12-09T01:10:00Z',
  }
  let recording: Record<string, unknown> = { items: [
    { ...diff, id: 2, attribute: 'vlan', attribute_label: 'VLAN', old_value: 'DVS の既定に従う', new_value: '20' },
    { ...diff, id: 1, attribute: 'active_uplinks', attribute_label: 'アクティブなアップリンク', old_value: ['Uplink 1'], new_value: ['Uplink 1', 'Uplink 2'] },
  ], total: 2 }
  await page.route('**/api/inventory/config-diffs?*', (route) => route.fulfill({ json: {
    target, source: 'dvs', status: 'ok', disabled_by: null, first_success_at: '2026-12-01T00:00:00Z', recorded_since: '2026-12-01T00:00:00Z',
    last_success_at: '2026-12-09T05:50:00Z', last_failure_at: null, ...recording,
  } }))
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(`/#/entity/${VC}/${target.moid}`)
  const diffs = page.getByRole('region', { name: '構成の差分', exact: true })
  await expect(diffs).toContainText('分散ポートグループ・VLAN: DVS の既定に従う → 20')
  await expect(diffs).toContainText('分散スイッチの構成の読み方は、実機で確かめていません。')
  const over = await diffs.evaluate((el) => el.scrollWidth - el.clientWidth)
  expect(over).toBeLessThanOrEqual(0)

  // 既定（無効）では、差分が無いと書かずに設定の名前を出す
  recording = { status: 'disabled', disabled_by: 'INVENTORY_CONFIG_DVS_ENABLED', items: [], total: 0 }
  await page.reload()
  await expect(diffs).toContainText('分散スイッチの構成の記録は無効です（INVENTORY_CONFIG_DVS_ENABLED）。')
  await expect(diffs).not.toContainText('差分はありません')
  await expect(diffs).not.toContainText('実機で確かめていません')
})

const metricDef = (key: string, entityType: string) => ({
  collector_id: 'builtin', key, display_name: key, unit: '%', entity_type: entityType, series_mode: 'entity', category: 'c', description: '',
})

/** メトリクスの区画（PR E）の API。値は期間の終わりの 1 時間前から 5 分ごとに、帯は host.cpu.usage_pct だけ集計の対象外にする。 */
async function mockMetrics(page: Page) {
  await page.route('**/api/metrics/catalog', (route) => route.fulfill({ json: { metrics: [
    metricDef('host.cpu.usage_pct', 'HostSystem'), metricDef('host.mem.usage_pct', 'HostSystem'),
    metricDef('host.cpu.ready_pct', 'HostSystem'), metricDef('host.disk.max_latency_ms', 'HostSystem'),
    metricDef('vm.cpu.ready_pct', 'VirtualMachine'), metricDef('vm.mem.balloon_bytes', 'VirtualMachine'),
    metricDef('vm.disk.latency_ms', 'VirtualMachine'), metricDef('datastore.space.used_pct', 'Datastore'),
    metricDef('datastore.latency.read_ms', 'Datastore'), metricDef('datastore.latency.write_ms', 'Datastore'),
  ] } }))
  await page.route('**/api/metrics?*', (route) => {
    const params = new URL(route.request().url()).searchParams
    const to = Date.parse(params.get('to')!)
    const key = params.get('metric_key')!
    const points = key === 'host.cpu.ready_pct' ? [] : Array.from({ length: 12 }, (_, i) => ({
      sampled_at: new Date(to - (12 - i) * 300_000).toISOString(), value: 10 + i, entity_name: 'esx-01',
      entity_moid: params.get('entity_moid'), metric_key: key, vcenter_id: VC,
    }))
    return route.fulfill({ json: { points, total: points.length } })
  })
  await page.route('**/api/metrics/baseline?*', (route) => {
    const params = new URL(route.request().url()).searchParams
    const hour = new Date(Math.floor(Date.parse(params.get('to')!) / 3_600_000) * 3_600_000 - 3_600_000).toISOString()
    return route.fulfill({ json: params.get('metric_key') === 'host.cpu.usage_pct'
      ? { enabled: true, weeks: 4, points: [], aggregated: false }
      : { enabled: true, weeks: 4, points: [{ hour_start: hour, low: 8, median: 14, high: 20, weeks: 4 }] } })
  })
}

test('メトリクスの区画: ホストは 4 つの指標と平常の帯を同じ期間で読み、帯の状態を書く（初回の要求は 9 本）', async ({ page }) => {
  await mockApis(page)
  await mockMetrics(page)
  const metricRequests: URL[] = []
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.pathname.startsWith('/api/metrics')) metricRequests.push(url)
  })
  const sectionRequest = page.waitForRequest((request) => new URL(request.url()).pathname === '/api/events'
    && new URL(request.url()).searchParams.get('entity_moid') === 'host-10')
  await page.goto(`/${ENTITY_HASH}?range=6h`)
  const sectionWindow = new URL((await sectionRequest).url()).searchParams
  const section = page.getByRole('region', { name: '主なメトリクス' })
  await expect(section.getByRole('figure')).toHaveCount(4)
  await expect(section.getByRole('figure', { name: 'CPU 使用率（%）' })).toContainText('この指標は、平常の帯を集計していません。')
  await expect(section.getByRole('figure', { name: 'メモリ使用率（%）' })).toContainText('灰色の帯は平常の範囲（直近 4 週）です。')
  await expect(section.getByRole('figure', { name: 'メモリ使用率（%）' })).toContainText('最新 21')
  await expect(section.getByRole('figure', { name: 'CPU Ready（%）' }))
    .toContainText('この期間は記録がありません（電源の入った VM が無いホストでは記録しません）。')
  await expect(section.getByRole('figure', { name: 'ディスク遅延（ms）' })).toContainText('収集の窓の中の最大値です。平均ではありません。')
  await expect.poll(() => metricRequests.length).toBe(9)
  expect(metricRequests.filter((u) => u.pathname === '/api/metrics/catalog')).toHaveLength(1)
  for (const url of metricRequests.filter((u) => u.pathname !== '/api/metrics/catalog')) {
    // 区画は、イベントの区画と同じ期間で読む
    expect([url.searchParams.get('from'), url.searchParams.get('to')]).toEqual([sectionWindow.get('from'), sectionWindow.get('to')])
    expect(url.searchParams.get('entity_moid')).toBe('host-10')
  }
  await expect(section.locator('.recharts-surface')).toHaveCount(4)
})

test('メトリクスの区画: VM は 3 つの指標を読み、平常の帯は読まない（初回の要求は 4 本）', async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-12-09T06:00:00Z'))
  await mockApis(page)
  await mockMetrics(page)
  await page.route('**/api/entities/summary?*', (route) => route.fulfill({ json: {
    ...summary, target: { ...summary.target, moid: 'vm-1', entity_type: 'VirtualMachine', name: 'vm-01' },
  } }))
  const metricRequests: URL[] = []
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (url.pathname.startsWith('/api/metrics')) metricRequests.push(url)
  })
  await page.goto(`/#/entity/${VC}/vm-1`)
  const section = page.getByRole('region', { name: '主なメトリクス' })
  await expect(section.getByRole('figure')).toHaveCount(3)
  await expect(section).toContainText('VM の値は、既定では、負荷の高いホストの上位の VM だけを記録します。')
  await expect.poll(() => metricRequests.length).toBe(4)
  expect(metricRequests.filter((u) => u.pathname === '/api/metrics/baseline')).toHaveLength(0)
})

test('メトリクスの区画: データストアは容量と読み書きの遅延を出し、遅延の記録が無いことを「遅延が無い」と読ませない（Issue #563）', async ({ page }) => {
  await page.clock.setFixedTime(new Date('2026-12-09T06:00:00Z'))
  await mockApis(page)
  await mockMetrics(page)
  await page.route(/\/api\/metrics\?.*metric_key=datastore\.latency\.write_ms/, (route) => route.fulfill({ json: { points: [], total: 0 } }))
  await page.route('**/api/entities/summary?*', (route) => route.fulfill({ json: {
    ...summary, target: { ...summary.target, moid: 'datastore-1', entity_type: 'Datastore', name: 'ds-01' },
  } }))
  const baselines: string[] = []
  page.on('request', (request) => {
    if (request.url().includes('/api/metrics/baseline')) baselines.push(request.url())
  })
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(`/#/entity/${VC}/datastore-1`)
  const section = page.getByRole('region', { name: '主なメトリクス' })
  await expect(section.getByRole('figure')).toHaveCount(3)
  await expect(section.getByRole('figure', { name: '容量の使用率（%）' })).toContainText('最新 21 %')
  const read = section.getByRole('figure', { name: '読み取りの遅延（ms）' })
  await expect(read).toContainText('最新 21 ms')
  await expect(read).toContainText('1 回の収集で読んだ時間（既定 5 分）の中の、このデータストアを使う全ホストの最大値です。平均ではありません。')
  await expect(section.getByRole('figure', { name: '書き込みの遅延（ms）' }))
    .toContainText('この期間は記録がありません（遅延が無いとは限りません。環境や設定によっては記録できません）。')
  await expect(section.locator('.recharts-surface')).toHaveCount(2)
  expect(baselines).toHaveLength(0)
  expect(await section.evaluate((el) => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(0)
})

test('関係とインシデントの区画: 関係する対象から別の対象の詳細へ移れ、紐付いたインシデントと見出しの件数が合う（初回の要求はホストで 22 本）', async ({ page }) => {
  await mockApis(page)
  await mockMetrics(page)
  const SECTION_PATHS = [
    '/api/entities/summary', '/api/alarms/active', '/api/alarms/history', '/api/entities/alerts', '/api/events',
    '/api/inventory/config-diffs', '/api/metrics/catalog', '/api/metrics', '/api/metrics/baseline',
    '/api/inventory/impact', '/api/entities/incidents', '/api/inventory/entity-states', '/api/inventory/entity-state-changes',
  ]
  const sectionRequests: URL[] = []
  page.on('request', (request) => {
    const url = new URL(request.url())
    if (SECTION_PATHS.includes(url.pathname)) sectionRequests.push(url)
  })
  await page.goto(`/${ENTITY_HASH}?range=6h`)
  const relations = page.getByRole('region', { name: '関係する対象' })
  await expect(relations.getByRole('heading', { name: 'VM（2 件）' })).toBeVisible()
  await expect(relations.getByRole('link', { name: 'vm-02' }).locator('..')).toContainText('（現在は見えない）')
  const incidents = page.getByRole('region', { name: '紐付いている過去のインシデント（解決済みを含む）' })
  const incidentLink = incidents.getByRole('link', { name: 'esx-01 の切断' })
  await expect(incidentLink).toHaveAttribute('href', `#/incidents/${INCIDENT_ID}`)
  await expect(incidents.getByRole('row', { name: /esx-01 の切断/ })).toContainText('イベント 2・通知 1')
  const facts = page.getByRole('group', { name: '対象の情報' })
  await expect(facts.getByText('紐付くインシデント').locator('xpath=following-sibling::dd')).toHaveText('1 件')
  // 区画の初回の要求: 見出し 1・アラーム 3・イベント 2・メトリクス 9・関係 1・インシデント 1・現在の状態 7（物理 NIC の今の値と変化を含む）
  await expect.poll(() => sectionRequests.length).toBe(24)
  await page.waitForTimeout(500)
  expect(sectionRequests).toHaveLength(24)
  const impact = sectionRequests.find((u) => u.pathname === '/api/inventory/impact')!
  expect(Object.fromEntries(impact.searchParams)).toEqual({ vcenter_id: VC, entity_moid: 'host-10' })

  // 関係する対象のリンクで、その対象の詳細（同じ期間）へ移る。前の対象の関係は出さない
  await page.route('**/api/entities/summary?*', (route) => route.fulfill({ json: {
    ...summary, target: { ...summary.target, moid: 'vm-1', entity_type: 'VirtualMachine', name: 'vm-01' },
  } }))
  await page.route('**/api/inventory/impact?*', (route) => route.fulfill({ json: {
    ...hostImpact, target: { moid: 'vm-1', entity_type: 'VirtualMachine', name: 'vm-01' },
    groups: [{ relation: 'hosts', items: [{ moid: 'host-10', entity_type: 'HostSystem', name: 'esx-01', removed: false }], total: 1 }],
  } }))
  await relations.getByRole('link', { name: 'vm-01' }).click()
  await expect(page).toHaveURL(new RegExp(`#/entity/${VC}/vm-1\\?range=6h$`))
  await expect(page.getByRole('heading', { level: 2 })).toHaveText('対象の詳細: vm-01（VM）')
  const vmRelations = page.getByRole('region', { name: '関係する対象' })
  await expect(vmRelations.getByRole('link', { name: 'esx-01' })).toHaveAttribute('href', `${ENTITY_HASH}?range=6h`)
  await expect(vmRelations.getByRole('link', { name: 'vm-02' })).toHaveCount(0)
})

test('現在の状態の区画: ホストの今の値・持ち越し・センサーの異常・割り当てたライセンス・期間の再起動を出す', async ({ page }) => {
  await mockApis(page)
  await mockMetrics(page)
  await page.goto(`/${ENTITY_HASH}?range=6h`)
  const states = page.getByRole('region', { name: '現在の状態' })
  const table = states.getByRole('table', { name: '今の状態' })
  await expect(table.getByRole('row', { name: /接続の状態/ })).toBeVisible()
  await expect(table.getByRole('row', { name: /メンテナンスモード/ })).toContainText('前回の値（今回は読めませんでした。')
  const license = table.getByRole('row', { name: /割り当てたライセンス/ })
  await expect(license).toContainText('vSphere 8 Enterprise Plus')
  // エディションのキーは出さない
  await expect(states).not.toContainText('esx.enterprisePlus')
  const sensors = states.getByRole('region', { name: 'センサー' })
  await expect(sensors).toContainText('センサー: 2 件（正常 1・異常 1）')
  await expect(sensors.getByRole('table', { name: '正常でないセンサー' }).getByRole('row', { name: /PSU 2/ })).toBeVisible()
  await expect(states.getByRole('region', { name: 'ハードウェアの状態' })).toContainText('ハードウェアの状態の記録はありません。')
  await expect(states.getByRole('region', { name: '期間の状態の変化' })).toContainText('ホストの再起動（ホストの時計で')
  // 物理 NIC のリンクの記録は既定で無効。無効とだけ出し、変化の欄は出さない
  await expect(states).toContainText('物理 NIC のリンクの記録は無効です（INVENTORY_STATE_PNIC_ENABLED）。')
  await expect(states.getByRole('region', { name: '期間の物理 NIC のリンクの変化' })).toHaveCount(0)
})

test('物理 NIC のリンク: 速度の低下と変化を文字で出し、NIC が多く装置名が長くても、狭い画面でこの区画が横にはみ出さない', async ({ page }) => {
  const longName = `vmnic-${'long-device-name'.repeat(7)}`
  pnicRecording = stateRecording
  hostPnics = [...Array.from({ length: 16 }, (_, i) => `vmnic${i}`), longName].map((element, i) =>
    stateItem('host.pnic', '物理 NIC のリンク', i === 1 ? { ...pnicLink, speed_mb: 1000 }
      : i === 2 ? { ...pnicLink, speed_mb: 100, duplex: false, configured_speed_mb: 100, configured_duplex: false }
        : pnicLink, { element }))
  hostPnicChanges = [{
    id: 9, vcenter_id: VC, entity_moid: 'host-10', entity_type: 'HostSystem', entity_name: 'esx-01',
    key: 'host.pnic', key_label: '物理 NIC のリンク', element: 'vmnic1', kind: 'change',
    old_value: pnicLink, new_value: { ...pnicLink, speed_mb: 1000 }, truncated: false,
    occurred_at: null, changed_after: '2026-12-09T00:55:00Z', observed_at: '2026-12-09T01:05:00Z',
  }]
  await mockApis(page)
  await mockMetrics(page)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto(`/${ENTITY_HASH}?range=6h`)
  const table = page.getByRole('table', { name: '物理 NIC のリンク' })
  await expect(table.getByRole('row')).toHaveCount(18)
  await expect(table.getByRole('row', { name: /^vmnic1 / })).toContainText('最大より低速1 Gbps・全二重')
  await expect(page.getByRole('region', { name: '期間の物理 NIC のリンクの変化' })).toContainText('（vmnic1）: 10 Gbps・全二重 → 1 Gbps・全二重')
  // ほかの区画を外して、この区画だけの幅を見る
  await page.addStyleTag({ content: '.entity-detail__section:not(:has(.entity-states)) { display: none }' })
  // 表は枠の中で横に動かし、区画を押し広げない（ページの余白に収まる分は、ページの幅に出ない）
  const frame = (await table.locator('..').boundingBox())!
  const states = (await page.locator('.entity-states').boundingBox())!
  expect(frame.x + frame.width).toBeLessThanOrEqual(states.x + states.width)
  expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0)
  // 長い装置名があっても、今のリンクは表を横に動かさずに読める
  const link = (await table.getByRole('row', { name: /^vmnic1 / }).getByRole('cell').first().boundingBox())!
  expect(link.x + link.width).toBeLessThanOrEqual(frame.x + frame.width)
})

test('読めない URL では問い合わせず、理由を出す', async ({ page }) => {
  let requested = 0
  await page.route('**/api/entities/summary?*', (route) => {
    requested += 1
    return route.fulfill({ json: summary })
  })
  await page.goto('/#/entity/not-a-uuid/host-10')
  await expect(page.getByText('この URL では対象を開けません。vCenter の ID が UUID の形ではありません。')).toBeVisible()
  await expect(page).toHaveURL(/#\/entity\/not-a-uuid\/host-10$/)
  expect(requested).toBe(0)
})
