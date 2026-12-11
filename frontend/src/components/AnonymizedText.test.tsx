import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { AnonymizedText } from './AnonymizedText'

describe('AnonymizedText', () => {
  it('トークンだけを印で囲み、ほかの文字は HTML として解釈せずそのまま出す', () => {
    const text = 'host __LM_HOST_001__ と __LM_VM_1234__ <b>x</b> __LM_bad_1__'
    const { container } = render(<pre><AnonymizedText text={text} /></pre>)
    expect([...container.querySelectorAll('mark.anonymized-token')].map((m) => m.textContent))
      .toEqual(['__LM_HOST_001__', '__LM_VM_1234__'])
    expect(container.textContent).toBe(text)
    expect(container.querySelector('b')).toBeNull()
  })
})
