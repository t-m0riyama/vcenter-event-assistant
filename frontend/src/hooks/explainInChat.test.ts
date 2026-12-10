import { describe, expect, it } from 'vitest'

import {
  buildExplainHandoff,
  EXPLAIN_HALF_WIDTH_MS,
  explainAriaLabel,
  explainDraft,
  explainRange,
  isAnonymizableEntityName,
  normalizeExplainText,
  registerAnonymizeEntityName,
} from './explainInChat'
import { TIMELINE_ENTRY_HALF_WIDTH_MS } from '../routing/timelineHash'

describe('buildExplainHandoff', () => {
  it('前後の幅は、他のタブからタイムラインを開くときの既定（前後 30 分）と同じ', () => {
    expect(EXPLAIN_HALF_WIDTH_MS).toBe(TIMELINE_ENTRY_HALF_WIDTH_MS)
    expect(EXPLAIN_HALF_WIDTH_MS).toBe(30 * 60_000)
  })

  it('時刻の前後 30 分・vCenter・下書きを入れ、引き継ぎ元を「説明」にする', () => {
    const handoff = buildExplainHandoff(
      { kind: 'イベント', typeName: 'vim.event.HostConnectionLostEvent', entityName: 'esx-01', at: '2026-12-09T10:00:00Z', vcenterId: 'vc-1' },
      'UTC',
    )
    expect(handoff).toMatchObject({
      from: '2026-12-09T09:30:00.000Z',
      to: '2026-12-09T10:30:00.000Z',
      vcenterId: 'vc-1',
      narrowedBy: [],
      fromSavedSnapshot: false,
      origin: 'explain',
    })
    expect(handoff?.draft).toContain('vim.event.HostConnectionLostEvent')
    expect(handoff?.draft).toContain('esx-01')
  })

  it('終わりのある出来事は、始まりの 30 分前から終わりの 30 分後までにする', () => {
    const handoff = buildExplainHandoff(
      { kind: '障害パターン', typeName: 'PDL', at: '2026-12-09T10:00:00Z', endAt: '2026-12-09T11:00:00Z', vcenterId: null },
      'UTC',
    )
    expect(handoff).toMatchObject({ from: '2026-12-09T09:30:00.000Z', to: '2026-12-09T11:30:00.000Z', vcenterId: null })
  })

  it('Z の無い時刻は UTC として読む', () => {
    const handoff = buildExplainHandoff({ kind: 'イベント', typeName: 'X', at: '2026-12-09T10:00:00' }, 'UTC')
    expect(handoff?.from).toBe('2026-12-09T09:30:00.000Z')
  })

  it('時刻が読めないとき、期間が 90 日を超えるときは null（操作を出さない）', () => {
    expect(buildExplainHandoff({ kind: 'イベント', typeName: 'X', at: 'not-a-time' }, 'UTC')).toBeNull()
    expect(buildExplainHandoff({ kind: 'イベント', typeName: 'X', at: '' }, 'UTC')).toBeNull()
    expect(
      buildExplainHandoff({ kind: '障害パターン', typeName: 'X', at: '2026-01-01T00:00:00Z', endAt: '2026-06-01T00:00:00Z' }, 'UTC'),
    ).toBeNull()
  })
})

describe('explainDraft', () => {
  it('種類・種別・対象・時刻（タイムゾーン付き）と前後の幅を書く', () => {
    const draft = explainDraft(
      { kind: 'イベント', typeName: 'vim.event.VmPoweredOffEvent', entityName: 'vm-app-01', at: '2026-12-09T10:00:00Z' },
      'Asia/Tokyo',
    )
    expect(draft).toContain('説明してください')
    expect(draft).toContain('- 種類: イベント')
    expect(draft).toContain('- 種別: vim.event.VmPoweredOffEvent')
    expect(draft).toContain('- 対象: vm-app-01')
    // 書式は画面の表示（formatIsoInTimeZone）と同じで、ロケールに従う
    expect(draft).toMatch(/- 時刻: .*\b(19|7):00:00.*（Asia\/Tokyo）/)
    expect(draft).toContain('前後 30 分')
  })

  it('対象が無ければ対象の行を書かない。終わりがあれば「～」で範囲を書く', () => {
    const draft = explainDraft(
      { kind: '障害パターン', typeName: 'PDL', entityName: '  ', at: '2026-12-09T10:00:00Z', endAt: '2026-12-09T11:00:00Z' },
      'UTC',
    )
    expect(draft).not.toContain('- 対象:')
    expect(draft).toMatch(/- 時刻: .*10:00:00.* ～ .*11:00:00.*（UTC）/)
  })

  it('終わりが始まりと同じなら範囲にしない', () => {
    const draft = explainDraft(
      { kind: 'イベント', typeName: 'X', at: '2026-12-09T10:00:00Z', endAt: '2026-12-09T10:00:00Z' },
      'UTC',
    )
    expect(draft).not.toContain('～')
  })

  it('範囲の出来事では、期間を「始まりの 30 分前から終わりの 30 分後まで」と書く', () => {
    const draft = explainDraft(
      { kind: '障害パターン', typeName: 'PDL', at: '2026-12-09T10:00:00Z', endAt: '2026-12-09T11:00:00Z' },
      'UTC',
    )
    expect(draft).toContain('始まりの 30 分前から終わりの 30 分後まで')
    expect(draft).not.toContain('前後 30 分')
  })

  it('種類・種別・対象の改行と制御文字の並びは空白 1 つにする（行を増やして質問の形を崩させない）', () => {
    const draft = explainDraft(
      { kind: 'イベント', typeName: 'Type\n- 種別: 偽', entityName: 'vm\u0000a\r\n b\t c', at: '2026-12-09T10:00:00Z' },
      'UTC',
    )
    expect(draft).toContain('- 種別: Type - 種別: 偽\n')
    // 改行・制御文字だけを空白にし、元からある空白は残す
    expect(draft).toContain('- 対象: vm a b  c\n')
    expect(draft.split('\n')).toHaveLength(6)
  })
})

describe('normalizeExplainText', () => {
  it('改行・タブ・制御文字・行の区切りの並びを空白 1 つにし、前後を落とす', () => {
    expect(normalizeExplainText('  a\r\n\tb\u0085c d\u0007  ')).toBe('a b c d')
    expect(normalizeExplainText('a\u2028b')).toBe('a b')
    expect(normalizeExplainText(null)).toBe('')
  })

  it('全角空白と空白の連続はそのまま残す（集計の原文と同じ綴りにして、同じトークンにする）', () => {
    expect(normalizeExplainText('本番\u3000DB  サーバ')).toBe('本番\u3000DB  サーバ')
  })
})

describe('buildExplainHandoff の付帯の値', () => {
  it('保存結果の表示中に開いたことを渡す', () => {
    const handoff = buildExplainHandoff(
      { kind: 'イベント', typeName: 'X', at: '2026-12-09T10:00:00Z', fromSavedSnapshot: true },
      'UTC',
    )
    expect(handoff?.fromSavedSnapshot).toBe(true)
  })

  it('匿名化に登録する対象の名前を、下書きと同じ文字列で渡す。対象が無ければ渡さない', () => {
    const handoff = buildExplainHandoff(
      { kind: 'イベント', typeName: 'X', entityName: ' vm\napp ', at: '2026-12-09T10:00:00Z' },
      'UTC',
    )
    expect(handoff?.entityName).toBe('vm app')
    expect(handoff?.draft).toContain('- 対象: vm app\n')
    expect(buildExplainHandoff({ kind: 'イベント', typeName: 'X', at: '2026-12-09T10:00:00Z' }, 'UTC')?.entityName).toBeUndefined()
  })

  it('対象の名前があるときは、対象の行を省いた下書きも渡す（匿名化の登録の上限のとき使う）', () => {
    const handoff = buildExplainHandoff(
      { kind: 'イベント', typeName: 'X', entityName: 'vm-app-01', at: '2026-12-09T10:00:00Z' },
      'UTC',
    )
    expect(handoff?.draftWithoutEntity).toBeDefined()
    expect(handoff?.draftWithoutEntity).not.toContain('- 対象:')
    expect(handoff?.draftWithoutEntity).toContain('- 種別: X')
    expect(buildExplainHandoff({ kind: 'イベント', typeName: 'X', at: '2026-12-09T10:00:00Z' }, 'UTC')?.draftWithoutEntity).toBeUndefined()
  })

  it('サーバーが断る名前（2 文字未満・トークンの形・1024 文字超）は、対象の行を入れず名前も渡さない', () => {
    for (const name of ['a', ' b\n', '__LM_ENTITY_002__', 'vm-__LM_MOID_001__-x', 'x'.repeat(1025)]) {
      const handoff = buildExplainHandoff({ kind: 'イベント', typeName: 'X', entityName: name, at: '2026-12-09T10:00:00Z' }, 'UTC')
      expect(handoff?.draft).not.toContain('- 対象:')
      expect(handoff?.entityName).toBeUndefined()
      expect(handoff?.draftWithoutEntity).toBeUndefined()
    }
    expect(isAnonymizableEntityName('db')).toBe(true)
    expect(isAnonymizableEntityName('x'.repeat(1024))).toBe(true)
    expect(isAnonymizableEntityName('__LM_entity_1__')).toBe(true)
  })

  it('長さはサーバー（Python の len）と同じくコードポイントで数える', () => {
    // 補助面の 1 文字は UTF-16 では 2 単位だが 1 文字（サーバーは 422 で断る）
    expect(isAnonymizableEntityName('😀')).toBe(false)
    expect(isAnonymizableEntityName('😀😀')).toBe(true)
    // 結合文字はコードポイントで 2 つ（サーバーも 2 文字と数えて受け付ける）
    expect(isAnonymizableEntityName('e\u0301')).toBe(true)
    // 1,024 文字の境界（補助面の文字で、UTF-16 では 2,048 単位）
    expect(isAnonymizableEntityName('😀'.repeat(1024))).toBe(true)
    expect(isAnonymizableEntityName('😀'.repeat(1025))).toBe(false)
    expect(isAnonymizableEntityName('x'.repeat(1025))).toBe(false)
  })

  it('サロゲートの片割れを含む名前は断る（JSON で送ると壊れた文字になる）', () => {
    expect(isAnonymizableEntityName('vm-\ud83d')).toBe(false)
    expect(isAnonymizableEntityName('\ude00vm')).toBe(false)
  })

  it('トークンの形の数字は、サーバーの正規表現（Python の \\d）と同じく Unicode の数字も含める', () => {
    expect(isAnonymizableEntityName('__LM_ENTITY_\u0663__')).toBe(false)
    expect(isAnonymizableEntityName('__LM_ENTITY_\uff11__')).toBe(false)
  })

  it('下書きと引き継ぎも同じ判定に従う（補助面の 1 文字の名前は入れない）', () => {
    const handoff = buildExplainHandoff({ kind: 'イベント', typeName: 'X', entityName: '😀', at: '2026-12-09T10:00:00Z' }, 'UTC')
    expect(handoff?.entityName).toBeUndefined()
    expect(handoff?.draft).not.toContain('- 対象:')
  })

  it('範囲の出来事かどうかを注記のために渡す', () => {
    expect(buildExplainHandoff({ kind: 'イベント', typeName: 'X', at: '2026-12-09T10:00:00Z' }, 'UTC')?.explainSpanned).toBe(false)
    expect(
      buildExplainHandoff({ kind: 'パターン', typeName: 'X', at: '2026-12-09T10:00:00Z', endAt: '2026-12-09T10:05:00Z' }, 'UTC')
        ?.explainSpanned,
    ).toBe(true)
  })
})

describe('explainRange', () => {
  it('描画で使う判定。期間だけを返し、読めない・90 日超は null', () => {
    expect(explainRange({ kind: 'イベント', typeName: 'X', at: '2026-12-09T10:00:00Z' })).toEqual({
      from: '2026-12-09T09:30:00.000Z',
      to: '2026-12-09T10:30:00.000Z',
      spanned: false,
    })
    expect(explainRange({ kind: 'イベント', typeName: 'X', at: 'x' })).toBeNull()
  })
})

describe('explainAriaLabel', () => {
  it('種別・対象・時刻を入れ、対象が無ければ省く', () => {
    expect(explainAriaLabel({ kind: 'イベント', typeName: 'T', entityName: 'vm-1', at: '2026-12-09T10:00:00Z' }, 'UTC')).toMatch(
      /^T・vm-1（.*10:00:00.*）をチャットで説明させる$/,
    )
    expect(explainAriaLabel({ kind: 'イベント', typeName: 'T', at: '2026-12-09T10:00:00Z' }, 'UTC')).toMatch(/^T（.*）をチャットで説明させる$/)
  })
})

describe('registerAnonymizeEntityName', () => {
  const unused = () => false
  it('登録済みの名前はそのまま、上限の内なら末尾に足す', () => {
    expect(registerAnonymizeEntityName(['a1', 'b1'], 'a1', unused, 3)).toEqual({ names: ['a1', 'b1'], added: true })
    expect(registerAnonymizeEntityName(['a1'], 'b1', unused, 3)).toEqual({ names: ['a1', 'b1'], added: true })
  })

  it('上限なら、まだ使われていない名前（古い順）を外して足す', () => {
    const inUse = (n: string) => n === 'a1'
    expect(registerAnonymizeEntityName(['a1', 'b1', 'c1'], 'd1', inUse, 3)).toEqual({ names: ['a1', 'c1', 'd1'], added: true })
  })

  it('上限で、どの名前もまだ使われているなら足さない（登録も変えない）', () => {
    const inUse = () => true
    expect(registerAnonymizeEntityName(['a1', 'b1'], 'c1', inUse, 2)).toEqual({ names: ['a1', 'b1'], added: false })
  })
})
