import { useEffect, useState } from 'react'
import { Alert, Badge, Button, Group, Paper, Stack, Table, Text, TextInput, Title } from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import client from '../../api/client'
import { fetchConductedCalibrations, revokeConductedCalibration } from '../../api/roadTestService'
import { ConductedCalibration } from '../VirtualRoadTest/ConductedCalibration'
import { useOperationalLabSwitchGuard } from '../../features/OperationalLab'
import type { components } from '../../types/api.generated'

interface ConductedWiringState {
  topology_id: string | null
  revision: string
  changes: { changed_at: string; new_cable: string; paths: { tx: number; rx: number }[] }[]
}

function errorMessage(err: unknown): string {
  if (isAxiosError(err)) {
    const detail = err.response?.data?.detail
    if (typeof detail === 'string') return detail
  }
  return err instanceof Error ? err.message : '操作失败'
}

export function ConductedCalibrationWorkspace({
  labId,
  onBusyChange,
}: {
  labId: string
  onBusyChange?: (busy: boolean) => void
}) {
  const cache = useQueryClient()
  const [selectedId, setSelectedId] = useState<string | null>(null)
  const [revokeReason, setRevokeReason] = useState('')
  const [registerBusy, setRegisterBusy] = useState(false)

  const wiring = useQuery({
    queryKey: ['conducted-maintenance', labId],
    queryFn: async () => (await client.get<ConductedWiringState>(`/road-test/conducted/labs/${labId}/wiring`)).data,
    retry: false,
  })
  const topologyId = wiring.data?.topology_id ?? null
  const topology = useQuery({
    queryKey: ['conducted-rf-topology', topologyId],
    enabled: !!topologyId,
    queryFn: async () => {
      const response = await client.get<components['schemas']['NetworkTopology']>(`/road-test/topologies/${topologyId}`)
      return { ...response.data, digest: response.headers['x-wiring-digest'] }
    },
    retry: false,
  })
  const records = useQuery({
    queryKey: ['vrt-calibrations'],
    queryFn: fetchConductedCalibrations,
    retry: false,
  })

  const revoke = useMutation({
    mutationFn: ({ id, reason }: { id: string; reason: string }) => revokeConductedCalibration(id, reason),
    onSuccess: async (_data, { id }) => {
      setRevokeReason('')
      await Promise.all([
        cache.invalidateQueries({ queryKey: ['vrt-calibrations'] }),
        cache.invalidateQueries({ queryKey: ['vrt-calibration', id] }),
        cache.invalidateQueries({ queryKey: ['vrt-prepare'] }),
      ])
    },
  })

  const busy = revoke.isPending || registerBusy
  useOperationalLabSwitchGuard('conducted-calibration-workspace', busy ? '传导校准写操作尚未确认结束' : null)
  useEffect(() => {
    onBusyChange?.(busy)
    return () => { onBusyChange?.(false) }
  }, [busy, onBusyChange])

  const selectedRecord = (records.data ?? []).find((r) => r.id === selectedId) ?? null
  const graph = topology.data
  const devices = graph ? [graph.base_station, graph.channel_emulator, graph.dut] : []
  const deviceName = (id: string) => devices.find((d) => d.device_id === id)?.name || id
  const changes = wiring.data?.changes ?? []

  return (
    <Paper p="md" withBorder data-testid="conducted-calibration-workspace">
      <Stack gap="md">
        <Group justify="space-between" align="center" wrap="wrap">
          <div>
            <Title order={4}>传导直连逐端口校准工作台</Title>
            <Text size="xs" c="dimmed">
              查看当前实验室的传导直连接线与换线复校范围，登记、下载或撤销已有实测报告。登记不启动采集。
              如需演练，请在「测试管理 → 虚拟路测 → 传导测试准备」选择模拟仪器和 LTE B41 两发两收设备工程，再点「模拟端口校准」。演练不用于现场补偿。
            </Text>
          </div>
          <Group gap="xs">
            <Badge variant="light" color={topologyId ? 'blue' : 'orange'}>
              {topologyId ? `已绑定传导拓扑 · ${topologyId.slice(0, 8)}` : '未绑定传导直连接线'}
            </Badge>
            <Badge variant="light" color={records.isError ? 'red' : 'gray'}>
              {records.isLoading
                ? '报告读取中'
                : records.isError
                  ? '报告读取失败'
                  : `已登记报告 ${records.data?.length ?? 0} 份`}
            </Badge>
          </Group>
        </Group>

        {wiring.isError && <Alert color="red">读取当前实验室传导直连接线失败：{errorMessage(wiring.error)}</Alert>}
        {topology.isError && <Alert color="red">读取传导拓扑详情失败：{errorMessage(topology.error)}</Alert>}

        {wiring.isSuccess && !topologyId && (
          <Alert color="yellow" title="当前实验室尚未配置传导直连接线">
            请先前往「实验室配置 → 射频拓扑 → 传导直连接线」选择并保存当前实验室的直连拓扑；保存后此处将列出端口连接与换线复校影响范围。你仍可在下方登记或查阅已审核的逐端口校准报告。
          </Alert>
        )}

        {graph && (
          <Stack gap="xs">
            <Group justify="space-between" align="center">
              <Text size="sm" fw={600}>
                当前传导直连接线：{graph.name}（修订 {wiring.data?.revision ?? '未知'}）
              </Text>
              <Text size="xs" c="dimmed">共 {graph.connections.length} 条物理连线</Text>
            </Group>
            <Table striped highlightOnHover>
              <Table.Thead>
                <Table.Tr>
                  <Table.Th>起点设备</Table.Th>
                  <Table.Th>起点端口</Table.Th>
                  <Table.Th>终点设备</Table.Th>
                  <Table.Th>终点端口</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {graph.connections.map((c) => (
                  <Table.Tr key={c.connection_id}>
                    <Table.Td>{deviceName(c.source_device_id)}</Table.Td>
                    <Table.Td>{c.source_port}</Table.Td>
                    <Table.Td>{deviceName(c.target_device_id)}</Table.Td>
                    <Table.Td>{c.target_port}</Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          </Stack>
        )}

        {changes.length > 0 && (
          <Stack gap={4}>
            <Text size="sm" fw={600}>近期换线与需复校路径</Text>
            {changes.slice().reverse().map((item, idx) => (
              <Text key={`${item.changed_at}-${idx}`} size="xs" c="dimmed">
                {item.changed_at} · 新电缆 {item.new_cable} · 涉及发射→接收路径：
                {item.paths.map((p) => `${p.tx}→${p.rx}`).join('、')}
              </Text>
            ))}
          </Stack>
        )}

        <Stack gap="xs">
          <Text size="sm" fw={600}>逐端口校准报告登记与查阅</Text>
          <ConductedCalibration
            value={selectedId}
            onSelect={(next) => {
              setSelectedId(next)
              setRevokeReason('')
              revoke.reset()
            }}
            disabled={busy}
            onBusyChange={setRegisterBusy}
          />
        </Stack>

        {selectedRecord && !selectedRecord.revoked_at && (
          <Paper p="sm" withBorder bg="gray.0">
            <Stack gap="xs">
              <Text size="sm" fw={600}>撤销当前选中的校准记录（{selectedRecord.report_number}）</Text>
              <TextInput
                label="撤销原因"
                placeholder="例如：已更换接收口电缆或发现原始读数有误"
                value={revokeReason}
                onChange={(e) => setRevokeReason(e.currentTarget.value)}
                disabled={busy}
              />
              <Group>
                <Button
                  size="xs"
                  color="red"
                  variant="light"
                  loading={revoke.isPending}
                  disabled={!revokeReason.trim() || busy}
                  onClick={() => revoke.mutate({ id: selectedRecord.id, reason: revokeReason.trim() })}
                >
                  确认撤销该记录
                </Button>
              </Group>
              {revoke.isError && <Alert color="red">{errorMessage(revoke.error)}</Alert>}
            </Stack>
          </Paper>
        )}
      </Stack>
    </Paper>
  )
}
