import { expect, test, type Page } from './fixtures'
import { INCIDENT_ID, INCIDENT_LIST, INCIDENT_TITLE } from '../src/test/incidentFixtures'
import { VIEW_RESPONSE_EXAMPLE } from '../src/test/timelineViewFixtures'

/** 手掛かりの要約・調査条件の欄の畳み・裏付けの候補の選択（Issue #544）。 */
const response = VIEW_RESPONSE_EXAMPLE
const start = Date.parse(response.from_utc)
const timestamp = (minute: number) => new Date(start + minute * 60_000).toISOString()

function clueView() {
  const items = Array.from({ length: 20 }, (_, index) => ({
    ...response.items[0],
    id: `event:${index + 1}`,
    title: `手掛かりのイベント ${index + 1}`,
    timestamp_utc: timestamp(index * 3),
    end_utc: null,
    count: 1,
    ref: { event_id: index + 1, event_type: 'VmPoweredOffEvent' },
  }))
  const pattern = (n: number) => ({
    pattern_id: `pattern-${n}`, title: `障害パターン ${n}`, description: '説明', level: 'critical',
    vcenter_id: '11111111-1111-1111-1111-111111111111', vcenter_name: 'vc-detail',
    entity_moid: `host-${n}`, entity_name: `esx-${n}`, entity_type: 'HostSystem',
    first_utc: timestamp(n), last_utc: timestamp(n + 5), event_count: 3, event_ids: [n, n + 1, n + 2],
    subject: null, device_id: null,
  })
  const changes = Array.from({ length: 3 }, (_, index) => ({
    kind: 'vm_reconfigure', label: `構成変更 ${index + 1}`,
    first_utc: timestamp(30 + index), last_utc: timestamp(30 + index), event_ids: [10 + index], event_count: 1,
  }))
  return {
    ...response,
    overview: items.map((_item, index) => ({
      ...response.overview[0], bucket_start_utc: timestamp(index * 3), event_total: 1, event_notable: 1, alert: 0,
    })),
    items,
    total_items: items.length,
    highlights: {
      ...response.highlights,
      first_signal: items[0],
      detected_patterns: [pattern(1), pattern(2)],
      detected_patterns_total: 2,
      config_changes: changes,
      config_changes_total: changes.length,
    },
  }
}

async function openTimeline(page: Page, width: number, height: number) {
  await page.setViewportSize({ width, height })
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: clueView() }))
  const params = new URLSearchParams({ from: response.from_utc, to: response.to_utc })
  await page.goto(`/#/timeline?${params}`)
  const summary = page.getByRole('region', { name: '手掛かりの要約' })
  const open = summary.getByRole('button', { name: /^手掛かりを見る: 障害パターン 2 件/ })
  await expect(open).toBeVisible()
  return { summary, open }
}

test('1366×768 の起点なしの最初の画面で、障害パターンの件数と最初の兆候の時刻がスクロールせずに見える', async ({ page }) => {
  const { summary, open } = await openTimeline(page, 1366, 768)
  expect(await page.evaluate(() => window.scrollY)).toBe(0)
  await expect(open).toHaveAccessibleName(/最初の兆候 \S/)
  for (const text of ['障害パターン 2 件', '最初の兆候']) {
    const part = summary.getByText(text, { exact: false }).first()
    await expect(part).toBeInViewport({ ratio: 1 })
  }
  const box = (await summary.boundingBox())!
  expect(box.y + box.height).toBeLessThanOrEqual(768)
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0)

  // 読み込みが済んだら調査条件の欄は畳まれ、「条件を表示」で開ける（畳んだ状態の代表の経路）。
  const bar = page.getByRole('region', { name: 'タイムラインの条件' })
  await expect(bar).toHaveAttribute('data-collapsed', 'true')
  await expect(bar.getByRole('combobox', { name: 'vCenter' })).toBeHidden()
  await bar.getByRole('button', { name: '条件を表示' }).click()
  await expect(bar.getByRole('combobox', { name: 'vCenter' })).toBeVisible()
  await expect(bar).not.toHaveAttribute('data-collapsed')

  // 要約を押すと手掛かりの欄へ移る。
  await open.click()
  await expect(page.getByRole('heading', { name: '自動で見つけた手掛かり' })).toBeInViewport()
})

test('幅 390px でも手掛かりの要約が横にはみ出さない', async ({ page }) => {
  const { summary } = await openTimeline(page, 390, 844)
  const box = (await summary.boundingBox())!
  expect(box.x).toBeGreaterThanOrEqual(0)
  expect(box.x + box.width).toBeLessThanOrEqual(390)
  expect(await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)).toBeLessThanOrEqual(0)
})

test('裏付けの候補をキーボードで選び、1 つのボタンでまとめてインシデントに追加する', async ({ page }) => {
  await openTimeline(page, 1440, 900)
  const sent: unknown[] = []
  await page.route(/\/api\/incidents\?/, (route) => route.fulfill({ json: INCIDENT_LIST }))
  await page.route(`**/api/incidents/${INCIDENT_ID}/events`, async (route) => {
    const body = route.request().postDataJSON() as { items: { id: number }[] }
    sent.push(body)
    await route.fulfill({
      json: { added: body.items.length, results: body.items.map(({ id }) => ({ id, result: 'added', link_id: id })) },
    })
  })
  const records = page.getByRole('region', { name: 'インシデントに記録' })
  const candidates = records.getByRole('list', { name: '裏付けとして追加する候補' })
  const pattern = candidates.getByRole('checkbox', { name: /^障害パターン「障害パターン 1」/ })
  const change = candidates.getByRole('checkbox', { name: /^構成変更「構成変更 1」/ })
  await pattern.focus()
  await page.keyboard.press('Space')
  await change.focus()
  await page.keyboard.press('Space')
  await expect(pattern).toBeChecked()
  await expect(change).toBeChecked()
  await expect(records.getByRole('status')).toHaveText('2 件を選んでいます')
  // 1 行に収める（チェックボックスと文が同じ行に並ぶ）。
  const rowHeight = (await candidates.getByRole('listitem').first().boundingBox())!.height
  expect(rowHeight).toBeLessThan(48)

  await records.getByRole('button', { name: '選んだ 2 件をインシデントに追加' }).click()
  const dialog = page.getByRole('dialog', { name: 'インシデントに追加' })
  await expect(dialog.getByRole('option', { name: INCIDENT_TITLE })).toBeAttached()
  await dialog.getByRole('combobox', { name: '未解決のインシデント' }).selectOption(INCIDENT_ID)
  await dialog.getByRole('button', { name: '追加' }).click()
  await expect(dialog.getByRole('status')).toHaveText('選んだ 2 件の候補は、すべてインシデントに紐付いています。')
  expect(sent).toHaveLength(2)
  await dialog.getByRole('button', { name: '閉じる' }).click()
  await expect(records.getByRole('list', { name: 'この画面から追加した証跡' }).getByRole('listitem')).toHaveCount(2)
  // 送ったら選択を空にする（同じ候補をそのまま送り直させない）。
  await expect(pattern).not.toBeChecked()
  await expect(change).not.toBeChecked()
  await expect(records.getByRole('button', { name: '選んだ 0 件をインシデントに追加' })).toBeVisible()
})

// cluster は観測の注記が外に出る形（stale）、cluster-ok は所属の時刻を「説明」の中に置く形。
// device-cut: メンバーが上限で切れ（60 台のうち 3 件）、同じ対象・同じ時間帯の別の行もある、見出しがいちばん重くなりうる形。
type GroupKind = 'device' | 'device-cut' | 'cluster' | 'cluster-ok'
// クラスタのまとまり（PR B2）は、長い名前・観測の注記・候補のデータストアで、いちばん行が増える形にする。
const CLUSTER_NAME = 'production-cluster-with-a-very-long-name-01'
const CLUSTER_LABEL = `クラスタ ${CLUSTER_NAME} のホスト 3 台`
const DEVICE_LABEL = 'デバイス naa.6000d31000mock000000000000000001 のホスト 3 台'

/** 同じデバイス（PDL）か同じクラスタ（mpx. の PDL）の 3 台のホストのまとまりと、単独の検知 1 件（Issue #573）。 */
function groupView(kind: GroupKind = 'device') {
  const view = clueView()
  // 単独の検知は一覧の 1 行（event:1）に当たる。
  const single = { ...view.highlights.detected_patterns[0], event_ids: [1], event_count: 1 }
  const byDevice = kind === 'device' || kind === 'device-cut'
  const device = byDevice ? 'naa.6000d31000mock000000000000000001' : 'mpx.vmhba32:C0:T0:L0'
  const members = [1, 2, 3].map((n) => ({
    ...single, pattern_id: 'pdl', title: '永続的なデバイスの喪失（PDL）', entity_moid: `host-pdl-${n}`,
    entity_name: `esxi-pdl-0${n}.example.invalid`, subject: 'device', device_id: device,
    first_utc: timestamp(10 + n), last_utc: timestamp(10 + n), event_count: 1, event_ids: [100 + n],
  }))
  const group = {
    group_id: '0123456789abcdef', pattern_id: 'pdl', title: members[0].title, description: 'ストレージのパスを確認してください。',
    level: 'critical', vcenter_id: single.vcenter_id, vcenter_name: single.vcenter_name,
    scope: byDevice
      ? { kind: 'device', moid: null, name: null, device_id: device }
      : { kind: 'cluster', moid: 'domain-c1001', name: CLUSTER_NAME, device_id: null },
    host_count: kind === 'device-cut' ? 60 : 3,
    first_utc: timestamp(11), last_utc: timestamp(13), event_count: 3, members, members_total: kind === 'device-cut' ? 60 : 3,
    ...(!byDevice ? {
      relations_observed_at: timestamp(0), relations_status: kind === 'cluster' ? 'stale' : 'ok', relations_unobserved_hosts: 0,
      candidate_datastores: { total: 3, items: [1, 2, 3].map((n) => ({
        moid: `datastore-${n}`, name: `shared-datastore-for-production-workloads-with-a-long-name-0${n}`,
      })) },
    } : {}),
  }
  // メンバーの先頭のイベントの行（PR D: まとまりの見出しの「一覧の該当行を強調」が出る、行がいちばん増える形）。
  const memberRows = members.map((member, index) => ({
    ...view.items[0], id: `event:${101 + index}`, title: `PdlEvent ${index + 1}`, timestamp_utc: member.first_utc,
    entity_name: member.entity_name, ref: { event_id: 101 + index, event_type: 'PdlEvent', entity_moid: member.entity_moid },
  }))
  // 同じ対象・同じ時間帯の、検知に入らない行（PR D の前は見出しに「ほかに同じ対象・同じ時間帯の行」が出た）。
  const relatedRows = kind === 'device-cut' ? members.map((member, index) => ({
    ...view.items[0], id: `event:${201 + index}`, title: `ScsiEvent ${index + 1}`, timestamp_utc: member.first_utc,
    entity_name: member.entity_name, ref: { event_id: 201 + index, event_type: 'ScsiEvent', entity_moid: member.entity_moid },
  })) : []
  return {
    ...view,
    items: [...view.items, ...memberRows, ...relatedRows],
    total_items: view.items.length + memberRows.length + relatedRows.length,
    highlights: {
      ...view.highlights,
      detected_patterns: [...members, single],
      detected_patterns_total: 4,
      detected_pattern_rows: [{ kind: 'group', group }, { kind: 'detection', detection: single }],
      detected_pattern_rows_total: 2,
    },
  }
}

async function openGroupCard(page: Page, width: number, kind: GroupKind = 'device') {
  await page.setViewportSize({ width, height: 900 })
  await page.unroute('**/api/incident-timeline/view')
  await page.route('**/api/incident-timeline/view', (route) => route.fulfill({ json: groupView(kind) }))
  const params = new URLSearchParams({ from: response.from_utc, to: response.to_utc })
  // 同じ URL の goto はハッシュだけの移動で読み込み直さない（開閉の状態が残る）ので、横幅ごとに読み込み直す。
  await page.goto('about:blank')
  await page.goto(`/#/timeline?${params}`)
  const patterns = page.getByRole('region', { name: '検知した障害パターン' })
  const label = kind === 'device' ? DEVICE_LABEL : kind === 'device-cut' ? DEVICE_LABEL.replace('3 台', '60 台') : CLUSTER_LABEL
  const card = patterns.getByRole('group', { name: label, exact: false })
  await expect(card).toBeVisible()
  return { patterns, card }
}

test('まとまりを 1 枚のカードで出し、ホストごとの検知を開いてたどれる（Issue #573）', async ({ page }) => {
  const { patterns, card } = await openGroupCard(page, 1366)
  await expect(page.getByRole('region', { name: '手掛かりの要約' }).getByRole('button', { name: /^手掛かりを見る: 障害パターン 2 件/ })).toBeVisible()
  await expect(card.getByText('デバイス naa.6000d31000mock000000000000000001 のホスト 3 台')).toBeVisible()
  await expect(patterns.getByText('esx-1')).toBeVisible()
  const members = card.locator('details.timeline-highlights__pattern-members')
  await expect(members.getByText('esxi-pdl-01.example.invalid')).toBeHidden()
  await card.getByText('ホストごとの検知（3 件）').click()
  for (const n of [1, 2, 3]) await expect(members.getByText(`esxi-pdl-0${n}.example.invalid`)).toBeVisible()
  await expect(members.getByRole('button', { name: 'インシデントに追加' })).toHaveCount(3)
  await expect(card.getByRole('button', { name: 'ここを起点にする' })).toHaveCount(4)
})

test('まとまりの行がある応答でも、単独の検知のカードの「一覧の行へ移動」で一覧の行を強調する（Issue #573）', async ({ page }) => {
  const { patterns } = await openGroupCard(page, 1366)
  const single = patterns.getByRole('listitem').filter({ hasText: 'esx-1' }).filter({ hasNotText: 'ホストごとの検知' })
  await expect(single).toHaveAttribute('data-clue-key', /.+/)
  await single.getByRole('button', { name: /^一覧の行へ移動/ }).click()
  const list = page.getByRole('list', { name: '出来事の一覧' })
  await expect(list.locator('[data-item-id="event:1"]')).toHaveClass(/timeline-row--highlighted/)
  await expect(list.locator('.timeline-row--highlighted')).toHaveCount(1)
})

test('まとまりの「ホストごとの検知」から全メンバーの行を強調し、見出しからホストごとに先頭のイベントを追加する（Issue #573 の PR D）', async ({ page }) => {
  const { card } = await openGroupCard(page, 1366)
  // 見出しの操作は「ここを起点にする」と「インシデントに追加」だけ。一覧の強調は開いた中にある。
  await expect(card.locator(':scope > .timeline-highlights__actions > button')).toHaveText(['ここを起点にする', 'インシデントに追加'])
  const highlight = card.getByRole('button', { name: /^一覧の該当行を強調（3 行）/ })
  await expect(highlight).toBeHidden()
  await card.getByText('ホストごとの検知（3 件）').click()
  await highlight.click()
  const list = page.getByRole('list', { name: '出来事の一覧' })
  await expect(list.locator('.timeline-row--highlighted')).toHaveCount(3)
  for (const id of [101, 102, 103]) await expect(list.locator(`[data-item-id="event:${id}"]`)).toHaveClass(/timeline-row--highlighted/)
  const sent: unknown[] = []
  await page.route(/\/api\/incidents\?/, (route) => route.fulfill({ json: INCIDENT_LIST }))
  await page.route(`**/api/incidents/${INCIDENT_ID}/events`, async (route) => {
    const body = route.request().postDataJSON() as { items: { id: number }[] }
    sent.push(body)
    await route.fulfill({ json: { added: body.items.length, results: body.items.map(({ id }) => ({ id, result: 'added', link_id: id })) } })
  })
  // 見出しの追加は 1 つ（メンバーの追加は畳んだ中にある）。
  await card.locator(':scope > .timeline-highlights__actions').getByRole('button', { name: 'インシデントに追加' }).click()
  const dialog = page.getByRole('dialog', { name: 'インシデントに追加' })
  await expect(dialog.getByText('ホスト 3 台の、それぞれ最初のイベントを 1 件ずつ追加します')).toBeVisible()
  await expect(dialog.getByRole('option', { name: INCIDENT_TITLE })).toBeAttached()
  await dialog.getByRole('combobox', { name: '未解決のインシデント' }).selectOption(INCIDENT_ID)
  await dialog.getByRole('button', { name: '追加' }).click()
  await expect.poll(() => sent).toHaveLength(1)
  expect((sent[0] as { items: { id: number }[] }).items.map(({ id }) => id)).toEqual([101, 102, 103])
})

test('クラスタのまとまりに、観測の注記と候補のデータストアを出し、メンバーを手掛かりと結ぶ（Issue #573 の PR B2）', async ({ page }) => {
  const { card } = await openGroupCard(page, 1366, 'cluster')
  await expect(card.getByText(CLUSTER_LABEL)).toBeVisible()
  await expect(card.getByText(/^クラスタの所属: .+ の観測による（観測の間が空いているため、所属が変わっていた可能性があります）$/)).toBeVisible()
  await expect(card.getByText(/^候補のデータストア（全ホストがマウント。原因とは限りません）: shared-datastore-/)).toBeVisible()
  await card.getByText('ホストごとの検知（3 件）').click()
  const member = card.getByRole('listitem').filter({ hasText: 'esxi-pdl-01.example.invalid' })
  await expect(member).toHaveAttribute('data-clue-key', /.+/)
})

for (const theme of ['light', 'dark'] as const) for (const kind of ['device', 'device-cut', 'cluster', 'cluster-ok'] as const) {
  test(`まとまりのカード（${kind}）は ${theme} の 4 つの横幅で横にはみ出さない（Issue #573）`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: theme })
    const measured: Record<string, unknown>[] = []
    for (const width of [1920, 1366, 1024, 768]) {
      const { card } = await openGroupCard(page, width, kind)
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme)
      const summary = card.getByText(/^ホストごとの検知（(3|60) 件）$/)
      const closedHeight = (await card.boundingBox())!.height
      // 畳んだ見出しの操作は 2 つ（Issue #573 の PR D のレビュー）。メンバーが切れたときは台数の近くに印だけを出す。
      await expect(card.locator(':scope > .timeline-highlights__actions > button')).toHaveCount(2)
      if (kind === 'device-cut') await expect(card.locator('.timeline-row__kind', { hasText: '一部' })).toBeVisible()
      await summary.click()
      await expect(card.getByText('esxi-pdl-03.example.invalid')).toBeVisible()
      const metrics = await card.evaluate((el) => {
        const cardBox = el.getBoundingClientRect()
        const buttons = Array.from(el.querySelectorAll('button')).map((b) => b.getBoundingClientRect())
        const overflowing = Array.from(el.querySelectorAll('*')).filter((child) => {
          const r = child.getBoundingClientRect()
          return r.width > 0 && (r.right > cardBox.right + 0.5 || r.left < cardBox.left - 0.5)
        }).length
        return {
          openHeight: Math.round(cardBox.height),
          cardWidth: Math.round(cardBox.width),
          minButtonHeight: Math.round(Math.min(...buttons.map((b) => b.height))),
          minButtonWidth: Math.round(Math.min(...buttons.map((b) => b.width))),
          // 見出しの操作の行（PR D のレビューで「ここを起点にする」と「インシデントに追加」だけにした）。折り返して何段になるか。
          headerButtons: el.querySelectorAll(':scope > .timeline-highlights__actions > button').length,
          headerActionsHeight: Math.round(el.querySelector(':scope > .timeline-highlights__actions')!.getBoundingClientRect().height),
          overflowing,
          pageOverflow: document.documentElement.scrollWidth - window.innerWidth,
          // 比べるための、まとまりの外の単独の検知のカードのボタン（今の形のまま）。
          singleMinButtonHeight: Math.round(Math.min(...Array.from(
            el.closest('ul')!.querySelectorAll(':scope > li:not(.timeline-highlights__pattern-group) button'),
          ).map((b) => b.getBoundingClientRect().height))),
        }
      })
      measured.push({ width, closedHeight: Math.round(closedHeight), ...metrics })
      expect(metrics.overflowing).toBe(0)
      expect(metrics.pageOverflow).toBeLessThanOrEqual(0)
      expect(metrics.minButtonHeight).toBeGreaterThanOrEqual(24)
      expect(metrics.minButtonHeight).toBe(metrics.singleMinButtonHeight)
    }
    console.log(`[group-card ${kind} ${theme}] ${JSON.stringify(measured)}`)
  })
}

/** 畳んだ欄の中に焦点が残っていないか（隠れた操作に焦点を置かない）。 */
const focusInsideControls = (page: Page) => page.evaluate(() => Boolean(document.activeElement?.closest('.timeline-bar__controls')))

for (const via of ['クリック', 'Enter'] as const) {
  test(`実際の操作で条件を変えて確定（${via}）すると、読み込みが済んだら欄を畳み、焦点を欄の中に残さない`, async ({ page }) => {
    await openTimeline(page, 1440, 900)
    const bar = page.getByRole('region', { name: 'タイムラインの条件' })
    await expect(bar).toHaveAttribute('data-collapsed', 'true')
    await bar.getByRole('button', { name: '条件を表示' }).click()
    await expect(bar).not.toHaveAttribute('data-collapsed')
    if (via === 'クリック') {
      // 期間のプリセットを押すと焦点はそのボタンに移る（下書きに入る）。
      await bar.getByRole('button', { name: '直近 6 時間' }).click()
    } else {
      await bar.getByRole('checkbox', { name: 'ログ' }).click()
    }
    const confirm = bar.getByRole('button', { name: 'この条件で読み込む' })
    if (via === 'クリック') await confirm.click()
    else await confirm.press('Enter')
    await expect(bar).toHaveAttribute('data-collapsed', 'true')
    await expect(bar.getByRole('button', { name: '条件を表示' })).toBeVisible()
    expect(await focusInsideControls(page)).toBe(false)
    if (via === 'クリック') expect(page.url()).toContain('range=6h')
  })
}

test('欄の中のボタンに焦点を置いたまま読み込みが済んだら畳み、焦点を「条件を表示」へ移す', async ({ page }) => {
  await openTimeline(page, 1440, 900)
  const bar = page.getByRole('region', { name: 'タイムラインの条件' })
  await bar.getByRole('button', { name: '条件を表示' }).click()
  const preset = bar.getByRole('button', { name: '直近 6 時間' })
  await preset.click()
  // 確定を押した後、キーボードでプリセットへ戻ってから読み込みが済む場合を、読み込みを遅らせて作る。
  let release!: () => void
  const gate = new Promise<void>((resolve) => { release = resolve })
  await page.unroute('**/api/incident-timeline/view')
  await page.route('**/api/incident-timeline/view', async (route) => {
    await gate
    await route.fulfill({ json: clueView() })
  })
  await bar.getByRole('button', { name: 'この条件で読み込む' }).click()
  await preset.focus()
  release()
  await expect(bar).toHaveAttribute('data-collapsed', 'true')
  await expect(bar.getByRole('button', { name: '条件を表示' })).toBeFocused()
})
