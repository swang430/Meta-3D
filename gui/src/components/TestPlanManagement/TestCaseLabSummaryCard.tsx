import { Alert, Badge, Group, Loader, Paper, Stack, Text } from '@mantine/core'
import { useQuery } from '@tanstack/react-query'
import apiClient from '../../api/client'
import { fetchRouteCalibrationAvailability, type LabProfileSummary } from '../../api/labProfileService'
import { switchTopologyService, type SwitchTopology } from '../../api/switchTopologyService'
import { loadTopologyLibrary } from '../../features/TopologyEditor/topologyLibraryState'

function pickActiveTopology(items: SwitchTopology[], chamberId: string): SwitchTopology | undefined {
  const active = items.filter((g) => g.id && g.chamber_id === chamberId && g.is_active)
  if (!active.length) return undefined
  const ts = (g: SwitchTopology) => Date.parse(g.updated_at ?? g.created_at ?? '') || 0
  return [...active].sort((a, b) => ts(b) - ts(a))[0]
}

export function TestCaseLabSummaryCard({
  labProfileId,
  switchModeId,
  frequencyMhz,
}: {
  labProfileId: string | null
  switchModeId?: string | null
  frequencyMhz?: number | null
}) {
  const profile = useQuery({
    queryKey: ['testcase-lab-summary-profile', labProfileId],
    enabled: Boolean(labProfileId),
    queryFn: async () =>
      (await apiClient.get<LabProfileSummary & { instrument_bindings?: unknown[] }>(`/lab-profiles/${labProfileId}`)).data,
    retry: false,
  })

  const chamberId = profile.data?.chamber_config_id ?? null

  const topologies = useQuery({
    queryKey: ['testcase-lab-summary-topologies', labProfileId, chamberId],
    enabled: Boolean(labProfileId && chamberId),
    queryFn: () =>
      loadTopologyLibrary((skip, limit) =>
        switchTopologyService.getTopologies(labProfileId!, undefined, skip, limit),
      ),
    retry: false,
  })

  const activeTopology = chamberId && topologies.data ? pickActiveTopology(topologies.data, chamberId) : undefined
  const resolvedMode =
    (switchModeId && switchModeId.trim()) ||
    activeTopology?.operating_modes.find((m) => m.id !== 'calibration')?.id ||
    'mimo_ota'

  const validFreq = typeof frequencyMhz === 'number' && Number.isFinite(frequencyMhz) && frequencyMhz > 0
  const availability = useQuery({
    queryKey: ['testcase-lab-summary-availability', labProfileId, resolvedMode, frequencyMhz],
    enabled: Boolean(labProfileId && chamberId && validFreq),
    queryFn: () => fetchRouteCalibrationAvailability(labProfileId!, resolvedMode, frequencyMhz!),
    retry: false,
  })

  if (!labProfileId) {
    return (
      <Paper p="sm" withBorder bg="gray.0" data-testid="testcase-lab-summary">
        <Text size="xs" c="dimmed">
          当前用例未绑定特定实验室；执行时系统要求仅有唯一活动实验室，绑定后可在此直接预览该实验室的仪表、暗室、启用拓扑与目标频点校准覆盖。
        </Text>
      </Paper>
    )
  }

  const bindings = Array.isArray(profile.data?.instrument_bindings) ? profile.data.instrument_bindings : []

  return (
    <Paper p="sm" withBorder bg="gray.0" data-testid="testcase-lab-summary">
      <Stack gap={6}>
        <Group justify="space-between" align="center" wrap="wrap">
          <Text size="xs" fw={600}>当前实验室生效配置摘要（只读预览）</Text>
          {profile.isLoading && <Loader size="xs" />}
        </Group>

        {profile.isError && (
          <Alert color="red" variant="light" py={6}>
            读取实验室配置失败：{profile.error instanceof Error ? profile.error.message : '未知错误'}
          </Alert>
        )}

        {profile.isSuccess && (
          <>
            <Group gap="xs" wrap="wrap">
              <Badge size="sm" variant="light" color={bindings.length ? 'blue' : 'orange'}>
                仪表绑定 {bindings.length} 台
              </Badge>
              <Badge size="sm" variant="light" color={chamberId ? 'teal' : 'gray'}>
                {chamberId ? `已绑定暗室 · ${chamberId.slice(0, 8)}` : '未绑定暗室（仅传导适用）'}
              </Badge>
              {chamberId && (
                topologies.isLoading ? (
                  <Badge size="sm" variant="light" color="gray">拓扑读取中</Badge>
                ) : topologies.isError ? (
                  <Badge size="sm" variant="light" color="red">拓扑读取失败</Badge>
                ) : activeTopology ? (
                  <Badge size="sm" variant="light" color="green">
                    启用拓扑：{activeTopology.name}（修订 {activeTopology.revision}）
                  </Badge>
                ) : (
                  <Badge size="sm" variant="light" color="orange">当前暗室无启用拓扑</Badge>
                )
              )}
            </Group>

            {chamberId && validFreq && (
              availability.isLoading ? (
                <Text size="xs" c="dimmed">正在核对 {frequencyMhz} MHz（模式 {resolvedMode}）校准来源…</Text>
              ) : availability.isError ? (
                <Text size="xs" c="red">目标频点校准来源查询失败，执行时将重新核对。</Text>
              ) : availability.data ? (
                <Text size="xs" c={availability.data.all_chains_have_sources ? 'blue' : 'orange'}>
                  {frequencyMhz} MHz（模式 {resolvedMode}）校准来源：
                  {availability.data.all_chains_have_sources ? '目标链均有来源' : '存在缺口或无解析链'}（
                  {availability.data.covered_chain_count}/{availability.data.required_chain_count} 条）；
                  只读预览不代表正式资格，执行时重新核对并冻结。
                </Text>
              ) : null
            )}
          </>
        )}
      </Stack>
    </Paper>
  )
}
