import { useId, type ComponentProps } from 'react'

export function ButtonWithDisabledReason({ reason, disabled, 'aria-describedby': describedBy, ...buttonProps }: ComponentProps<'button'> & {
  reason?: string
}) {
  const reasonId = useId()
  const button = (
    <button
      {...buttonProps}
      disabled={disabled || Boolean(reason)}
      aria-describedby={reason ? [describedBy, reasonId].filter(Boolean).join(' ') : describedBy}
    />
  )
  return reason ? (
    <span className="disabled-action">
      {button}
      <span className="hint" id={reasonId}>{reason}</span>
    </span>
  ) : button
}
