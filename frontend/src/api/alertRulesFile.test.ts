import { describe, expect, it } from 'vitest'
import {
  alertRuleRowSchema,
  alertRulesFileSchema,
  buildAlertRulesExportPayload,
} from './schemas'

describe('alertRulesFileSchema', () => {
  it('accepts valid export shape', () => {
    const raw = {
      format: 'vea-alert-rules',
      version: 1,
      exportedAt: '2026-05-06T00:00:00.000Z',
      rules: [
        {
          name: 'High CPU',
          rule_type: 'metric_threshold',
          is_enabled: true,
          alert_level: 'warning',
          config: { metric_key: 'cpu.usage.average', threshold: 90 },
        },
      ],
    }
    expect(alertRulesFileSchema.parse(raw).rules[0].name).toBe('High CPU')
  })

  it('rejects duplicate name in rules', () => {
    const raw = {
      format: 'vea-alert-rules',
      version: 1,
      rules: [
        {
          name: 'Dup Rule',
          rule_type: 'event_score',
          is_enabled: true,
          alert_level: 'warning',
          config: { threshold: 10, cooldown_minutes: 10 },
        },
        {
          name: 'Dup Rule',
          rule_type: 'metric_threshold',
          is_enabled: false,
          alert_level: 'error',
          config: { metric_key: 'mem.usage.average', threshold: 95 },
        },
      ],
    }
    expect(() => alertRulesFileSchema.parse(raw)).toThrow()
  })
})

describe('buildAlertRulesExportPayload', () => {
  it('builds validated file payload', () => {
    const payload = buildAlertRulesExportPayload([
      {
        id: 1,
        name: 'Score Alert',
        rule_type: 'event_score',
        is_enabled: true,
        alert_level: 'critical',
        config: { threshold: 70, cooldown_minutes: 5 },
        created_at: '2026-05-06T00:00:00Z',
        revision: '81d535f3-9d2b-4050-a276-284566833a48',
      },
    ])
    expect(payload.format).toBe('vea-alert-rules')
    expect(payload.rules).toEqual([
      {
        name: 'Score Alert',
        rule_type: 'event_score',
        is_enabled: true,
        alert_level: 'critical',
        config: { threshold: 70, cooldown_minutes: 5 },
      },
    ])
  })
})

it('障害パターンの設定を読み込み、パターン ID と再通知間隔の型を検証する', () => {
  const rule = {
    name: 'APD', rule_type: 'event_pattern', is_enabled: true, alert_level: 'error',
    config: { pattern_ids: ['apd-timeout'], cooldown_minutes: 10 },
  }
  const file = (config: unknown) => ({
    format: 'vea-alert-rules', version: 1, rules: [{ ...rule, config }],
  })
  expect(alertRulesFileSchema.parse(file(rule.config)).rules[0]).toEqual(rule)
  expect(alertRulesFileSchema.safeParse(file({ pattern_ids: 'apd-timeout' })).success).toBe(false)
  expect(alertRulesFileSchema.safeParse(file({ cooldown_minutes: 0 })).success).toBe(false)
})

it('インポートする障害パターン ID を初出順でまとめる', () => {
  const result = alertRulesFileSchema.parse({
    format: 'vea-alert-rules',
    version: 1,
    rules: [{
      name: '複数の障害パターン', rule_type: 'event_pattern', is_enabled: true, alert_level: 'error',
      config: { pattern_ids: ['ha-failover', 'apd-timeout', 'ha-failover'], cooldown_minutes: 10 },
    }],
  })
  expect(result.rules[0].config).toEqual({ pattern_ids: ['ha-failover', 'apd-timeout'], cooldown_minutes: 10 })
})

it('障害パターンの通知のまとめ方（grouping）を往復させ、知らない値は読み込まない', () => {
  const rule = {
    name: 'PDL', rule_type: 'event_pattern', is_enabled: true, alert_level: 'critical',
    config: { pattern_ids: ['pdl'], cooldown_minutes: 10, grouping: 'shared' },
  }
  const file = (config: unknown, ruleType = 'event_pattern') => ({
    format: 'vea-alert-rules', version: 1, rules: [{ ...rule, rule_type: ruleType, config }],
  })
  const exported = buildAlertRulesExportPayload([
    { ...rule, rule_type: 'event_pattern', alert_level: 'critical', id: 1, created_at: '2026-12-09T00:00:00Z',
      revision: '81d535f3-9d2b-4050-a276-284566833a48' },
  ])
  expect(exported.rules[0].config).toEqual(rule.config)
  expect(alertRulesFileSchema.parse(JSON.parse(JSON.stringify(exported))).rules[0]).toEqual(rule)
  // grouping の無いファイル（前の版のエクスポート）は、そのまま（勝手に足さない）。
  expect(alertRulesFileSchema.parse(file({ pattern_ids: ['pdl'] })).rules[0].config).toEqual({ pattern_ids: ['pdl'] })
  expect(alertRulesFileSchema.parse(file({ grouping: 'host' })).rules[0].config).toEqual({ grouping: 'host' })
  for (const grouping of ['cluster', 'SHARED', '', null, 1, ['shared']]) {
    const result = alertRulesFileSchema.safeParse(file({ grouping }))
    expect(result.success, String(grouping)).toBe(false)
    expect(result.error?.issues[0].path).toEqual(['rules', 0, 'config', 'grouping'])
  }
})

it('障害パターン以外のルールに付けた grouping は読み込まない（サーバーと同じく 422 の前に止める）', () => {
  for (const [ruleType, config] of [
    ['metric_threshold', { metric_key: 'x', threshold: 80, grouping: 'shared' }],
    ['event_score', { threshold: 60, grouping: 'host' }],
  ] as const) {
    const result = alertRulesFileSchema.safeParse({
      format: 'vea-alert-rules', version: 1,
      rules: [{ name: 'Other', rule_type: ruleType, is_enabled: true, alert_level: 'warning', config }],
    })
    expect(result.success, ruleType).toBe(false)
    expect(result.error?.issues[0].message).toBe('grouping_rule_type')
    expect(result.error?.issues[0].path).toEqual(['rules', 0, 'config', 'grouping'])
  }
})

describe('続いた時間の条件（Issue #576 の A2）', () => {
  const row = (config: Record<string, unknown>) => ({
    id: 1, name: 'CPU', rule_type: 'metric_threshold' as const, is_enabled: true, alert_level: 'warning' as const,
    config: { metric_key: 'host.cpu.usage_pct', threshold: 90, ...config },
    created_at: '2026-12-23T00:00:00Z', revision: '81d535f3-9d2b-4050-a276-284566833a48',
  })

  it('書き出しと読み込みで落とさない', () => {
    const payload = buildAlertRulesExportPayload([row({ for_minutes: 10, resolve_minutes: 5 })])
    const file = alertRulesFileSchema.parse(JSON.parse(JSON.stringify(payload)))
    expect(file.rules[0].config).toMatchObject({ for_minutes: 10, resolve_minutes: 5 })
  })

  it('前の版の使えない値が残ったルールがあっても、全体を書き出せる', () => {
    expect(buildAlertRulesExportPayload([row({ for_minutes: '10' })]).rules[0].config.for_minutes).toBe('10')
  })
})

describe('アラートの分け方（key_by。Issue #576 の B3）', () => {
  const entry = (config: Record<string, unknown>, rule_type = 'event_score') => ({
    name: 'Score', rule_type, is_enabled: true, alert_level: 'warning', config: { threshold: 60, ...config },
  })
  const file = (...rules: unknown[]) => ({ format: 'vea-alert-rules', version: 1, rules })
  const row = (config: Record<string, unknown>) => ({
    id: 1, name: 'Score', rule_type: 'event_score' as const, is_enabled: true, alert_level: 'warning' as const,
    config: { threshold: 60, ...config },
    created_at: '2026-12-24T00:00:00Z', revision: '81d535f3-9d2b-4050-a276-284566833a48',
  })

  it.each([{ key_by: 'entity' }, { key_by: 'event_type' }, {}])('%j を往復させ、勝手に足さない', (config) => {
    const payload = JSON.parse(JSON.stringify(buildAlertRulesExportPayload([row(config)])))
    expect(alertRulesFileSchema.parse(payload).rules[0].config).toEqual({ threshold: 60, ...config })
  })

  it.each(['host', 'ENTITY', '', null, 1, ['entity']])('使えない値 %j は読み込まない', (key_by) => {
    const result = alertRulesFileSchema.safeParse(file(entry({}), { ...entry({ key_by }), name: 'Other' }))
    expect(result.error?.issues).toMatchObject([{ message: 'key_by', path: ['rules', 1, 'config', 'key_by'] }])
  })

  it.each(['metric_threshold', 'event_pattern'])('%s に付けた key_by は、値が使えても読み込まない', (rule_type) => {
    const result = alertRulesFileSchema.safeParse(file(entry({ key_by: 'entity' }, rule_type)))
    expect(result.error?.issues).toMatchObject([{ message: 'key_by_rule_type', path: ['rules', 0, 'config', 'key_by'] }])
  })

  it('前の版の使えない値が残ったルールがあっても、全体を書き出せる', () => {
    expect(buildAlertRulesExportPayload([row({ key_by: 'host' })]).rules[0].config.key_by).toBe('host')
  })
})

describe('状態の条件（conditions。Issue #576 の PR C1b）', () => {
  const entry = (config: Record<string, unknown>, rule_type = 'entity_state') => ({
    name: 'State', rule_type, is_enabled: true, alert_level: 'warning', config,
  })
  const file = (...rules: unknown[]) => ({ format: 'vea-alert-rules', version: 1, rules })
  const row = (config: Record<string, unknown>) => ({
    id: 1, name: 'State', rule_type: 'entity_state' as const, is_enabled: true, alert_level: 'warning' as const, config,
    created_at: '2026-12-24T00:00:00Z', revision: '81d535f3-9d2b-4050-a276-284566833a48',
  })

  it('全部の条件を往復させる', () => {
    const config = { conditions: ['time_skew', 'ntp_no_servers', 'ntp_not_running', 'mount_inaccessible'] }
    const payload = JSON.parse(JSON.stringify(buildAlertRulesExportPayload([row(config)])))
    expect(alertRulesFileSchema.parse(payload).rules[0].config).toEqual(config)
  })

  it.each([{}, { expiry_days: 1 }, { expiry_days: 3650 }])('期限の条件と日数を往復させる: %j', (days) => {
    const config = { conditions: ['host_certificate', 'vcenter_certificate', 'license'], ...days }
    const payload = JSON.parse(JSON.stringify(buildAlertRulesExportPayload([row(config)])))
    expect(alertRulesFileSchema.parse(payload).rules[0].config).toEqual(config)
  })

  it.each([{}, { sensor_level: 'red' }, { sensor_level: 'yellow' }])('センサーの条件と重さを往復させる: %j', (level) => {
    const config = { conditions: ['sensor'], ...level }
    const payload = JSON.parse(JSON.stringify(buildAlertRulesExportPayload([row(config)])))
    expect(alertRulesFileSchema.parse(payload).rules[0].config).toEqual(config)
  })

  it.each(['green', 'Red', '', 1, null, ['red']])('使えない重さ %j は読み込まない', (sensor_level) => {
    const result = alertRulesFileSchema.safeParse(file(entry({ conditions: ['sensor'], sensor_level })))
    expect(result.error?.issues).toMatchObject([{ message: 'sensor_level', path: ['rules', 0, 'config', 'sensor_level'] }])
  })

  it.each([0, 3651, 1.5, '30', true, null])('使えない日数 %j は読み込まない', (expiry_days) => {
    const result = alertRulesFileSchema.safeParse(file(entry({ conditions: ['license'], expiry_days })))
    expect(result.error?.issues).toMatchObject([{ message: 'expiry_days', path: ['rules', 0, 'config', 'expiry_days'] }])
  })

  it.each([{}, { conditions: null }, { conditions: [] }, { conditions: 'time_skew' }, { conditions: ['time_skew', 1] }])(
    '使えない値 %j は読み込まない', (config) => {
      const result = alertRulesFileSchema.safeParse(file(entry({ conditions: ['time_skew'] }), { ...entry(config), name: 'Other' }))
      expect(result.error?.issues).toMatchObject([{ message: 'conditions', path: ['rules', 1, 'config', 'conditions'] }])
    },
  )

  it('使えない ID は、重ねずに全部を挙げる', () => {
    const result = alertRulesFileSchema.safeParse(file(entry({ conditions: ['future', 'time_skew', 'x', 'future'] })))
    expect(result.error?.issues).toMatchObject([
      { message: 'conditions_unknown', path: ['rules', 0, 'config', 'conditions'], params: { unknown: 'future, x' } },
    ])
  })

  it.each(['metric_threshold', 'event_score', 'event_pattern'])('%s に残った conditions は、値が使えても読み込まない', (rule_type) => {
    const result = alertRulesFileSchema.safeParse(file(entry({ conditions: ['time_skew'] }, rule_type)))
    expect(result.error?.issues).toMatchObject([{ message: 'conditions_rule_type', path: ['rules', 0, 'config', 'conditions'] }])
  })

  it('使えない値が残ったルールがあっても、全体を書き出せる', () => {
    expect(buildAlertRulesExportPayload([row({ conditions: [] })]).rules[0].config.conditions).toEqual([])
    expect(buildAlertRulesExportPayload([row({ conditions: ['x'] })]).rules[0].config.conditions).toEqual(['x'])
  })
})

it('通知先（notify_targets）を往復させ、欄の無い応答とファイルも読む', () => {
  const row = {
    id: 1, name: 'R', rule_type: 'event_score', is_enabled: true, alert_level: 'warning', config: { threshold: 60 },
    created_at: '2026-12-26T00:00:00Z', revision: '81d535f3-9d2b-4050-a276-284566833a48',
  }
  const roundTrip = (extra: object) => {
    const exported = buildAlertRulesExportPayload([alertRuleRowSchema.parse({ ...row, ...extra })])
    return alertRulesFileSchema.parse(JSON.parse(JSON.stringify(exported))).rules[0]
  }
  for (const targets of [['email', 'webhook:ops'], [], null]) {
    expect(roundTrip({ notify_targets: targets }).notify_targets).toEqual(targets)
  }
  // 欄が無ければ、足さずに送る（サーバーは今の値を保つ）。
  expect('notify_targets' in JSON.parse(JSON.stringify(roundTrip({})))).toBe(false)
  const bad = alertRulesFileSchema.safeParse({
    format: 'vea-alert-rules', version: 1, rules: [{ ...row, notify_targets: 'email' }],
  })
  expect(bad.error?.issues[0].path).toEqual(['rules', 0, 'notify_targets'])
})
