import { formatVrtNumber } from './vrtNumber'
import { RoadRunSummary } from './RoadRunSummary'
import { Alert, Badge, Group, Stack, Table, Text } from '@mantine/core'
import type { OtaPreparation } from '../../types/roadTest'

const CHECK_STATUS = {
  passed: { label: '已通过', color: 'green' },
  pending: { label: '待核对', color: 'gray' },
  blocked: { label: '未通过', color: 'red' },
} as const

export function OtaSetup({ snapshot }: { snapshot: OtaPreparation }) {
  const calibration = snapshot.calibration
  const deviceFile = snapshot.channel_reference?.kind === 'smu' || snapshot.asset?.mock_only === false
  return <Stack gap="xs">
    <Text fw={600}>{deviceFile ? '辐射测试（设备工程）' : '辐射测试（模拟硬件）'} · {snapshot.ready ? (snapshot.asset?.kind === 'standard_cdl' && !snapshot.asset.sha256 ? '可以生成标准 CDL 波形' : '准备检查已通过') : (snapshot.pending_checks?.length && !snapshot.reasons.length ? '待核对' : '准备检查尚未通过')}</Text>
    <Alert color="orange">{deviceFile ? '此设备工程可以核对准备条件。真实暗室场、功率、校准与安全停发待现场验收。' : '本次使用模拟设备，测量不计入正式测试结论。真实暗室场、功率、校准与安全停发另行现场验收。'}</Alert>
    {!!snapshot.adaptation_checks?.length && <Stack gap={4}>
      <Text fw={600} size="sm">暗室适配复验</Text>
      {snapshot.adaptation_checks.map(item => {
        const meta = CHECK_STATUS[item.status] ?? CHECK_STATUS.pending
        return <Group key={item.key} gap="xs" wrap="nowrap">
          <Badge size="sm" color={meta.color} variant="light">{meta.label}</Badge>
          <Text size="sm" fw={500}>{item.label}：</Text>
          <Text size="sm" c={item.status === 'blocked' ? 'red' : undefined}>{item.detail}</Text>
        </Group>
      })}
    </Stack>}
    <Text>场景版本 {snapshot.scenario_version || '未知'} · 实验室 {snapshot.lab_name || '尚未选择'} · 暗室 {snapshot.chamber?.name || '尚未选择'}</Text>
    {(snapshot.dut_profile_snapshot || snapshot.sim_profile_snapshot) && (
      <Text size="sm">
        {snapshot.dut_profile_snapshot ? `被测设备（DUT）：${snapshot.dut_profile_snapshot.name}${snapshot.dut_profile_snapshot.model_name ? `（${snapshot.dut_profile_snapshot.model_name}）` : ''}` : ''}
        {snapshot.dut_profile_snapshot && snapshot.sim_profile_snapshot ? ' · ' : ''}
        {snapshot.sim_profile_snapshot ? `SIM 卡：${snapshot.sim_profile_snapshot.name}${snapshot.sim_profile_snapshot.imsi ? `（IMSI ${snapshot.sim_profile_snapshot.imsi}）` : ''}` : ''}
      </Text>
    )}
    <Text size="sm" style={{ overflowWrap: 'anywhere' }}>场景内容摘要（SHA-256） {snapshot.scenario_sha256}</Text>
    <Text>本次测试区目标场强 {snapshot.target_field_v_m == null ? '未指定' : snapshot.target_field_v_m+' V/m（仅记录）'}</Text>
    <RoadRunSummary snapshot={snapshot} />
    {snapshot.playback && <Text>源轨迹时长 {snapshot.playback.source_duration_s == null ? '未核验' : formatVrtNumber(snapshot.playback.source_duration_s)+' 秒'} · 播放时长 {snapshot.playback.duration_s == null ? '未核验' : formatVrtNumber(snapshot.playback.duration_s)+' 秒'}</Text>}
    {snapshot.asset?.kind === 'standard_cdl' && <Text>标准模型 {snapshot.asset.model} · {snapshot.asset.condition} {snapshot.asset.tx_count ? snapshot.asset.tx_count+" 个发射口" : ""} · 保存时生成暗室探头 ASC，启动时由模拟驱动加载。校准在此仅核对模拟登记范围。</Text>}
    {snapshot.asset && <Stack gap={4}>
      <Text style={{ overflowWrap: 'anywhere' }}>{snapshot.asset.mock_only ? 'OTA 模拟工程' : 'OTA 设备工程'} {snapshot.asset.name} · {snapshot.asset.sha256 ? '文件摘要（SHA-256） ' + snapshot.asset.sha256 : '等待生成波形'}</Text>
      {snapshot.asset.links?.map(link => <Text key={link.file} size="xs" style={{ overflowWrap: 'anywhere' }}>{link.file} · {link.sha256}</Text>)}
    </Stack>}
    {snapshot.probe_mapping?.length > 0 && <Table><Table.Thead><Table.Tr>
      {['探头编号', '仿真器输出端口', '极化', '方位角 / 仰角 / 半径'].map(label => <Table.Th key={label}>{label}</Table.Th>)}
    </Table.Tr></Table.Thead><Table.Tbody>{snapshot.probe_mapping.map(probe => <Table.Tr key={probe.probe_id}>
      <Table.Td style={{ overflowWrap: 'anywhere' }}>{probe.probe_id}</Table.Td><Table.Td>{probe.output_port}</Table.Td>
      <Table.Td>{probe.polarization}</Table.Td><Table.Td>{probe.position.azimuth}° / {probe.position.elevation}° / {probe.position.radius} m</Table.Td>
    </Table.Tr>)}</Table.Tbody></Table>}
    {snapshot.system_route_calibration && <Alert color={snapshot.system_route_calibration.available ? 'blue' : 'yellow'} variant="light">
      <Stack gap={4}>
        <Text size="sm" fw={500}>
          系统校准核对（{snapshot.system_route_calibration.topology_name ?? '当前启用拓扑'} · 中心频点 {snapshot.system_route_calibration.frequency_mhz} MHz）：
        </Text>
        <Text size="xs">
          • 中心频点覆盖：{snapshot.system_route_calibration.covered_routes}/{snapshot.system_route_calibration.total_routes} 路
          {(snapshot.system_route_calibration.center_frequency_covered ?? snapshot.system_route_calibration.available)
            ? '（中心频点已覆盖）'
            : '（存在缺口，请前往「系统校准」补齐）'}
          {snapshot.system_route_calibration.sources.length ? ` · 来源：${snapshot.system_route_calibration.sources.join('、')}` : ''}
        </Text>
        <Text size="xs">
          • 带宽覆盖：{snapshot.system_route_calibration.bandwidth_verified
            ? '已核对'
            : (snapshot.system_route_calibration.band_min_mhz != null && snapshot.system_route_calibration.band_max_mhz != null
                ? `${snapshot.system_route_calibration.band_min_mhz}–${snapshot.system_route_calibration.band_max_mhz} MHz 待核对`
                : '待核对')}
        </Text>
        <Text size="xs">
          • 测试区直径：{snapshot.system_route_calibration.quiet_zone_verified
            ? '已核对'
            : (snapshot.system_route_calibration.quiet_zone_diameter_m != null
                ? `${snapshot.system_route_calibration.quiet_zone_diameter_m} m 待核对`
                : '待核对')}
        </Text>
      </Stack>
    </Alert>}
    {calibration && (calibration.source === 'system_route_calibration'
      ? <Text>已采用系统校准（{calibration.topology_name ?? '启用拓扑'} · {calibration.frequency_mhz} MHz）：覆盖 {calibration.covered_routes}/{calibration.total_routes} 路{calibration.sources?.length ? `（${calibration.sources.join('、')}）` : ''}</Text>
      : <Text>校准范围（{calibration.mock_only ? '仅模拟' : '资格待核验'}）：{calibration.frequency_min_mhz}–{calibration.frequency_max_mhz} MHz，
          带宽 {calibration.bandwidth_mhz} MHz，测试区域直径 {calibration.quiet_zone_diameter_m} m；有效至 {calibration.valid_until}</Text>)}
    {snapshot.pending_checks?.map(reason=><Text key={reason} c="dimmed">{reason}</Text>)}
    {snapshot.reasons?.map((reason, index) => <Text c="red" key={index}>{reason}</Text>)}
  </Stack>
}
