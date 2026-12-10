import { useEffect, useLayoutEffect, useRef } from 'react'

import { useListLoad, type ListLoadCallbacks, type ListQuery } from '../../hooks/useListLoad'

/**
 * 対象の詳細画面の区画の取得（``useListLoad``）に、パネルが期間を決め直したとき（``refreshRevision``）の読み直しを足す。
 *
 * - ``refreshRevision`` が変わったら、表示を残したまま取り直す（``force`` が真なら、前の期間の進行中の取得に合流しない）。
 * - 同じ描画で条件の鍵も変わったとき（隠れていた詳細画面に戻った、対象やページが変わった）は、``useListLoad`` が
 *   鍵の変化で新しい期間を 1 回読むので、重ねて読まない（戻ったときに区画ごと・指標ごとに要求が 2 本出ていた）。
 *
 * 期間は ``query.fetch`` が呼ばれた描画の値を読む（``useListLoad`` は ``load`` の時点の条件を使う）。
 */
export function useEntitySectionLoad<T>(
  query: ListQuery<T>,
  callbacks: ListLoadCallbacks<T>,
  { refreshRevision, force = true }: { refreshRevision: number; force?: boolean },
) {
  const list = useListLoad(query, callbacks)
  const listRef = useRef(list)
  useLayoutEffect(() => {
    listRef.current = list
  })
  const queryKey = query === null || 'invalid' in query ? null : query.key
  const seen = useRef({ revision: refreshRevision, key: queryKey })
  useEffect(() => {
    const previous = seen.current
    seen.current = { revision: refreshRevision, key: queryKey }
    if (previous.revision === refreshRevision || queryKey === null) return
    if (previous.key !== queryKey) return
    void listRef.current.load({ background: true, force })
  }, [refreshRevision, queryKey, force])
  return list
}
