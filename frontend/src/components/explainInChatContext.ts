import { createContext } from 'react'

import type { ChatHandoff } from '../hooks/chatHandoff'

/**
 * チャットのタブを開いて条件を渡す関数（Issue #557）。チャットを使えない利用者（チャットのタブを出さない利用者）には
 * null を渡し、「この出来事を説明させる」を出さない。
 */
export const ExplainInChatContext = createContext<((handoff: ChatHandoff) => void) | null>(null)
