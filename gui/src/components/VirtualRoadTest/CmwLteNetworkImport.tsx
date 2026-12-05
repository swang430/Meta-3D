import { useState } from 'react'
import { Alert, Button, Group, Select, Stack, Table, Text } from '@mantine/core'
import { useQuery } from '@tanstack/react-query'
import { fetchCmwLteNetworkSources } from '../../api/roadTestService'
import type { CmwLteNetworkSource, ConductedPreparation, ConductedTestSettings } from '../../types/roadTest'

const fields = [
  ['expected_network', '制式'], ['band', '频段'], ['center_frequency_mhz', '中心频率（MHz）'],
  ['bandwidth_mhz', '带宽（MHz）'], ['lte_rs_epre_dbm', '参考信号功率（dBm）'], ['lte_window_subframes', '每窗子帧数'],
] as const

export function CmwSourceSummary({snapshot}:{snapshot:ConductedPreparation}) {
  const source = snapshot.network_source
  if (!source) return null
  return <Stack gap={2}>
    <Text>网络来源：{source.test_case_name} · 执行编号 {source.execution_id}</Text>
    {fields.map(([key,label])=>{
      const delta=snapshot.network_source_changes?.[key]
      return delta && <Text size="sm" key={key}>{label}：来源 {delta.original ?? '未记录'} → 本次 {delta.effective ?? '未填写'}</Text>
    })}
  </Stack>
}

export function CmwLteNetworkImport({ settings, onApply }: {
  settings?: ConductedTestSettings | null
  onApply: (settings: ConductedTestSettings) => void
}) {
  const [open, setOpen] = useState(false)
  const [choice, setChoice] = useState<string | null>(null)
  const sources = useQuery({queryKey:['vrt-cmw-lte-network-sources'], queryFn:fetchCmwLteNetworkSources, enabled:open})
  const selected = sources.data?.find(row => row.execution_id === (choice ?? settings?.source_execution_id))
  function apply(row: CmwLteNetworkSource) {
    onApply({...settings, expected_network:'LTE',band:row.settings.band ?? null,bandwidth_mhz:row.settings.bandwidth_mhz ?? null,
      center_frequency_mhz:row.settings.center_frequency_mhz ?? null,lte_rs_epre_dbm:row.settings.lte_rs_epre_dbm ?? null,
      lte_window_subframes:row.settings.lte_window_subframes ?? null,source_execution_id:row.execution_id,
      traffic:{type:'cmw_dl_throughput',direction:'DL'}, kpi_definitions:[]})
  }
  return <Stack gap="xs">
    <Group><Button variant="light" aria-expanded={open} onClick={()=>setOpen(v=>!v)}>
      {open ? '收起来源用例' : '从已跑通的 CMW500 用例带入网络'}</Button></Group>
    {open && <>
      <Text size="sm">只读取执行时保存的配置。采用后，本次改测仪表下行吞吐，不运行 FTP，不沿用原业务的速率目标；不会修改来源用例或操作仪器。</Text>
      {sources.isLoading && <Text>正在读取来源记录…</Text>}
      {sources.isError && <Alert color="red" title="来源记录读取失败"><Button variant="subtle" onClick={()=>void sources.refetch()}>重试读取来源</Button></Alert>}
      {sources.isSuccess && !sources.data.length && <Text>没有找到同时具备真实接入与 CMW 吞吐窗口证据的执行记录。未带入任何参数。</Text>}
      {!!sources.data?.length && <Select label="来源用例与执行记录" placeholder="请选择" searchable
        value={selected?.execution_id ?? null} onChange={setChoice}
        data={sources.data.map(row=>({value:row.execution_id,label:row.test_case_name+' · '+row.execution_id}))}/>}
      {selected && !sources.isError && <>
        <Text size="sm">来源网络：双工 {selected.duplex_mode ?? '未记录'}，下行信道号 {selected.lte_dl_earfcn ?? '未记录'}，
          空间层数 {selected.mimo_layers ?? '未记录'}，传输模式 {selected.lte_transmission_mode ?? '未记录'}。</Text>
        <Text size="sm">来源收发时序：上下行配置 {selected.uldl_configuration ?? '未记录'}，
          特殊子帧 {selected.special_subframe ?? '未记录'}，参考测量信道版本 {selected.rmc_version ?? '未记录'}。这些是来源记录，不是本次设备回读。</Text>
        <Table><Table.Thead><Table.Tr><Table.Th>参数</Table.Th><Table.Th>来源执行记录</Table.Th>
          {settings?.source_execution_id === selected.execution_id && <Table.Th>本次填写</Table.Th>}
        </Table.Tr></Table.Thead><Table.Tbody>{fields.map(([key,label])=><Table.Tr key={key}>
          <Table.Td>{label}</Table.Td><Table.Td>{selected.settings[key] ?? '未记录'}</Table.Td>
          {settings?.source_execution_id === selected.execution_id && <Table.Td>{settings[key] ?? '未填写'}</Table.Td>}
        </Table.Tr>)}</Table.Tbody></Table>
        <Button variant="light" onClick={()=>apply(selected)}>采用此网络并测量 CMW 下行吞吐</Button>
      </>}
    </>}
  </Stack>
}
