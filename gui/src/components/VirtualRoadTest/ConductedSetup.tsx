import { formatVrtNumber } from './vrtNumber'
import { RoadRunSummary } from './RoadRunSummary'
import { CmwSourceSummary } from './CmwLteNetworkImport'
import { Stack, Table, Text } from '@mantine/core'
import { CalibrationDetails, RehearsalDetails } from './ConductedCalibration'
import type { ConductedPreparation } from '../../types/roadTest'

export function ConductedSetup({ snapshot }: { snapshot: ConductedPreparation }) {
  const check = snapshot.binding?.real_preflight?.calibration
  return <Stack gap="xs">
    {snapshot.wiring_notes?.map(note => <Text key={note}>{note}</Text>)}
    <Text fw={600}>{snapshot.binding?.execution_mode === 'simulated' ? '传导测试（模拟硬件）'
      : snapshot.binding?.execution_mode === 'real' ? '传导测试（已绑定真实信道仿真器）' : '信道仿真器绑定待确认'}</Text>
    <Text>{snapshot.ready ? '准备检查已通过' : '准备检查尚未通过'}</Text>
    {snapshot.binding?.execution_mode === 'simulated' && snapshot.binding.simulated_device_project && <Text>模拟仪器使用下列设备工程的登记信息和所选传导拓扑。不连接现场仪器，不播放实物波形；模拟窗口不计入实测指标。</Text>}
    {snapshot.binding?.execution_mode === 'simulated' && snapshot.asset?.mock_only && <Text>八路输入来自模拟清单，执行要求基站和信道仿真器均使用模拟驱动。模拟测量不计入正式测试结论。</Text>}
    <Text>场景版本 {snapshot.scenario_version || '未知'} · 实验室 {snapshot.lab_name || '尚未选择'}</Text>
    {(snapshot.dut_profile_snapshot || snapshot.sim_profile_snapshot) && (
      <Text size="sm">
        {snapshot.dut_profile_snapshot ? `被测设备（DUT）：${snapshot.dut_profile_snapshot.name}${snapshot.dut_profile_snapshot.model_name ? `（${snapshot.dut_profile_snapshot.model_name}）` : ''}` : ''}
        {snapshot.dut_profile_snapshot && snapshot.sim_profile_snapshot ? ' · ' : ''}
        {snapshot.sim_profile_snapshot ? `SIM 卡：${snapshot.sim_profile_snapshot.name}${snapshot.sim_profile_snapshot.imsi ? `（IMSI ${snapshot.sim_profile_snapshot.imsi}）` : ''}` : ''}
      </Text>
    )}
    {snapshot.playback && <Text>{snapshot.playback.source_kind!=='standard_cdl_conducted' && '源轨迹时长 '+(snapshot.playback.source_duration_s == null ? '未核验' : formatVrtNumber(snapshot.playback.source_duration_s)+' 秒')+' · '}本次播放从起点开始，共 {formatVrtNumber(snapshot.playback.duration_s)} 秒（整段依据为{snapshot.playback.duration_source}）。</Text>}
    <RoadRunSummary snapshot={snapshot} />
    {snapshot.binding?.project_working_point && <Text>设备工程登记：{snapshot.binding.project_working_point.center_frequency_hz / 1e6} MHz，工程带宽 {snapshot.binding.project_working_point.bandwidth_mhz} MHz。</Text>}
    <CmwSourceSummary snapshot={snapshot} />
    {snapshot.scenario_sha256 && <Text size="sm" style={{ overflowWrap: 'anywhere' }}>场景内容摘要（SHA-256） {snapshot.scenario_sha256}</Text>}
    {snapshot.asset && <Text style={{ overflowWrap: 'anywhere' }}>{snapshot.asset.mock_only ? '八路模拟输入清单' : '工程'} {snapshot.asset.name} {snapshot.asset.instrument_path}<br/>文件摘要（SHA-256） {snapshot.asset.sha256}</Text>}
    {Array.isArray(snapshot.port_mapping) && snapshot.port_mapping.length > 0 && <Table><Table.Thead><Table.Tr>
      {['基站发射端口', '仿真器输入', '仿真器输出', '接收端口'].map(title => <Table.Th key={title}>{title}</Table.Th>)}
    </Table.Tr></Table.Thead><Table.Tbody>{snapshot.port_mapping.map(p => <Table.Tr key={p.tx + '-' + p.rx}>
      {[p.tx,p.input_port,p.output_port,p.rx].map((v,i) => <Table.Td key={i}>{v}</Table.Td>)}
    </Table.Tr>)}</Table.Tbody></Table>}
    {snapshot.simulated_calibration && <Stack gap="xs">
      <Text fw={600}>本次引用的模拟端口演练：{snapshot.simulated_calibration.id}</Text>
      <Text style={{overflowWrap:'anywhere'}}>演练摘要（SHA-256）：{snapshot.simulated_calibration.sha256}</Text>
      <Text>仅保留演练依据，不调整功率，不参与正式判定。</Text>
      <RehearsalDetails data={snapshot.simulated_calibration} />
    </Stack>}
    {snapshot.calibration?.mock_only && <Stack gap={2}>
      <Text fw={600}>逐端口模拟校准参考</Text>
      <Text>{snapshot.calibration.frequency_mhz} MHz · {snapshot.calibration.bandwidth_mhz} MHz · 采用本次接线登记的线损，仅供模拟，未进行实测或现场补偿。</Text>
      {snapshot.calibration.ports.map(row => <Text key={row.tx+'-'+row.rx}>发 {row.tx} → 输入 {row.input_port}（{row.tx_cable}，{row.tx_loss_db ?? '未登记'} dB），输出 {row.output_port} → 收 {row.rx}（{row.rx_cable}，{row.rx_loss_db ?? '未登记'} dB）</Text>)}
    </Stack>}
    {snapshot.diagnostic && snapshot.binding?.real_preflight?.diagnostic_power?.estimates?.map(row =>
      <Text key={row.port}>OUT{row.port} 峰值实测 {row.output_peak_dbm} dBm，扣除实测线损 {row.measured_loss_db} dB：
        RX{row.port} 峰值推算 {row.estimated_rx_peak_dbm} dBm（非终端实测，不计入功率保护或正式结论）。</Text>)}
    {snapshot.binding?.receiver_power_plan && <Stack gap={2}>
      <Text>接收插口功率预测，所有端口和帧使用同一偏移 {snapshot.binding.receiver_power_plan.common_offset_db.toFixed(2)} dB。</Text>
      {snapshot.binding.receiver_power_plan.predictions.filter(row=>row.frame===snapshot.binding!.receiver_power_plan!.reference_frame).map(row=>
        <Text key={row.rx}>源帧 {row.frame}，源端口 {row.rx} → 实物插口 {row.physical_rx}：参考目标（实测依据见校准） {row.target_dut_dbm?.toFixed(2) ?? '未核验'} dBm，
          仿真器输出口 {row.output_port ?? "未核验"} 目标 {row.f64_connector_target_dbm?.toFixed(2) ?? '未核验'} dBm。设定回读与本次插口实测待取得。</Text>)}
    </Stack>}
    {snapshot.binding?.real_preflight?.diagnostic_power_policy === 'not_evaluated'
      ? <Text>传导诊断按所选拓扑执行，不核验端口功率，不作正式判定。</Text>
      : snapshot.binding?.execution_mode === "real" && !check?.id && <Text>本次执行未记录现场逐端口校准。</Text>}
    {snapshot.pending_checks?.map(reason => <Text c="dimmed" key={reason}>{reason}</Text>)}
    {check && !snapshot.diagnostic && <CalibrationDetails check={check} />}
    {Array.isArray(snapshot.reasons) && snapshot.reasons.filter(message => !check?.reasons.includes(message)).map(message => <Text c="red" key={message}>{message}</Text>)}
  </Stack>
}
