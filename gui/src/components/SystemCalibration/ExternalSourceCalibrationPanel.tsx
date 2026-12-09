import { useState } from 'react'
import {
  Alert,
  Badge,
  Button,
  Card,
  Checkbox,
  Group,
  NumberInput,
  Select,
  Stack,
  Table,
  Text,
  TextInput,
  Title,
} from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import {
  createExternalSourceSession,
  fetchExternalSourceSessions,
  runExternalSourceReference,
  runExternalSourceRoute,
  type ExternalSourceSessionSummary,
  type SimulatedFaultMode,
} from '../../api/externalSourceCalibrationService'

interface RouteOption {
  chain_id: string
  ce_port: string
  probe_id: number
  polarization: string
}

function errMsg(error: unknown): string {
  if (isAxiosError(error)) {
    const detail = error.response?.data?.detail
    if (typeof detail === 'string') return detail
  }
  return error instanceof Error ? error.message : String(error)
}

const STAGE_LABELS: Record<string, { label: string; color: string }> = {
  setup: { label: '已准备，待参考测量', color: 'blue' },
  reference_running: { label: '正在参考测量', color: 'cyan' },
  reference_done: { label: '参考测量完成', color: 'teal' },
  rewire_ready: { label: '已确认停发，可改接', color: 'green' },
  route_running: { label: '正在测量被测通路', color: 'cyan' },
  completed: { label: '采集完成（模拟演练）', color: 'green' },
  cancelled: { label: '已取消并清理', color: 'gray' },
  failed: { label: '测量失败', color: 'red' },
  cleanup_unconfirmed: { label: '停发未确认（禁止换线）', color: 'red' },
}

export function ExternalSourceCalibrationPanel({
  labId,
  topologyId,
  mode,
  routes,
}: {
  labId: string
  topologyId: string
  mode: string
  routes: RouteOption[]
}) {
  const queryClient = useQueryClient()
  const [opened, setOpened] = useState(false)

  // 会话准备表单
  const [chainId, setChainId] = useState('')
  const [freqsText, setFreqsText] = useState('1842.5, 1880')
  const [sourcePowerDbm, setSourcePowerDbm] = useState<number | string>(-15)
  const [sourceLabel, setSourceLabel] = useState('R&S SMW200A（模拟演练）')
  const [receiverLabel, setReceiverLabel] = useState('R&S FSVA3000（模拟演练）')
  const [injectionConnector, setInjectionConnector] = useState('F64 输出对应注入接头 J1')
  const [refAntDesc, setRefAntDesc] = useState('ETS 3126-1800 参考偶极子')
  const [refAntPos, setRefAntPos] = useState('暗室静区中心 1.5m')
  const [rxCableLoss, setRxCableLoss] = useState<number | string>(2.0)
  const [rxCableSource, setRxCableSource] = useState('接收线缆标定记录 RX-CAL-01')

  // 执行与异常演练控制
  const [activeSession, setActiveSession] = useState<ExternalSourceSessionSummary | null>(null)
  const [rewireConfirmed, setRewireConfirmed] = useState(false)
  const [faultMode, setFaultMode] = useState<SimulatedFaultMode>('none')
  const [simLossDb, setSimLossDb] = useState<number | string>(24.6)
  const [formError, setFormError] = useState('')

  const sessionsQuery = useQuery({
    queryKey: ['external-source-sessions', labId, topologyId, mode],
    enabled: opened,
    queryFn: () => fetchExternalSourceSessions(labId, topologyId, mode),
    retry: false,
  })

  const createMutation = useMutation({
    mutationFn: async () => {
      setFormError('')
      const freqs = freqsText
        .split(/[,，\s]+/)
        .map((s) => Number(s.trim()))
        .filter((n) => Number.isFinite(n) && n > 0)
      if (!chainId) throw new Error('请先选择待补测的目标物理通路')
      if (freqs.length === 0) throw new Error('请至少填写一个大于零的目标频点（MHz）')
      return createExternalSourceSession(labId, {
        topology_id: topologyId,
        operating_mode: mode,
        chain_id: chainId,
        frequencies_mhz: freqs,
        requested_source_power_dbm: Number(sourcePowerDbm),
        external_source_label: sourceLabel,
        receiver_label: receiverLabel,
        injection_connector: injectionConnector,
        reference_antenna_description: refAntDesc,
        reference_antenna_position: refAntPos,
        receive_cable_loss_db: rxCableLoss === '' ? null : Number(rxCableLoss),
        receive_cable_source: rxCableSource || null,
        use_mock: true,
      })
    },
    onSuccess: (created) => {
      setActiveSession(created)
      setRewireConfirmed(false)
      void queryClient.invalidateQueries({
        queryKey: ['external-source-sessions', labId, topologyId, mode],
      })
    },
  })

  const refMutation = useMutation({
    mutationFn: async () => {
      if (!activeSession) throw new Error('请先创建外部信号源校准任务')
      return runExternalSourceReference(labId, activeSession.id, {
        simulated_fault: faultMode,
      })
    },
    onSuccess: (updated) => {
      setActiveSession(updated)
      setRewireConfirmed(false)
      routeMutation.reset()
      void queryClient.invalidateQueries({
        queryKey: ['external-source-sessions', labId, topologyId, mode],
      })
    },
  })

  const routeMutation = useMutation({
    mutationFn: async () => {
      if (!activeSession) throw new Error('请先创建外部信号源校准任务')
      return runExternalSourceRoute(labId, activeSession.id, {
        rewire_confirmed: rewireConfirmed,
        simulated_fault: faultMode,
        simulated_path_loss_db: Number(simLossDb),
      })
    },
    onSuccess: (updated) => {
      setActiveSession(updated)
      void queryClient.invalidateQueries({
        queryKey: ['external-source-sessions', labId, topologyId, mode],
      })
    },
  })

  const stageInfo = activeSession
    ? STAGE_LABELS[activeSession.stage] ?? { label: activeSession.stage, color: 'gray' }
    : null

  return (
    <details
      data-testid="external-source-calibration-panel"
      open={opened}
      onToggle={(e) => setOpened(e.currentTarget.open)}
    >
      <summary>外部信号源半自动校准（无需 F64 连续波，工程师接线、软件测量）</summary>
      {opened && (
        <Stack mt="sm" gap="md">
          <Text size="sm" c="dimmed">
            适用于 F64 无连续波选件时的含功放/探头/空间通路补测。先测注入点实际送入功率，确认外部源停发并归还控制权后，再提示按图改接至被测通路测量；不调用 F64 连续波，不生成虚构的 F64 交互记录。
          </Text>

          {/* 1. 准备任务 */}
          <Card withBorder>
            <Stack gap="xs">
              <Title order={5}>第一步：选择待补通路并确认参考面资料</Title>
              <Group grow>
                <Select
                  label="待补测物理通路"
                  searchable
                  allowDeselect={false}
                  value={chainId || null}
                  onChange={(v) => setChainId(v || '')}
                  data={routes.map((r) => ({
                    value: r.chain_id,
                    label: `${r.chain_id} · ${r.ce_port} → 探头 ${r.probe_id} ${r.polarization}`,
                  }))}
                />
                <TextInput
                  label="目标频点列表（MHz，逗号分隔）"
                  value={freqsText}
                  onChange={(e) => setFreqsText(e.currentTarget.value)}
                />
                <NumberInput
                  label="外部源设定功率（dBm，仅作请求）"
                  value={sourcePowerDbm}
                  onChange={setSourcePowerDbm}
                />
              </Group>
              <Group grow>
                <TextInput
                  label="外部信号源型号与编号"
                  value={sourceLabel}
                  onChange={(e) => setSourceLabel(e.currentTarget.value)}
                />
                <TextInput
                  label="接收仪型号与编号"
                  value={receiverLabel}
                  onChange={(e) => setReceiverLabel(e.currentTarget.value)}
                />
                <TextInput
                  label="与 F64 输出对应的物理注入接头"
                  value={injectionConnector}
                  onChange={(e) => setInjectionConnector(e.currentTarget.value)}
                />
              </Group>
              <Group grow>
                <TextInput
                  label="参考天线型号与编号"
                  value={refAntDesc}
                  onChange={(e) => setRefAntDesc(e.currentTarget.value)}
                />
                <TextInput
                  label="参考天线位置与极化朝向"
                  value={refAntPos}
                  onChange={(e) => setRefAntPos(e.currentTarget.value)}
                />
              </Group>
              <Group grow>
                <NumberInput
                  label="参考天线后接收线缆损耗（dB）"
                  value={rxCableLoss}
                  onChange={setRxCableLoss}
                />
                <TextInput
                  label="接收线缆损耗来源依据"
                  value={rxCableSource}
                  onChange={(e) => setRxCableSource(e.currentTarget.value)}
                />
              </Group>
              <Group>
                <Button loading={createMutation.isPending} onClick={() => createMutation.mutate()}>
                  生成接法指引并开始任务（模拟演练）
                </Button>
                {activeSession && (
                  <Button
                    variant="subtle"
                    onClick={() => {
                      setActiveSession(null)
                      setRewireConfirmed(false)
                    }}
                  >
                    返回任务准备
                  </Button>
                )}
              </Group>
              {(formError || createMutation.isError) && (
                <Alert color="red">{formError || errMsg(createMutation.error)}</Alert>
              )}
            </Stack>
          </Card>

          {/* 2. 执行向导：参考测量 → 停发确认 → 改接 → 被测通路测量 → 审阅 */}
          {activeSession && (
            <Card withBorder data-testid="external-source-active-session">
              <Stack gap="sm">
                <Group justify="space-between">
                  <Title order={5}>
                    当前任务：{activeSession.chain_id}（{activeSession.ce_port} → 探头 {activeSession.probe_id}{' '}
                    {activeSession.polarization}）
                  </Title>
                  {stageInfo && <Badge color={stageInfo.color}>{stageInfo.label}</Badge>}
                </Group>

                <Alert color="blue">
                  <Text size="sm" fw={600}>
                    参考测量与被测通路两种接法
                  </Text>
                  <Text size="sm">{activeSession.wiring_guide.reference_setup}</Text>
                  <Text size="sm" mt={4}>
                    {activeSession.wiring_guide.route_setup}
                  </Text>
                  <Text size="xs" c="dimmed" mt={4}>
                    {activeSession.wiring_guide.coverage_boundary}
                  </Text>
                </Alert>

                <Alert color="yellow">
                  <Text size="sm" fw={600}>
                    每次换线前应停止的输出：
                  </Text>
                  {activeSession.wiring_guide.outputs_to_stop_before_rewire.map((line, i) => (
                    <Text size="sm" key={i}>
                      • {line}
                    </Text>
                  ))}
                </Alert>

                <Group align="end">
                  <Select
                    label="离线演练工况（模拟驱动）"
                    allowDeselect={false}
                    value={faultMode}
                    onChange={(v) => v && setFaultMode(v as SimulatedFaultMode)}
                    data={[
                      { value: 'none', label: '正常采集并确认停发' },
                      { value: 'busy', label: '演练：仪器被占用（409）' },
                      { value: 'cancel', label: '演练：采集中途取消并清理' },
                      { value: 'stop_unconfirmed', label: '演练：停发无法确认（禁止换线）' },
                    ]}
                  />
                  <NumberInput
                    label="模拟整条净损耗（dB，负值为净增益）"
                    value={simLossDb}
                    onChange={setSimLossDb}
                  />
                </Group>

                {/* 停发与清理真实状态展示 */}
                <Alert
                  color={
                    activeSession.cleanup_state.output_stop_confirmed &&
                    activeSession.cleanup_state.control_released
                      ? 'teal'
                      : 'red'
                  }
                >
                  清理与停发状态：输出停发
                  {activeSession.cleanup_state.output_stop_confirmed ? '已确认' : '未确认'} · 仪器控制权
                  {activeSession.cleanup_state.control_released ? '已归还' : '未归还'}
                  {activeSession.cleanup_state.last_stop_error
                    ? ` · 原因：${activeSession.cleanup_state.last_stop_error}`
                    : ''}
                </Alert>

                {activeSession.error && <Alert color="red">{activeSession.error}</Alert>}

                {/* 第二步：参考测量 */}
                <Group>
                  <Button
                    loading={refMutation.isPending}
                    onClick={() => refMutation.mutate()}
                  >
                    执行参考测量（记录注入点实际功率）
                  </Button>
                </Group>
                {refMutation.isError && <Alert color="red">{errMsg(refMutation.error)}</Alert>}

                {Object.keys(activeSession.reference_readings).length > 0 && (
                  <Table>
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th>频点（MHz）</Table.Th>
                        <Table.Th>源设定值（dBm）</Table.Th>
                        <Table.Th>实测注入点功率（dBm）</Table.Th>
                        <Table.Th>来源</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {Object.values(activeSession.reference_readings).map((pt) => (
                        <Table.Tr key={pt.frequency_mhz}>
                          <Table.Td>{pt.frequency_mhz}</Table.Td>
                          <Table.Td>{pt.requested_source_power_dbm}</Table.Td>
                          <Table.Td>{pt.injected_power_dbm}</Table.Td>
                          <Table.Td>{pt.provenance === 'simulated' ? '模拟演练' : '真实测量'}</Table.Td>
                        </Table.Tr>
                      ))}
                    </Table.Tbody>
                  </Table>
                )}

                {/* 只有确认停发、归还控制权且安全可换线时，才提示工程师改接！ */}
                {activeSession.cleanup_state.output_stop_confirmed &&
                activeSession.cleanup_state.control_released &&
                activeSession.cleanup_state.safe_to_rewire ? (
                  <Alert color="green" data-testid="safe-rewire-prompt">
                    已确认外部信号源停发并归还控制权，现在可以安全改接至被测通路注入接头（{activeSession.injection_connector}）。
                  </Alert>
                ) : (
                  activeSession.stage === 'cleanup_unconfirmed' && (
                    <Alert color="red" data-testid="rewire-blocked-alert">
                      停发状态无法确认，严禁换线！请先现场核查外部信号源前面板确认 RF OFF。
                    </Alert>
                  )
                )}

                {/* 第三步：改接后测量被测通路 */}
                <Group align="center">
                  <Checkbox
                    label="已确认停发并按图改接外部信号源至被测通路注入接头"
                    checked={rewireConfirmed}
                    onChange={(e) => setRewireConfirmed(e.currentTarget.checked)}
                  />
                  <Button
                    loading={routeMutation.isPending}
                    onClick={() => routeMutation.mutate()}
                  >
                    执行被测通路测量并计算
                  </Button>
                </Group>
                {routeMutation.isError && <Alert color="red">{errMsg(routeMutation.error)}</Alert>}

                {Object.keys(activeSession.route_readings).length > 0 && (
                  <Table>
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th>频点（MHz）</Table.Th>
                        <Table.Th>注入点功率（dBm）</Table.Th>
                        <Table.Th>接收仪读数（dBm）</Table.Th>
                        <Table.Th>接收线损（dB）</Table.Th>
                        <Table.Th>整条净损耗（dB）</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {Object.values(activeSession.route_readings).map((pt) => (
                        <Table.Tr key={pt.frequency_mhz}>
                          <Table.Td>{pt.frequency_mhz}</Table.Td>
                          <Table.Td>{pt.injected_power_dbm}</Table.Td>
                          <Table.Td>{pt.received_dbm}</Table.Td>
                          <Table.Td>{pt.receive_cable_loss_db ?? '缺失'}</Table.Td>
                          <Table.Td>{pt.net_loss_db ?? '未计算（缺接收线损）'}</Table.Td>
                        </Table.Tr>
                      ))}
                    </Table.Tbody>
                  </Table>
                )}

                {activeSession.warnings.map((w, idx) => (
                  <Text size="xs" c="dimmed" key={idx}>
                    {w}
                  </Text>
                ))}
              </Stack>
            </Card>
          )}

          {(sessionsQuery.data ?? []).length > 0 && !activeSession && (
            <Card withBorder>
              <Stack gap="xs">
                <Title order={5}>本接线图近期外部信号源校准任务</Title>
                <Table>
                  <Table.Thead>
                    <Table.Tr>
                      <Table.Th>通路</Table.Th>
                      <Table.Th>频点（MHz）</Table.Th>
                      <Table.Th>状态</Table.Th>
                      <Table.Th>操作</Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {(sessionsQuery.data ?? []).map((item) => {
                      const info = STAGE_LABELS[item.stage] ?? { label: item.stage, color: 'gray' }
                      return (
                        <Table.Tr key={item.id}>
                          <Table.Td>{item.chain_id}</Table.Td>
                          <Table.Td>{item.frequencies_mhz.join(', ')}</Table.Td>
                          <Table.Td>
                            <Badge color={info.color}>{info.label}</Badge>
                          </Table.Td>
                          <Table.Td>
                            <Button size="xs" variant="light" onClick={() => setActiveSession(item)}>
                              查看与审阅
                            </Button>
                          </Table.Td>
                        </Table.Tr>
                      )
                    })}
                  </Table.Tbody>
                </Table>
              </Stack>
            </Card>
          )}
        </Stack>
      )}
    </details>
  )
}
