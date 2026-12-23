/** 入力欄の残りの字数。上限を超えたら、切らずに削るよう案内する（計画書 5.5）。 */
export function TextLengthHint({ id, length, max }: { id: string; length: number; max: number }) {
  return length > max
    ? <p id={id} className="incident-diagnostic-field-error">上限（{max.toLocaleString()} 字）を {(length - max).toLocaleString()} 字超えているため、保存できません。文を削ってください（自動では切りません）。</p>
    : <p id={id} className="hint">残り {(max - length).toLocaleString()} 字</p>
}
