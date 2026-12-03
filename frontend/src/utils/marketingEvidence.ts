import type { MarketingStoreEvidence, PublishedBusinessSignal, PublishedMarketingEvidence } from '@/api/merchantAgent'

export async function readPublishedMarketingEvidence(extension: PublishedMarketingEvidence): Promise<MarketingStoreEvidence[]> {
  if (extension.encoding !== 'gzip-base64' || extension.payload.length > 205_000) throw new Error('MARKETING_EVIDENCE_FORMAT')
  const compressed = Uint8Array.from(atob(extension.payload), character => character.charCodeAt(0))
  const stream = new Blob([compressed]).stream().pipeThrough(new DecompressionStream('gzip'))
  const reader = stream.getReader()
  const bytes = new Uint8Array(2_000_000)
  let size = 0
  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      if (size + value.length > bytes.length) throw new Error('MARKETING_EVIDENCE_SIZE')
      bytes.set(value, size)
      size += value.length
    }
  } finally {
    await reader.cancel()
  }
  const decoded = bytes.subarray(0, size)
  const digest = await crypto.subtle.digest('SHA-256', decoded)
  const hash = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('')
  if (hash !== extension.projectionSha256) throw new Error('MARKETING_EVIDENCE_HASH')
  const { stores, businessSignals } = JSON.parse(new TextDecoder().decode(decoded)) as {
    stores: MarketingStoreEvidence[]
    businessSignals?: { contractVersion: string; stores: PublishedBusinessSignal[] }
  }
  if (!Array.isArray(stores)) throw new Error('MARKETING_EVIDENCE_STORES')
  if (businessSignals === undefined) return stores
  if (businessSignals?.contractVersion !== 'business-signal-contract.v1' ||
    !Array.isArray(businessSignals.stores) || businessSignals.stores.length !== stores.length) {
    throw new Error('BUSINESS_SIGNAL_BINDING_MISMATCH')
  }
  return stores.map((row, index) => {
    const signal = businessSignals.stores[index]
    if (signal?.binding?.shopId !== row.shopId || !Array.isArray(signal.signals)) {
      throw new Error('BUSINESS_SIGNAL_BINDING_MISMATCH')
    }
    return { ...row, businessSignal: signal }
  })
}
