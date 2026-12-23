import type { IncidentLlmText } from '../../api/schemas/incidentLlmTexts'
import type { LlmSectionKey } from '../timeline/LlmResult'

/** 区画の文を、要約欄や経過に入れる文字にする。根拠は入れない（どの文から写したかは、サーバーが監査に残す）。 */
export function llmSectionText(text: IncidentLlmText, key: LlmSectionKey, label: string): string {
  return [label, ...text.body[key].map((sentence, index) => `${key === 'suspects' ? `${index + 1}.` : '-'} ${sentence.text}`)].join('\n')
}

/** 書きかけの文の末尾に、空の行をはさんで足す（書きかけの文は消さない）。 */
export const appendText = (current: string, added: string) => current.trim() === '' ? added : `${current.trimEnd()}\n\n${added}`
