import { Badge, ScrollArea, Stack, Table, Text } from '@mantine/core'
import { formatVrtNumber } from './vrtNumber'
import Plot from 'react-plotly.js'
import type { EventExecutionScope, TwinInput, TwinScheduledEvent, TwinTimeline } from '../../types/roadTest'

const SCOPE_LABELS: Record<EventExecutionScope, { label: string; color: string }> = {
  rt_embedded_propagation: { label: '原 RT 传播已包含', color: 'indigo' },
  executed_traffic: { label: '实际执行业务', color: 'teal' },
  annotation_only: { label: '纯注记', color: 'gray' },
}

const STATUS_LABELS: Record<'triggered' | 'pending' | 'out_of_route', { label: string; color: string }> = {
  triggered: { label: '已触发', color: 'blue' },
  pending: { label: '待触发', color: 'gray' },
  out_of_route: { label: '超出路线未测', color: 'orange' },
}

export function TwinEventTable({ events, terminal = false }: { events: TwinScheduledEvent[]; terminal?: boolean }) {
  if (!events.length) return <Text size="sm" c="dimmed">当前场景未定义道路事件。</Text>
  return <ScrollArea.Autosize mah={220}><Table>
    <Table.Thead><Table.Tr>
      <Table.Th>时刻（秒）</Table.Th>
      <Table.Th>事件类型</Table.Th>
      <Table.Th>来源</Table.Th>
      <Table.Th>作用类别</Table.Th>
      <Table.Th>状态</Table.Th>
      <Table.Th>说明</Table.Th>
    </Table.Tr></Table.Thead>
    <Table.Tbody>{events.map((ev) => {
      const scopeInfo = SCOPE_LABELS[ev.execution_scope] ?? { label: ev.execution_scope, color: 'gray' }
      const statusInfo = ev.status ? STATUS_LABELS[ev.status] : (ev.within_route ? STATUS_LABELS.pending : STATUS_LABELS.out_of_route)
      return <Table.Tr key={`${ev.index}-${ev.trigger_time_s}`}>
        <Table.Td>{formatVrtNumber(ev.trigger_time_s)}</Table.Td>
        <Table.Td>{ev.event_type}</Table.Td>
        <Table.Td>{ev.origin_label ?? ev.origin}</Table.Td>
        <Table.Td><Badge size="sm" color={scopeInfo.color} variant="light">{scopeInfo.label}</Badge></Table.Td>
        <Table.Td><Badge size="sm" color={statusInfo.color} variant="outline">{terminal && ev.status === 'pending' ? '未触发' : statusInfo.label}</Badge></Table.Td>
        <Table.Td>{ev.description ? `${ev.description} · ` : ''}{ev.handling_note}</Table.Td>
      </Table.Tr>
    })}</Table.Tbody>
  </Table></ScrollArea.Autosize>
}

export function ModelInput({ input }: { input?: TwinInput | null }) {
  if (!input) return <Text>这条记录缺少已保存的仿真输入，无法核验。</Text>
  const traj = input.trajectory_summary
  return <details><summary>查看仿真输入</summary>
    <Stack gap={4} mt="xs">
      <Text>模型版本 {input.model_version} · 随机种子 {input.model_parameters.seed} · 回放倍率 {input.acceleration_factor}</Text>
      {input.playback_basis_label && <Text size="sm">回放依据：{input.playback_basis_label}</Text>}
      {traj && <Text size="sm">
        轨迹来源：{traj.trajectory_origin_label} · {traj.waypoint_count} 个航点 ·
        车速 {formatVrtNumber(traj.min_speed_kmh)} ~ {formatVrtNumber(traj.max_speed_kmh)} km/h（{traj.variable_speed ? '变速轨迹' : '恒速轨迹'}）
      </Text>}
      {!!input.segments?.length && <Text size="sm">
        道路区段：{input.segments.map(s => `${s.name}（${formatVrtNumber(s.start_time_s)}–${formatVrtNumber(s.end_time_s)}s，${s.origin_label ?? s.origin}）`).join('；')}
      </Text>}
      {!!input.participants?.length && <Text size="sm">
        道路参与者：{input.participants.map(p => `${p.name}（${p.role}，${p.origin_label ?? p.origin}）`).join('；')}
      </Text>}
      <Text size="sm" style={{ overflowWrap: 'anywhere' }}>场景内容摘要 {input.scenario_sha256}</Text>
      <pre style={{ overflow: 'auto' }}>{JSON.stringify(input.scenario_snapshot, null, 2)}</pre>
    </Stack>
  </details>
}

export function ThroughputPlot({ title, axis, x, y }: { title: string; axis: string; x: number[] | string[]; y: (number | null)[] }) {
  return <Plot data={[{ type: 'scatter', mode: 'lines+markers', x, y, name: title }]}
    layout={{ title: { text: title }, height: 260, margin: { t: 42, b: 46, l: 68, r: 14 },
      xaxis: { title: { text: axis } }, yaxis: { title: { text: '下行吞吐率（Mbps）' } } }}
    useResizeHandler style={{ width: '100%' }} config={{ displayModeBar: false, responsive: true }} />
}

export function SimulationTimeline({ timeline, terminal = false }: { timeline: TwinTimeline; terminal?: boolean }) {
  if (timeline.provenance !== 'simulated' || timeline.formal_kpi !== false)
    return <Text>暂无可核验的模拟样本。</Text>
  const points = timeline.points
  return <Stack gap="xs"><Text fw={600}>模拟时间轴</Text>
    {timeline.playback_basis_label && <Text size="sm" c="dimmed">{timeline.playback_basis_label}</Text>}
    {!points.length ? <Text>暂无可核验的模拟样本。</Text>
      : <ThroughputPlot title="数字孪生模拟" axis="场景时间（秒）" x={points.map(p => p.source_frame_time_s)}
        y={points.map(p => p.provenance === 'simulated' ? p.dl_throughput_mbps : null)} />}
    {timeline.events && timeline.events.length > 0 && <>
      <Text fw={600} size="sm">道路事件排程（区分原 RT 传播、实际业务与纯注记）</Text>
      <TwinEventTable events={timeline.events} terminal={terminal} />
    </>}
    {points.length > 0 && <ScrollArea.Autosize mah={220}><Table>
      <Table.Thead><Table.Tr>
        <Table.Th>场景时间（秒）</Table.Th>
        <Table.Th>车速（km/h）</Table.Th>
        <Table.Th>模拟下行吞吐率（Mbps）</Table.Th>
      </Table.Tr></Table.Thead>
      <Table.Tbody>{points.map((p, i) => <Table.Tr key={i}>
        <Table.Td>{formatVrtNumber(p.source_frame_time_s)}</Table.Td>
        <Table.Td>{formatVrtNumber(p.speed_kmh, '未记录')}</Table.Td>
        <Table.Td>{p.provenance === 'simulated' ? formatVrtNumber(p.dl_throughput_mbps) : '未核验'}</Table.Td>
      </Table.Tr>)}</Table.Tbody>
    </Table></ScrollArea.Autosize>}
  </Stack>
}
