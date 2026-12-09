import { useState } from 'react'
import { Alert, Button, Group, Select, Stack, Table, Text } from '@mantine/core'
import { useQuery } from '@tanstack/react-query'
import { fetchCmwLteNetworkSources, fetchCmwLteTestCases } from '../../api/roadTestService'
import type {
  CmwLteNetworkSource,
  CmwLteTestCaseTemplate,
  ConductedPreparation,
  ConductedTestSettings,
} from '../../types/roadTest'

const fields = [
  ['expected_network', '制式'], ['band', '频段'], ['center_frequency_mhz', '中心频率（MHz）'],
  ['bandwidth_mhz', '带宽（MHz）'], ['lte_rs_epre_dbm', '参考信号功率（dBm）'], ['lte_window_subframes', '每窗子帧数'],
] as const

const testCaseFields = [
  ...fields,
  ['lte_transmission_mode', 'LTE 传输模式'],
  ['uldl_configuration', 'TDD 上下行配置'],
  ['special_subframe', 'TDD 特殊子帧'],
  ['rmc_version', '参考测量信道版本'],
] as const

export function CmwSourceSummary({snapshot}:{snapshot:ConductedPreparation}) {
  const source = snapshot.network_source
  const testCase = snapshot.network_test_case
  const macProfile = snapshot.diagnostic_mac_profile?.profile
  if (!source && !testCase && !macProfile) return null
  return <Stack gap={2}>
    {testCase && <>
      <Text>网络参数参考测试用例：{testCase.test_case_name}（编号 {testCase.test_case_id}）</Text>
      {testCaseFields.map(([key, label]) => {
        const delta = snapshot.network_test_case_changes?.[key]
        return delta && <Text size="sm" key={`tc-${key}`}>{label}：用例 {delta.original ?? '未记录'} → 本次 {delta.effective ?? '未填写'}</Text>
      })}
    </>}
    {source && <>
      <Text>网络来源：{source.test_case_name} · 执行编号 {source.execution_id}</Text>
      {fields.map(([key,label])=>{
        const delta=snapshot.network_source_changes?.[key]
        return delta && <Text size="sm" key={key}>{label}：来源 {delta.original ?? '未记录'} → 本次 {delta.effective ?? '未填写'}</Text>
      })}
    </>}
    {!source && !testCase && macProfile && <Text size="sm">
      本次 LTE 调度与帧结构参数（直接配置）：传输模式 {macProfile.transmission_mode ?? '未填写'}，
      上下行配置 {macProfile.uldl_configuration ?? '未填写'}，
      特殊子帧 {macProfile.special_subframe ?? '未填写'}
      {macProfile.rmc_version != null ? `，参考测量信道版本 ${macProfile.rmc_version}` : ''}。
    </Text>}
  </Stack>
}

export function CmwLteNetworkImport({ settings, onApply }: {
  settings?: ConductedTestSettings | null
  onApply: (settings: ConductedTestSettings) => void
}) {
  const [openCase, setOpenCase] = useState(false)
  const [caseChoice, setCaseChoice] = useState<string | null>(null)
  const [openHistory, setOpenHistory] = useState(false)
  const [choice, setChoice] = useState<string | null>(null)

  const testCases = useQuery({
    queryKey: ['vrt-cmw-lte-test-cases'],
    queryFn: fetchCmwLteTestCases,
    enabled: openCase,
  })
  const sources = useQuery({
    queryKey: ['vrt-cmw-lte-network-sources'],
    queryFn: fetchCmwLteNetworkSources,
    enabled: openHistory,
  })

  const selectedCase = testCases.data?.find(row => row.test_case_id === (caseChoice ?? settings?.source_test_case_id))
  const selected = sources.data?.find(row => row.execution_id === (choice ?? settings?.source_execution_id))

function clampIntOption(value: number | null | undefined, min: number, max: number): number | null {
  return typeof value === 'number' && Number.isInteger(value) && value >= min && value <= max ? value : null
}

  function applyTestCase(row: CmwLteTestCaseTemplate) {
    onApply({
      ...settings,
      expected_network: 'LTE',
      band: row.settings.band ?? null,
      bandwidth_mhz: row.settings.bandwidth_mhz ?? null,
      center_frequency_mhz: row.settings.center_frequency_mhz ?? null,
      lte_rs_epre_dbm: row.settings.lte_rs_epre_dbm ?? null,
      lte_window_subframes: clampIntOption(row.settings.lte_window_subframes, 100, 400000),
      lte_transmission_mode: row.lte_transmission_mode === 'TM3' ? 'TM3' : null,
      lte_uldl_configuration: clampIntOption(row.uldl_configuration, 0, 6),
      lte_special_subframe: clampIntOption(row.special_subframe, 0, 7),
      lte_rmc_version: clampIntOption(row.rmc_version, 0, 1),
      source_test_case_id: row.test_case_id,
      source_execution_id: null,
      traffic: { type: 'cmw_dl_throughput', direction: 'DL' },
      kpi_definitions: [],
    })
  }

  function applyHistory(row: CmwLteNetworkSource) {
    onApply({
      ...settings,
      expected_network: 'LTE',
      band: row.settings.band ?? null,
      bandwidth_mhz: row.settings.bandwidth_mhz ?? null,
      center_frequency_mhz: row.settings.center_frequency_mhz ?? null,
      lte_rs_epre_dbm: row.settings.lte_rs_epre_dbm ?? null,
      lte_window_subframes: clampIntOption(row.settings.lte_window_subframes, 100, 400000),
      lte_transmission_mode: row.lte_transmission_mode === 'TM3' ? 'TM3' : null,
      lte_uldl_configuration: clampIntOption(row.uldl_configuration, 0, 6),
      lte_special_subframe: clampIntOption(row.special_subframe, 0, 7),
      lte_rmc_version: clampIntOption(row.rmc_version, 0, 1),
      source_test_case_id: null,
      source_execution_id: row.execution_id,
      traffic: { type: 'cmw_dl_throughput', direction: 'DL' },
      kpi_definitions: [],
    })
  }

  return <Stack gap="xs">
    <Text size="sm" c="dimmed">
      可以直接在下方填写本次 LTE 参数；也可以从已有测试用例带入（不要求曾运行成功），或按需参考历史已跑通执行。
    </Text>
    <Group>
      <Button variant="light" aria-expanded={openCase} onClick={() => setOpenCase(v => !v)}>
        {openCase ? '收起测试用例' : '从测试用例带入网络参数'}
      </Button>
      <Button variant="subtle" aria-expanded={openHistory} onClick={() => setOpenHistory(v => !v)}>
        {openHistory ? '收起来源用例' : '从已跑通的 CMW500 用例带入网络'}
      </Button>
    </Group>
    {openCase && <>
      <Text size="sm">读取已保存的 LTE 测试用例配置，不需要该用例有过成功测试记录；带入后如有缺项可直接在下方补全，不会修改原测试用例。</Text>
      {testCases.isLoading && <Text>正在读取测试用例…</Text>}
      {testCases.isError && <Alert color="red" title="测试用例读取失败"><Button variant="subtle" onClick={() => void testCases.refetch()}>重试读取测试用例</Button></Alert>}
      {testCases.isSuccess && !testCases.data.length && <Text>当前没有已保存的 LTE 测试用例，请直接在下方填写本次参数。</Text>}
      {!!testCases.data?.length && <Select
        label="选择 LTE 测试用例"
        placeholder="请选择测试用例"
        searchable
        allowDeselect={false}
        value={selectedCase?.test_case_id ?? null}
        onChange={setCaseChoice}
        data={testCases.data.map(row => ({
          value: row.test_case_id,
          label: `${row.test_case_name} · ${row.settings.band ?? '未填频段'} ${row.settings.bandwidth_mhz ?? '?'} MHz`,
        }))}
      />}
      {selectedCase && !testCases.isError && <>
        <Text size="sm">用例参数：双工 {selectedCase.duplex_mode ?? '未填写'}，下行信道号 {selectedCase.lte_dl_earfcn ?? '未填写'}，
          空间层数 {selectedCase.mimo_layers ?? '未填写'}，传输模式 {selectedCase.lte_transmission_mode ?? '未填写'}。</Text>
        <Text size="sm">用例帧结构：上下行配置 {selectedCase.uldl_configuration ?? '未填写'}，
          特殊子帧 {selectedCase.special_subframe ?? '未填写'}，参考测量信道版本 {selectedCase.rmc_version ?? '未填写'}。</Text>
        <Button variant="light" onClick={() => applyTestCase(selectedCase)}>采用此用例参数并测量 CMW 下行吞吐</Button>
      </>}
    </>}
    {openHistory && <>
      <Text size="sm">可选辅助参考：只读取历史执行时保存的配置（不是传导测试的必需步骤）。采用后，本次改测仪表下行吞吐，不运行 FTP，不沿用原业务的速率目标；不会修改来源用例或操作仪器。</Text>
      {sources.isLoading && <Text>正在读取来源记录…</Text>}
      {sources.isError && <Alert color="red" title="来源记录读取失败"><Button variant="subtle" onClick={()=>void sources.refetch()}>重试读取来源</Button></Alert>}
      {sources.isSuccess && !sources.data.length && <Text>没有找到同时具备真实接入与 CMW 吞吐窗口证据的执行记录。你可以直接在下方填写参数或从测试用例带入。</Text>}
      {!!sources.data?.length && <Select label="来源用例与执行记录" placeholder="请选择" searchable allowDeselect={false}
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
        <Button variant="light" onClick={()=>applyHistory(selected)}>采用此网络并测量 CMW 下行吞吐</Button>
      </>}
    </>}
  </Stack>
}
