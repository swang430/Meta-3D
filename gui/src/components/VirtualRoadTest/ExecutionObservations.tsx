import { ScrollArea, Stack, Table, Text } from '@mantine/core'
import type { RunnerObservation } from '../../types/roadTest'
import { parseServerDateTime } from '../../utils/datetime'
import { formatVrtNumber, mockBatchPositions } from './vrtNumber'

const names = {
  connection_state: '连接状态', dl_throughput_mbps: '下行吞吐量',
  ul_throughput_mbps: '上行吞吐量', playback_position_s: '播放位置',
}
const origins = { server_measured: '设备实测', diagnostic_measured: '真机诊断实测（不作正式判定）', simulated: '模拟', unverified: '待核实' }

export function ExecutionObservations({ samples }: { samples: RunnerObservation[] }) {
  const positions = mockBatchPositions(samples)
  const hasProgress = positions.size > 0
  return <Stack gap="xs"><Text fw={600}>{hasProgress ? '模拟采样记录' : '设备回读样本'}</Text>
    {hasProgress && <Text size="sm">模拟播放位置按本批采样开始时的软件时钟计算，不是设备回读。
      {samples.every(s => s.source_frame_time_s == null) && '未建立与道路的对应关系。'}</Text>}
    {samples.length === 0 ? <Text>暂无服务端采样记录。</Text> : <ScrollArea.Autosize mah={320}>
      <Table><Table.Thead><Table.Tr>
        {['测量项', '读数', '来源', '采样时间', ...(hasProgress ? ['模拟播放位置（秒）'] : []), '路线帧时间（秒）', '设备播放时间（秒）'].map(title =>
          <Table.Th key={title}>{title}</Table.Th>)}
      </Table.Tr></Table.Thead><Table.Tbody>
        {samples.map((s, i) => <Table.Tr key={i}>
          <Table.Td>{s.provenance === 'diagnostic_measured' && s.metric === 'dl_throughput_mbps' ? 'CMW500 仪表下行吞吐' : names[s.metric]}
            {s.window_id && <Text size="xs">窗口 {s.window_id} · {s.statistical_basis_subframes == null ? '子帧数未记录' : s.statistical_basis_subframes+' 子帧'}</Text>}</Table.Td>
          <Table.Td>{s.value === null ? '缺测' : (typeof s.value === 'number' ? formatVrtNumber(s.value) : String(s.value)) + ' ' + s.unit}</Table.Td>
          <Table.Td>{origins[s.provenance]} · {s.source}</Table.Td>
          <Table.Td>{parseServerDateTime(s.sampled_at).toLocaleString('zh-CN')}</Table.Td>
          {hasProgress && <Table.Td>{s.provenance === 'simulated' && s.time_s != null
            ? formatVrtNumber(positions.get(s.time_s)) : '—'}</Table.Td>}
          <Table.Td>{formatVrtNumber(s.source_frame_time_s)}</Table.Td>
          <Table.Td>{formatVrtNumber(s.device_playback_time_s)}</Table.Td>
        </Table.Tr>)}
      </Table.Tbody></Table>
    </ScrollArea.Autosize>}
  </Stack>
}
