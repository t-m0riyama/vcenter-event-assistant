import { useId, type ComponentProps } from 'react'

export function ButtonWithDisabledReason({ reason, sharedReasonId, disabled, 'aria-describedby': describedBy, ...buttonProps }: ComponentProps<'button'> & {
  reason?: string
  sharedReasonId?: string
}) {
  const localReasonId = useId()
  const reasonId = reason ? localReasonId : sharedReasonId
  const button = (
    <button
      {...buttonProps}
      disabled={disabled || Boolean(reasonId)}
      aria-describedby={reasonId ? [describedBy, reasonId].filter(Boolean).join(' ') : describedBy}
    />
  )
  return reasonId ? (
    <span className="disabled-action">
      {button}
      {reason && <span className="hint" id={localReasonId}>{reason}</span>}
    </span>
  ) : button
}
