import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

import type { MainTabId } from '../components/main-tab-icons'
import { MAIN_TAB_IDS, SETTINGS_SUB_TAB_IDS } from '../routing/appHashRouting'
import {
  MAIN_TAB_HELP,
  SETTINGS_SUB_TAB_HELP,
  resolveTabHelp,
} from './tabHelpContent'

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../..')

function tabHelpMarker(markerId: string): string {
  return `<!-- vea-tab-help: ${markerId} -->`
}

function assertGuideDoc(entry: { userGuideDoc?: string; markerId?: string }, label: string) {
  if (!entry.userGuideDoc) {
    return
  }
  const docPath = path.join(REPO_ROOT, entry.userGuideDoc)
  expect(fs.existsSync(docPath), `${label}: missing ${entry.userGuideDoc}`).toBe(true)
  if (!entry.markerId) {
    return
  }
  const content = fs.readFileSync(docPath, 'utf8')
  expect(content, `${label}: marker ${entry.markerId}`).toContain(tabHelpMarker(entry.markerId))
}

describe('tabHelpContent', () => {
  it('covers every main tab id', () => {
    for (const tabId of MAIN_TAB_IDS) {
      expect(MAIN_TAB_HELP[tabId as MainTabId]).toBeDefined()
    }
  })

  it('main tab entries reference existing docs with markers when configured', () => {
    for (const [tabId, entry] of Object.entries(MAIN_TAB_HELP)) {
      assertGuideDoc(entry, `main:${tabId}`)
    }
  })

  it('settings sub tab entries reference existing docs with markers when configured', () => {
    for (const [subId, entry] of Object.entries(SETTINGS_SUB_TAB_HELP)) {
      assertGuideDoc(entry, `settings:${subId}`)
    }
  })

  it('resolveTabHelp prefers settings sub tab help on settings tab', () => {
    const entry = resolveTabHelp('settings', 'score_rules')
    expect(entry.userGuideDoc).toBe('docs/userguide/score-rules.md')
    expect(entry.markerId).toBe('score_rules')
  })

  it('every settings sub tab id has help or falls back to settings main help', () => {
    for (const subId of SETTINGS_SUB_TAB_IDS) {
      const entry = resolveTabHelp('settings', subId)
      expect(entry.summary.length).toBeGreaterThan(0)
    }
  })

  it('診断のヘルプでアカウントの強い権限と用途の分離、コマンドの注意を説明する', () => {
    const { summary } = resolveTabHelp('settings', 'diagnostics')
    expect(summary).toContain('診断用のアカウントは強い権限を持ちます。')
    expect(summary).toContain('ログ収集とは別のアカウントと鍵を使用してください。')
    expect(summary).toContain('追加のコマンドが読み取り専用かどうかは本体では確かめません。')
  })

  it('対象の詳細のヘルプで、データストアの遅延の読み方と、記録が無いことの意味を説明する（Issue #563）', () => {
    const entry = Object.values(MAIN_TAB_HELP).find(({ summary }) => summary.startsWith('【対象の詳細】'))!
    expect(entry.summary).toContain('1 回の収集で読んだ時間（既定 5 分）の中の、そのデータストアを使う全ホストの最大値で、平均ではありません。')
    expect(entry.summary).toContain('記録が無くても、遅延が無いとは限りません')
    expect(MAIN_TAB_HELP.metrics.summary).toContain('グラフではデータストアを 1 つに絞れません。')
  })

  it('アラート設定のヘルプで障害パターンのルールと通知のまとめ方を説明する', () => {
    const { summary } = resolveTabHelp('settings', 'alerts')
    expect(summary).toContain('障害パターン')
    expect(summary).toContain('通知のまとめ方')
    expect(summary).toContain('通知するかどうかと時期は変わりません')
  })

  it('アラート設定のヘルプでアラートの分け方を説明する（Issue #576）', () => {
    const { summary } = resolveTabHelp('settings', 'alerts')
    expect(summary).toContain('アラートの分け方')
    expect(summary).toContain('通知を出さずに自動で解消します')
    expect(summary).toContain('10 分に 20 件まで')
    expect(summary).toContain('もう一度通知が出ることがあります')
  })

  it('アラート設定のヘルプで発火の時点の材料の保存を説明する（Issue #577）', () => {
    const { summary } = resolveTabHelp('settings', 'alerts')
    expect(summary).toContain('「発火の時点の材料を保存する」')
    expect(summary).toContain('既定はオフ')
    expect(summary).toContain('チャット（LLM）には渡しません')
    expect(summary).toContain('ALERT_EVIDENCE_MAX_PER_DAY=0')
  })

  it('タイムラインのヘルプで障害パターンの過去の回数を説明する（Issue #574）', () => {
    const { summary } = MAIN_TAB_HELP.timeline
    expect(summary).toContain('過去の回数')
    expect(summary).toContain('記録していないときは理由を出し')
    expect(summary).toContain('2 台以上のまとまりとして記録された回数')
  })

  it('対象の詳細のヘルプで、VM の値の既定の範囲と、常に記録する設定を説明する（Issue #563）', () => {
    const { summary } = MAIN_TAB_HELP.entity
    expect(summary).toContain('VM の値は、既定では、負荷の高いホストの上位の VM だけです。')
    expect(summary).toContain('vm_metrics_enabled')
    expect(summary).toContain('実機では未確認です。ユーザーガイド「プラグインの使い方」の 6.3')
  })

  it('timeline help mentions metric breach intervals and error logs', () => {
    const { summary } = MAIN_TAB_HELP.timeline
    expect(summary).toContain('メトリクス')
    expect(summary).toContain('しきい値')
    expect(summary).toContain('ログ')
    expect(summary).toContain('省')
  })

  it('timeline help covers the redesigned screen (selection rule, snapshots, chat handoff)', () => {
    const { summary } = MAIN_TAB_HELP.timeline
    for (const word of ['起点付近へ移動', '件数の推移', '対象を絞って開いたときは影響範囲と変更が先に並びます', '自動で見つけた手掛かり', '最初の兆候', '構成変更', '最小スコア', 'イベント種別ガイド', 'ユーザーガイド', '調査の保存と共有', 'スナップショット', '保持期間', 'この範囲をチャットで分析', '現在のデータで集計']) {
      expect(summary, word).toContain(word)
    }
  })

  it('timeline help explains the compact navigation, next action and horizontal chart', () => {
    expect(MAIN_TAB_HELP.timeline.summary).toContain('現在の段から移動先を選び、「次にすること」で案内の全文を開けます。')
    expect(MAIN_TAB_HELP.timeline.summary).toContain('グラフと帯を横へスクロールできます。')
  })

  it('イベント・ログ・グラフ・チャットのヘルプで「タイムラインの条件を使う」を説明する（Issue #549）', () => {
    for (const id of ['events', 'logs', 'metrics', 'chat'] as const) {
      const { summary } = MAIN_TAB_HELP[id]
      expect(summary, id).toContain('「タイムラインの条件を使う」')
      expect(summary, id).toContain('押さない限り')
    }
    expect(MAIN_TAB_HELP.chat.summary).toContain('送信はしません')
  })

  it('summary, events and alerts help point to the timeline link', () => {
    for (const id of ['summary', 'events', 'alerts'] as const) {
      expect(MAIN_TAB_HELP[id].summary, id).toContain('「タイムライン」')
    }
  })
})
