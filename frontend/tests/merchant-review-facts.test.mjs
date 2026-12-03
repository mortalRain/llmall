import assert from 'node:assert/strict'
import test from 'node:test'
import { reviewFacts } from '../src/utils/merchantReviewFacts.ts'

test('uses published payments and percentage-point change', () => {
  const record = {businessSignal:{comparisons:{paymentConversionBps:[8571,5142]}}}
  const [fact] = reviewFacts(record,'PAYMENT_CONVERSION_DECLINE')
  assert.deepEqual([fact.previous,fact.current,fact.change],['85.71%','51.42%','-34.29 个百分点'])
})

test('keeps historical cohort separate and preserves zero and missing facts', () => {
  const record = {businessSignal:{cohort:{proof:{knownOldCustomerCount:15,
    windows:{previous:{activeOldCustomers:15,repeatOldCustomers:15},
      current:{activeOldCustomers:3,repeatOldCustomers:0}}}}},wp10Metrics:{periods:{
        previous:{repeatPurchaseRate:{value:{basisPointsFloor:10000}}},
        current:{repeatPurchaseRate:{value:{basisPointsFloor:0}}},
    }}}
  const facts=reviewFacts(record,'OLD_CUSTOMER_REPEAT_DECLINE')
  assert.deepEqual(facts.map(f=>f.current),['15','3','0','0.00%'])
  const [missing]=reviewFacts({},'INSUFFICIENT_EVIDENCE')
  assert.deepEqual([missing.current,missing.change],['—','—'])
})
