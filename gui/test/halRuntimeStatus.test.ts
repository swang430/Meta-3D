import assert from 'node:assert/strict'
import test from 'node:test'
import { halRuntimeView } from '../src/halRuntimeStatus.ts'
import type { HALModeStatus } from '../src/types/api.ts'

const mixed: HALModeStatus = {
  mode: 'mock', runtime_state: 'ready', driver_count: 2,
  active_drivers: ['channelEmulator', 'baseStation'], readiness_generated_at_iso: '2026-12-12T12:00:00',
  driver_modes: { channelEmulator: 'mock', baseStation: 'real', vna: 'unloaded' },
}

test('全局模拟下有真机覆盖时仍显示混合及缺项', () => {
  const view = halRuntimeView(mixed)
  assert.equal(view.summary, '混合驱动')
  assert.equal(view.defaultLabel, '模拟')
  assert.equal(view.rows.baseStation, '真机驱动')
  assert.equal(view.rows.vna, '未加载')
})

test('已卸载类别及不同批次的检查不能沿用旧通过', () => {
  const check = {
    generated_at_iso: '2026-12-12T12:00:00',
    drivers: ['channelEmulator', 'baseStation', 'vna'].map(category => ({
      category, model: '仪表', endpoint: '', status: 'ok' as const, detail: '',
    })),
  }
  assert.deepEqual(halRuntimeView(mixed, false, check).checks, { channelEmulator: 'ok', baseStation: 'ok' })
  assert.deepEqual(halRuntimeView(mixed, false, { ...check, generated_at_iso: '2026-12-12T11:59:59' }).checks, {})
  assert.deepEqual(halRuntimeView(mixed, true, check).checks, {})
  for (const status of ['fail', 'skipped'] as const) {
    const failed = { ...check, drivers: [{ ...check.drivers[2], status }] }
    assert.equal(halRuntimeView(mixed, false, failed).checks.vna, status)
  }
})

test('强制模拟禁用切换，加载身份与默认选择独立', () => {
  const allMock = { channelEmulator: 'mock', baseStation: 'mock' } as const
  const forced = halRuntimeView({ ...mixed, mode: 'mock_force', driver_modes: allMock })
  assert.equal(forced.switchable, false)
  assert.equal(forced.summary, '全部为模拟驱动')
  assert.equal(halRuntimeView({ ...mixed, mode: 'real', driver_modes: allMock }).defaultLabel, '真机')
  assert.equal(halRuntimeView({ ...mixed, driver_modes: { channelEmulator: 'real', baseStation: 'real' } }).summary, '全部为真机驱动')
})

test('缺项、陌生身份、读取失败、迟到与重载不能显示全模拟', () => {
  for (const partial of ['unloaded', 'unknown'] as const) {
    const result = halRuntimeView({ ...mixed, driver_modes: { baseStation: 'mock', vna: partial } })
    assert.equal(result.summary, '驱动信息不完整')
  }
  for (const unavailable of [undefined, { ...mixed, runtime_state: 'unavailable' } as const]) {
    assert.equal(halRuntimeView(unavailable).defaultLabel, '尚未确认')
    assert.equal(halRuntimeView(unavailable).switchable, false)
  }
  for (const pending of [halRuntimeView(mixed, true), halRuntimeView({ ...mixed, runtime_state: 'reloading' })]) {
    assert.deepEqual(pending.rows, {})
    assert.equal(pending.switchable, false)
  }
})
