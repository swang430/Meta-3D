import type { HALModeStatus, HALReadinessResponse, ReadinessDriverStatus } from './types/api'

const driverLabels = { mock: '模拟驱动', real: '真机驱动', unloaded: '未加载', unknown: '无法确认' }
const defaultLabels = { mock: '模拟', real: '真机', mock_force: '强制模拟', unknown: '尚未确认' }

export function halRuntimeView(status?: HALModeStatus, changing = false,
  readiness?: Pick<HALReadinessResponse, 'generated_at_iso' | 'drivers'>) {
  const rows: Record<string, string> = {}
  const checks: Record<string, ReadinessDriverStatus> = {}
  if (changing || status?.runtime_state !== 'ready' || !status.driver_modes) {
    return {
      summary: changing || status?.runtime_state === 'reloading' ? '正在更新驱动信息' : '无法确认驱动',
      defaultLabel: '尚未确认', switchable: false, rows, checks,
    }
  }
  const modes = Object.values(status.driver_modes)
  const sameReport = !!readiness?.generated_at_iso && readiness.generated_at_iso === status.readiness_generated_at_iso
  if (sameReport) {
    for (const row of readiness.drivers) {
      const mode = status.driver_modes[row.category]
      // 连接失败也会导致未加载；此时保留失败原因，但不沿用旧的成功或警告。
      if (mode === 'mock' || mode === 'real' || row.status === 'fail' || row.status === 'skipped') {
        checks[row.category] = row.status
      }
    }
  }
  for (const [category, value] of Object.entries(status.driver_modes)) {
    rows[category] = driverLabels[value] ?? driverLabels.unknown
  }
  let summary = '驱动信息不完整'
  if (modes.includes('mock') && modes.includes('real')) summary = '混合驱动'
  else if (modes.length && modes.every(mode => mode === 'mock')) summary = '全部为模拟驱动'
  else if (modes.length && modes.every(mode => mode === 'real')) summary = '全部为真机驱动'
  return {
    summary, defaultLabel: defaultLabels[status.mode] ?? defaultLabels.unknown,
    switchable: status.mode === 'mock' || status.mode === 'real', rows, checks,
  }
}
