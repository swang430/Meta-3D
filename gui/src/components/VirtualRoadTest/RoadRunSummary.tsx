import { Stack, Text } from '@mantine/core'
import { formatVrtNumber } from './vrtNumber'
import type { ConductedPreparation, OtaPreparation } from '../../types/roadTest'

import { describeTraffic } from './roadTraffic'

export function RoadRunSummary({ snapshot }: {
  snapshot: ConductedPreparation | OtaPreparation
}) {
  const settings = snapshot.test_settings
  const playback = snapshot.playback
  const preset = snapshot.scenario_snapshot
  const traffic = settings?.traffic ?? preset?.traffic
  const targets = settings?.kpi_definitions ?? preset?.kpi_definitions
  return <Stack gap={3}>
    {snapshot.road_project && <>
      <Text style={{ overflowWrap: 'anywhere' }}>道路工程 {playback?.project_name || '名称未知'} · 工程版本 {snapshot.road_project.version}</Text>
      <Text size="sm" style={{ overflowWrap: 'anywhere' }}>工程包 SHA-256 {playback?.package_sha256 || '未知'}</Text>
      {playback?.time_source === 'operator_constant_speed' && <Text>播放时间依据：假定恒速{playback.speed_m_s != null && playback.speed_m_s > 0 ? ' ' + formatVrtNumber(playback.speed_m_s) + ' m/s' : '（速度未记录）'}推算，并非原始车速。</Text>}
      {playback?.time_source === 'operator_segment_durations' && <Text>播放时间依据：操作员提供的逐段时长。</Text>}
      {playback?.time_source && ['FRAME.TIME_SECONDS', 'FRAME.TIME_S', 'meta.rtSampleTimesSeconds',
        'meta.lauraycsPlatform.rtSampleTimesSeconds', 'compute-link-plan.manifest.json:rtSampleTimesSeconds']
        .includes(playback.time_source) && <Text>播放时间依据：原始帧时间（{playback.time_source}）。</Text>}
      {playback?.time_source && ['meta.rtSampleIntervalSeconds', 'meta.lauraycsPlatform.rtSampleIntervalSeconds']
        .includes(playback.time_source) && <Text>播放时间依据：原始帧间隔（{playback.time_source}）。</Text>}
      {playback?.source_kind==='standard_cdl_conducted' && playback.model_settings ? <>
        {!playback.model_settings.ray_angles && <Text>历史工程未记录生成时的子径偏移表，无法从原包复核该表。</Text>}
        <Text>标准 CDL-C 端口信道：{playback.model_settings.standard}。目标均方根时延扩展 {playback.model_settings.delay_spread_ns} ns（{playback.model_settings.delay_spread_source}）；车速 {formatVrtNumber(playback.model_settings.speed_kmh)} km/h，工程时长 {formatVrtNumber(playback.model_settings.duration_s)} 秒，种子 {playback.model_settings.seed}。</Text>
        <Text>每路 {playback.response_count} 个响应，更新率 {playback.rate_hz} Hz。{playback.model_settings.power_reference}。</Text>
      </> : <Text>工程登记的源帧数 {playback?.source_frames == null ? '未知' : playback.source_frames + ' 帧'}</Text>}
    </>}
    {(settings?.terminal_protocol || preset?.network?.terminal_protocol) && <Text>终端协议说明 {settings?.terminal_protocol || preset?.network?.terminal_protocol}</Text>}
    {preset?.network && <Text>本次网络 {settings?.expected_network ?? preset.network.type} · {settings?.band ?? preset.network.band} · {settings?.bandwidth_mhz ?? preset.network.bandwidth_mhz} MHz</Text>}
    {settings?.center_frequency_mhz != null && <Text>本次申请中心频率 {settings.center_frequency_mhz} MHz</Text>}
    <Text>核对用中心频率 {snapshot.operating_frequency_mhz == null ? '未登记' : snapshot.operating_frequency_mhz + ' MHz'}</Text>
    <Text>业务目标 {describeTraffic(traffic)}</Text>
    {targets?.map((target, index) => <Text key={index}>指标目标 {target.kpi_type} · {target.target_value} {target.unit}
      {target.percentile != null && ' · 第 ' + target.percentile + ' 百分位'}
      {target.threshold_min != null && ' · 下限 ' + target.threshold_min + ' ' + target.unit}
      {target.threshold_max != null && ' · 上限 ' + target.threshold_max + ' ' + target.unit}
    </Text>)}
  </Stack>
}
