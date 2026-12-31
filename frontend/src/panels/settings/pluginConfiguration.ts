export type ConfigurationSchema = {
  type: string; title?: string; description?: string; default?: unknown; enum?: unknown[]
  properties?: Record<string, ConfigurationSchema>; items?: ConfigurationSchema
  minimum?: number; maximum?: number; minLength?: number; maxLength?: number; maxItems?: number
  minItems?: number; required?: string[]
  'x-vea-widget'?: string; 'x-vea-generated-id'?: boolean; 'x-vea-vcenter-field'?: string; 'x-vea-host-field'?: string
}

/** 既定値を宣言していない任意の真偽の項目。選んでいなければ値に書かない（項目を知らない前の版が、書いた値を誤りにするため）。 */
export function isOmittedWhenFalse(parent: ConfigurationSchema, key: string): boolean {
  const child = parent.properties?.[key]
  return child?.type === 'boolean' && child.default === undefined && !parent.required?.includes(key)
}

export function initialValue(schema: ConfigurationSchema): unknown {
  if (schema['x-vea-generated-id']) return typeof crypto.randomUUID === 'function' ? crypto.randomUUID() : Array.from(crypto.getRandomValues(new Uint8Array(16)), n => n.toString(16).padStart(2, '0')).join('')
  if (schema.default !== undefined) return schema.default
  if (schema.type === 'object') return Object.fromEntries(Object.entries(schema.properties ?? {}).filter(([k]) => !isOmittedWhenFalse(schema, k)).map(([k, s]) => [k, initialValue(s)]))
  if (schema.type === 'array') return []
  if (schema.type === 'boolean') return false
  if (schema.type === 'number' || schema.type === 'integer') return schema.minimum ?? 0
  return ''
}
