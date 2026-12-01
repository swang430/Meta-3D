import { getDraftModeConnectionIds } from './topologyDraft'
import type { SwitchTopology, TopologyNode } from '../../api/switchTopologyService'
import type { HALReadinessResponse, InstrumentCategory } from '../../types/api'

export const calibrationNodeTypes = new Set(['reference_antenna', 'signal_analyzer', 'sa_port', 'vna', 'signal_generator', 'receive_cable', 'air_path'])

export const fieldRouteNotice = '现场通路自动采集尚未开放：本方法使用 F64 和频谱分析仪，不能核验整个工程及全部输出的启动范围；ZNA 扫频也未接入此入口。无需修改仪器地址。'
export const routeRehearsalNotice = '现场真机自动采集尚未开放。下方仅为模拟演练设置；显示表单不代表当前仪器是模拟的。“自动”由服务器在预览或开始时核实，只有参与仪器全部确认为模拟才可演练。请勿为此修改现场仪器配置。'

/** 只隐藏已知不适用的方法，不以界面快照授权采集；启动时以后端为准。 */
export function fieldRouteUnavailable(categories: InstrumentCategory[], binding: HALReadinessResponse['channel_emulator_binding'] | undefined, labId: string) {
  return categories.some(row => ['channelEmulator','signalAnalyzer'].includes(row.key) && row.driverMode === 'real')
    || (binding?.lab_profile_id === labId && binding.status === 'configured' && binding.execution_mode === 'real')
}

/** 显示原图的校准声明，不创建连接，也不把声明变成可执行路线。 */
export function calibrationCanvasConnections(graph: SwitchTopology, normal: string[], visible: boolean) {
  if (!visible) return normal
  return [...new Set([...normal, ...getDraftModeConnectionIds(graph, 'calibration')])]
}

export function calibrationNodeVisible(node: TopologyNode, visible: boolean) {
  return visible && (calibrationNodeTypes.has(node.type) || node.params.connection_scope === 'calibration')
}

export function instrumentPresentation(node: TopologyNode, categories: InstrumentCategory[], report: HALReadinessResponse | undefined, labId: string) {
  const category = categories.find(row => row.categoryId === node.params.instrument_category_id)
  if (!category) return { resource: '未关联仪器资源', snapshot: '运行状态未知', binding: '执行绑定未核对' }
  const model = category.models.find(row => row.id === category.selectedModelId)
  const resource = `${category.label} · ${model?.model ?? '未选型号'} · ${category.isActive === false ? '已停用' : '已配置'} · 配置模式 ${category.driverMode}`
  if (!report || report.lab_profile.profile_id !== labId) return { resource, snapshot: '运行状态未知', binding: '执行绑定未核对' }
  const row = report.drivers.find(driver => driver.category === category.key)
  const binding = category.key === 'channelEmulator' ? report.channel_emulator_binding
    : category.key === 'baseStation' ? report.base_station_binding : null
  // 分类快照不是实时探测；不得按名字或配置模式推断实际模拟驱动。
  return { resource, snapshot: row ? `HAL快照：${row.status} · ${row.model} · ${row.detail}` : '未返回该类别运行快照',
    binding: binding?.lab_profile_id === labId && binding.category_id === category.categoryId
      ? `本实验室绑定：${binding.status} · ${binding.execution_mode === 'simulated' ? '模拟' : binding.execution_mode === 'real' ? '真实模式声明' : '模式未知'} · ${binding.detail}`
      : '未提供本仪器的实验室绑定核验；启动仍由服务器检查' }
}
