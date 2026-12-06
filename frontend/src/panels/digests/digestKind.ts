export type DigestKindFilter = 'all' | 'daily' | 'weekly' | 'monthly'

export const DIGEST_KIND_FILTERS: readonly DigestKindFilter[] = ['all', 'daily', 'weekly', 'monthly']

/** 種別のボタンの表記（API の値は英語のまま） */
export const DIGEST_KIND_FILTER_LABELS: Record<DigestKindFilter, string> = {
  all: 'すべて',
  daily: '日次',
  weekly: '週次',
  monthly: '月次',
}

/** 一覧の行の種別。知らない種別はサーバーの値のまま出す */
export function digestKindLabel(kind: string): string {
  return kind !== 'all' && Object.hasOwn(DIGEST_KIND_FILTER_LABELS, kind)
    ? DIGEST_KIND_FILTER_LABELS[kind as DigestKindFilter]
    : kind
}
