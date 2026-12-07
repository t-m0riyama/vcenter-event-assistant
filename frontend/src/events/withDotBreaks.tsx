import { Fragment } from 'react'

/**
 * `vim.event.HostConnectionLostEvent` や `esx01.example.local` のような名前を、点の後で折り返せるようにする（Issue #508・#543）。
 * 文字は変えない（`<wbr>` は文字を足さない）ので、選んで写す・読み上げる内容は元のまま。
 */
export function withDotBreaks(text: string) {
  const parts = text.split('.')
  return parts.map((part, index) => (
    <Fragment key={index}>
      {part}
      {index < parts.length - 1 && (
        <>
          .<wbr />
        </>
      )}
    </Fragment>
  ))
}
