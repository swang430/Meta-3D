import test from 'node:test'
import assert from 'node:assert/strict'
import { formatVrtNumber, mockBatchPositions } from '../src/components/VirtualRoadTest/vrtNumber.ts'

test('播放和吞吐读数保留千分位，零、未知和微小值可区分', () => {
  assert.equal(formatVrtNumber(66.59999999999859), '66.6')
  assert.equal(formatVrtNumber(418.85262605922), '418.853')
  assert.equal(formatVrtNumber(0), '0')
  assert.equal(formatVrtNumber(null), '未知')
  assert.equal(formatVrtNumber(undefined, '未测'), '未测')
  assert.equal(formatVrtNumber(NaN), '未知')
  assert.equal(formatVrtNumber(0.000013), '<0.001')
  assert.equal(formatVrtNumber(-0.000013), '>-0.001')
})

test('只按同批次模拟播放记录定位，不拿执行时钟、空值或设备读数补位', () => {
  const batch = { metric: 'playback_position_s', provenance: 'simulated' }
  const values = mockBatchPositions([
    { ...batch, time_s: 0, value: 0 },
    { ...batch, time_s: 1.00002, value: 1.00002 },
    { ...batch, time_s: 1.00003, value: null },
    { ...batch, time_s: 2, value: 2, provenance: 'server_measured' },
    { ...batch, time_s: 3, value: 22, metric: 'dl_throughput_mbps' },
    { ...batch, value: 4 },
  ])
  assert.deepEqual([...values], [[0, 0], [1.00002, 1.00002]])
})
