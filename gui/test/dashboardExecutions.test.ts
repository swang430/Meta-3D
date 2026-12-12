import assert from 'node:assert/strict'
import test from 'node:test'
import { historyTarget, runLabel, runState, unavailableMessage } from '../src/features/Dashboard/dashboardExecutions.ts'

const id = '1e41686f-096c-4b73-a85b-5a1a134ba876'

test('主控台按完整编号定位；路测不进入常规测试控制', () => {
  assert.deepEqual(historyTarget({ id, mode: null }), { source: 'case', id })
  for (const mode of ['digital_twin', 'conducted', 'ota'] as const) {
    assert.deepEqual(historyTarget({ id, mode }), { source: 'vrt', id, mode })
  }
})

test('模式、执行状态、来源独立；未知绑定不能写成模拟或实测', () => {
  assert.equal(runLabel({ mode: 'digital_twin', provenance: 'software', executed_by: null }), '数字孪生 · 软件仿真')
  assert.equal(runLabel({ mode: 'ota', provenance: 'unknown', executed_by: null }), '辐射测试（OTA） · 来源未知')
  assert.equal(runLabel({ mode: 'conducted', provenance: 'real_binding', executed_by: null }), '传导测试 · 真实设备绑定')
  assert.equal(runLabel({ mode: null, provenance: 'simulated', executed_by: 'commissioning_api' }), '暗室首测 · 含模拟设备')
  assert.equal(runState({ status: 'paused', diagnostic_result: null }), '已暂停')
  assert.equal(runState({ status: 'stopped', diagnostic_result: null }), '已停止')
  assert.equal(runState({ status: 'stopped', diagnostic_result: 'partial' }), '部分完成（已停止）')
  assert.equal(runState({ status: 'invalid', diagnostic_result: null }), '状态未知')
})

test('读取失败不提示空记录或遗失另一类记录', () => {
  assert.equal(unavailableMessage([]), '')
  assert.match(unavailableMessage(['vrt']), /虚拟路测.*列表不完整/)
  assert.match(unavailableMessage(['case']), /常规测试.*列表不完整/)
  assert.match(unavailableMessage(['case', 'vrt']), /常规测试.*虚拟路测/)
})
