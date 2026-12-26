import { describe, expect, it } from 'vitest'

import { ApiError } from '../../api'
import { alertRulesFileSchema } from '../../api/schemas'
import { describeAlertRulesZodIssues, formatAlertRulesFileParseError, formatAlertRulesImportApiError } from './alertRulesImportErrors'

describe('アラートルールのインポートエラー', () => {
  it.each([
    'unknown event_pattern pattern_ids: future, removed',
    [{ type: 'value_error', loc: ['body', 'rules', 1], msg: 'Value error, unknown event_pattern pattern_ids: future, removed' }],
  ])('HTTP 422 の詳細から未定義の障害パターン ID を取り出す', (detail) => {
    const error = new ApiError('m', 422, null, null, detail)
    expect(formatAlertRulesImportApiError(error)).toBe(
      '未定義の障害パターン ID が指定されています（future, removed）。',
    )
  })
})

describe('通知のまとめ方（grouping）のエラー', () => {
  const ONLY_PATTERN = 'grouping は障害パターン（event_pattern）のルールだけに指定できます。ほかの種類のルールからは grouping を消してください。'

  it('障害パターン以外のルールの grouping を日本語にする（ファイルの検証）', () => {
    expect(describeAlertRulesZodIssues([
      { code: 'custom', message: 'grouping_rule_type', path: ['rules', 0, 'config', 'grouping'], input: 'shared' },
    ] as never)).toBe(ONLY_PATTERN)
  })

  it('障害パターン以外のルールの grouping を日本語にする（HTTP 422）', () => {
    const error = new ApiError('m', 422, null, null, [
      { type: 'value_error', loc: ['body', 'rules', 0], msg: 'Value error, config.grouping is only for event_pattern rules' },
    ])
    expect(formatAlertRulesImportApiError(error)).toBe(ONLY_PATTERN)
  })

  it('ファイルの検証の誤りを日本語にする', () => {
    expect(describeAlertRulesZodIssues([
      { code: 'custom', message: 'grouping', path: ['rules', 0, 'config', 'grouping'], input: 'cluster' },
    ] as never)).toBe('grouping は "host"（ホストごと）か "shared"（まとめて通知）で指定してください。')
  })

  it.each([
    'event_pattern config.grouping must be "host" or "shared"',
    [{ type: 'value_error', loc: ['body', 'rules', 0], msg: 'Value error, event_pattern config.grouping must be "host" or "shared"' }],
  ])('HTTP 422 の詳細を日本語にする', (detail) => {
    const error = new ApiError('m', 422, null, null, detail)
    expect(formatAlertRulesImportApiError(error)).toBe(
      'grouping は "host"（ホストごと）か "shared"（まとめて通知）で指定してください。',
    )
  })
})

describe('状態のアラートのエラー（Issue #576 の PR C1b）', () => {
  // 文は tests/test_entity_state_alert_flow.py で固定している。
  it.each([
    ['entity_state config.conditions must be a non-empty array of strings', 'conditions には、状態と期限（entity_state）の条件の ID を 1 つ以上の配列で指定してください。'],
    ['config.conditions is only for entity_state rules', 'conditions は状態と期限（entity_state）のルールだけに指定できます。ほかの種類のルールからは conditions を消してください。'],
    ['unknown entity_state conditions: license, future', 'このサーバーで使えない条件が指定されています（license, future）。'],
    ['entity_state config.expiry_days must be an integer in 1..3650', 'expiry_days（期限の何日前から知らせるか）は 1〜3650 の整数で指定してください。'],
    ['config.expiry_days is only for entity_state rules', 'expiry_days は状態と期限（entity_state）のルールだけに指定できます。ほかの種類のルールからは expiry_days を消してください。'],
    ['entity_state config.sensor_level must be "red" or "yellow"', 'sensor_level（知らせるセンサーの重さ）は "red"（赤だけ）か "yellow"（黄も）で指定してください。'],
    ['config.sensor_level is only for entity_state rules', 'sensor_level は状態と期限（entity_state）のルールだけに指定できます。ほかの種類のルールからは sensor_level を消してください。'],
    ['entity_state config does not accept: expiry_days', '状態と期限（entity_state）のルールでは使えない設定があります（expiry_days）。'],
  ])('HTTP 422 の詳細を日本語にする: %s', (detail, message) => {
    expect(formatAlertRulesImportApiError(new ApiError('m', 422, null, null, detail))).toBe(message)
  })
})

describe('平常との比較のエラー（Issue #576 の PR D1）', () => {
  // 文は tests/test_baseline_alert_flow.py で固定している。
  it.each([
    ['baseline_unusual config.exclude_event_types must be an array of non-empty strings', 'exclude_event_types（除くイベントの種別）は、空でない文字列の配列で指定してください。'],
    ['baseline_unusual config.exclude_event_types must have at most 200 items of at most 512 characters', 'exclude_event_types（除くイベントの種別）は、200 件まで、1 件 512 文字までで指定してください。'],
    ['config.exclude_event_types is only for baseline_unusual rules', 'exclude_event_types は平常との比較（baseline_unusual）のルールだけに指定できます。ほかの種類のルールからは exclude_event_types を消してください。'],
    ['baseline_unusual config does not accept: threshold', '平常との比較（baseline_unusual）のルールでは使えない設定があります（threshold）。'],
  ])('HTTP 422 の詳細を日本語にする: %s', (detail, message) => {
    expect(formatAlertRulesImportApiError(new ApiError('m', 422, null, null, detail))).toBe(message)
  })
})

describe('アラートの分け方（key_by）のエラー（Issue #576 の PR B2b）', () => {
  // 文は tests/test_event_score_by_entity_flow.py で固定している。
  it.each([
    ['config.key_by is only for event_score rules', 'key_by はイベントスコア（event_score）のルールだけに指定できます。ほかの種類のルールからは key_by を消してください。'],
    ['event_score config.key_by must be "event_type" or "entity"', 'key_by は "event_type"（イベント種別ごと）か "entity"（対象ごと）で指定してください。'],
  ])('HTTP 422 の詳細を日本語にする: %s', (detail, message) => {
    expect(formatAlertRulesImportApiError(new ApiError('m', 422, null, null, detail))).toBe(message)
  })
})

describe('アラートの分け方（key_by）のファイルの検証のエラー（Issue #576 の B3）', () => {
  it.each([
    ['key_by_rule_type', 'key_by はイベントスコア（event_score）のルールだけに指定できます。ほかの種類のルールからは key_by を消してください。'],
    ['key_by', 'key_by は "event_type"（イベント種別ごと）か "entity"（対象ごと）で指定してください。'],
  ])('%s を、HTTP 422 と同じ文にする', (code, message) => {
    expect(describeAlertRulesZodIssues([
      { code: 'custom', message: code, path: ['rules', 0, 'config', 'key_by'], input: 'host' },
    ] as never)).toBe(message)
  })
})

describe('ファイルの検証のエラーに、どのルールかを書く（Issue #576 の B3）', () => {
  const rule = (patch: Record<string, unknown> = {}) => ({
    name: 'First', rule_type: 'event_score', is_enabled: true, alert_level: 'warning', config: { threshold: 60 }, ...patch,
  })
  const message = (...rules: unknown[]) => formatAlertRulesFileParseError(
    alertRulesFileSchema.safeParse({ format: 'vea-alert-rules', version: 1, rules }).error,
  )

  it.each([
    [{ config: { key_by: 'host' } }, '2 件目のルール「Bad」: key_by は "event_type"'],
    [{ config: { conditions: ['time_skew'] } }, '2 件目のルール「Bad」: conditions は状態と期限（entity_state）のルールだけ'],
    [{ rule_type: 'entity_state', config: { conditions: [] } }, '2 件目のルール「Bad」: conditions には、状態と期限（entity_state）の条件の ID を'],
    [{ rule_type: 'entity_state', config: { conditions: ['time_skew', 'future', 'x'] } }, '2 件目のルール「Bad」: このサーバーで使えない条件が指定されています（future, x）。'],
    [{ rule_type: 'entity_state', config: { conditions: ['sensor'], sensor_level: 'green' } }, '2 件目のルール「Bad」: sensor_level（知らせるセンサーの重さ）は'],
    [{ rule_type: 'entity_state', config: { conditions: ['time_skew'], sensor_level: 'red' } }, '2 件目のルール「Bad」: sensor_level は、センサーの条件（sensor）がある'],
    [{ config: { sensor_level: 'red' } }, '2 件目のルール「Bad」: sensor_level は状態と期限（entity_state）のルールだけ'],
    [{ rule_type: 'entity_state', config: { conditions: ['license'], expiry_days: 0 } }, '2 件目のルール「Bad」: expiry_days（期限の何日前から知らせるか）は 1〜3650'],
    [{ rule_type: 'entity_state', config: { conditions: ['time_skew'], expiry_days: 30 } }, '2 件目のルール「Bad」: expiry_days は、証明書かライセンスの期限の条件'],
    [{ config: { expiry_days: 30 } }, '2 件目のルール「Bad」: expiry_days は状態と期限（entity_state）のルールだけ'],
    [{ config: { exclude_event_types: [] } }, '2 件目のルール「Bad」: exclude_event_types は平常との比較（baseline_unusual）のルールだけ'],
    [{ rule_type: 'baseline_unusual', config: { exclude_event_types: Array.from({ length: 201 }, (_, i) => `t${i}`) } }, '2 件目のルール「Bad」: exclude_event_types（除くイベントの種別）は、200 件まで'],
    [{ rule_type: 'baseline_unusual', config: { exclude_event_types: ['x'.repeat(513)] } }, '2 件目のルール「Bad」: exclude_event_types（除くイベントの種別）は、200 件まで'],
    [{ rule_type: 'baseline_unusual', config: { exclude_event_types: 'x' } }, '2 件目のルール「Bad」: exclude_event_types（除くイベントの種別）は'],
    [{ rule_type: 'baseline_unusual', config: { exclude_event_types: [' '] } }, '2 件目のルール「Bad」: exclude_event_types（除くイベントの種別）は'],
    [{ config: { grouping: 'shared' } }, '2 件目のルール「Bad」: grouping は障害パターン'],
    [{ rule_type: 'event_pattern', config: { cooldown_minutes: 0 } }, '2 件目のルール「Bad」: cooldown_minutes は'],
    [{ name: 'First' }, '2 件目のルール「First」: ファイル内で同じルール名'],
    // 形の誤りでは、名前が分からない。
    [{ alert_level: 'info' }, '2 件目のルール: alert_level は'],
  ])('%j', (patch, expected) => {
    expect(message(rule(), rule({ name: 'Bad', ...patch }))).toMatch(new RegExp(`^${expected}`))
  })

  it('ルールの理由でなければ書かない', () => {
    expect(formatAlertRulesFileParseError(alertRulesFileSchema.safeParse({ format: 'x', version: 1, rules: [] }).error))
      .toMatch(/^想定したアラートルールファイルではありません。/)
  })
})

describe('続いた時間の条件のエラー（Issue #576 の A2）', () => {
  it('HTTP 422 の詳細を日本語にする', () => {
    const error = new ApiError('m', 422, null, null, 'metric_threshold config.for_minutes must be an integer in 0..1440')
    expect(formatAlertRulesImportApiError(error)).toBe(
      'for_minutes は 0〜1440 の整数（分）で指定してください（条件を付けないときは項目を消します）。',
    )
  })
})

it('通知先（notify_targets）の誤りを、ファイルの検証と HTTP 422 のどちらでも日本語にする', () => {
  const message = 'notify_targets（通知先）は、"email" か "webhook:名前" の配列（20 件まで）か null で指定してください。'
  expect(describeAlertRulesZodIssues([
    { code: 'invalid_type', expected: 'array', message: 'x', path: ['rules', 0, 'notify_targets'], input: 'email' },
  ] as never)).toBe(message)
  // サーバーの文は tests/test_alert_notify_targets_api.py で固定している。
  const detail = [{
    type: 'value_error', loc: ['body', 'rules', 0, 'notify_targets'],
    msg: 'Value error, notify_targets must contain only "email" or "webhook:<name>"',
  }]
  expect(formatAlertRulesImportApiError(new ApiError('m', 422, null, null, detail))).toBe(message)
})
