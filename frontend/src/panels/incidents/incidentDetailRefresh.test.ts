import { describe, expect, it } from 'vitest'

import { INCIDENT_DETAIL, INCIDENT_LOG_LINKS } from '../../test/incidentFixtures'
import { keepEditedFields } from './incidentDetailRefresh'

describe('keepEditedFields', () => {
  it('編集の下書きがあっても、紐付けたログは読み直した最新にする（Issue #548）', () => {
    const fresh = { ...INCIDENT_DETAIL, title: 'ほかの人が変えた件名', revision: '44444444-4444-4444-8444-444444444444', logs: INCIDENT_LOG_LINKS }
    const kept = keepEditedFields(INCIDENT_DETAIL, fresh)
    expect(kept.logs).toEqual(INCIDENT_LOG_LINKS)
    expect(kept.title).toBe(INCIDENT_DETAIL.title)
    expect(kept.revision).toBe(INCIDENT_DETAIL.revision)
  })
})
