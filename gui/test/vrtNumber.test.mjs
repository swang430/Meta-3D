import test from 'node:test'
import assert from 'node:assert/strict'
import { formatVrtNumber, mockBatchPositions } from '../src/components/VirtualRoadTest/vrtNumber.ts'
import { roadReportContent } from '../src/components/VirtualRoadTest/roadReportContent.ts'

test('归档详情使用路测实际耗时和模式，保留原始终态和播放依据，不改变普通报告', () => {
  const data = { mode: 'digital_twin', duration_s: 0.0666, status: 'completed',
    twin_playback: { finish_reason: 'manual', playback_s: 66.6, wall_time_s: 0.0666 } }
  const report = roadReportContent(data)
  assert.equal(report.execution.mode, data.mode)
  assert.equal(report.execution.duration_s, 0.0666)
  assert.equal(report.source, 'road_test')
  assert.equal(report.twin_playback.finish_reason, 'manual')
  assert.equal(roadReportContent({ ...data, duration_s: 0 }).execution.duration_s, 0)
  assert.equal(roadReportContent(report), report)
  const normal = { source: 'test_plan', execution: { status: 'failed' } }
  assert.equal(roadReportContent(normal), normal)
})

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
