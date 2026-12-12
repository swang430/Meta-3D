import type { components } from '../../types/api.generated'
import type { TestMode } from '../../types/roadTest'

export type DashboardExecution = components['schemas']['DashboardExecution']
export type HistoryTarget = { source: 'case'; id?: string } | { source: 'vrt'; id: string; mode: TestMode }
export type NavigateToTests = (target?: HistoryTarget) => void

export function historyTarget({ id, mode }: Pick<DashboardExecution, 'id' | 'mode'>): HistoryTarget {
  return mode === null ? { source: 'case', id } : { source: 'vrt', id, mode }
}

const MODE_LABELS = { digital_twin: '数字孪生', conducted: '传导测试', ota: '辐射测试（OTA）' }
const SOURCE_LABELS: Record<string, string> = {
  test_case_runner: '用例执行',
  test_plan_runner: '旧版计划执行',
  commissioning_api: '暗室首测',
  commissioning_adhoc: '单相位诊断',
}

export function runLabel(item: Pick<DashboardExecution, 'mode' | 'provenance' | 'executed_by'>) {
  const source = item.mode ? MODE_LABELS[item.mode] :
    (item.executed_by && (SOURCE_LABELS[item.executed_by] || item.executed_by)) || '常规测试'
  const evidence = {
    software: '软件仿真', simulated: '含模拟设备', real_binding: '真实设备绑定', unknown: '来源未知',
  }[item.provenance]
  return source + ' · ' + evidence
}

const STATUS_LABELS: Record<string, string> = {
  running: '运行中', paused: '已暂停', completed: '已完成', failed: '失败',
  cancelled: '已取消', pending: '待执行', skipped: '已跳过', stopped: '已停止',
}

export function runState(item: Pick<DashboardExecution, 'status' | 'diagnostic_result'>) {
  if (item.status === 'stopped' && item.diagnostic_result === 'partial') return '部分完成（已停止）'
  return STATUS_LABELS[item.status] || '状态未知'
}

export function unavailableMessage(sources: ('case' | 'vrt')[]) {
  if (!sources.length) return ''
  return sources.map(s => s === 'vrt' ? '虚拟路测' : '常规测试').join('、') + '读取失败，列表不完整。'
}
