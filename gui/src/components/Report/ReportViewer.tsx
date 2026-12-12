import { OtaSetup } from '../VirtualRoadTest/OtaSetup'
import { ConductedSetup } from '../VirtualRoadTest/ConductedSetup'
import { ExecutionObservations } from '../VirtualRoadTest/ExecutionObservations'
/**
 * Unified Report Viewer Component
 *
 * Display detailed report with scenario info, step configs, KPI summary, phase results, and events
 * Can be used by both test plan management and virtual road test modules
 */

import { ModelInput, SimulationTimeline } from '../VirtualRoadTest/SimulationTimeline'
import { formatVrtNumber } from '../VirtualRoadTest/vrtNumber'
import { roadReportContent } from '../VirtualRoadTest/roadReportContent'
import { CopyableId } from '../CopyableId'
import { useQuery } from '@tanstack/react-query'
import {
  Stack,
  Text,
  Badge,
  Card,
  SimpleGrid,
  Timeline,
  Table,
  Group,
  Alert,
  Loader,
  Center,
  ThemeIcon,
  Divider,
  Accordion,
  Code,
  Tabs,
} from '@mantine/core'
import { parseServerDateTime } from '../../utils/datetime'
import {
  IconCheck,
  IconX,
  IconClock,
  IconAlertCircle,
  IconArrowsExchange,
  IconAntenna,
  IconActivity,
  IconNetwork,
  IconMapPin,
  IconSettings,
  IconReportAnalytics,
  IconListDetails,
  IconChartLine,
  IconMap,
  IconTerminal2,
} from '@tabler/icons-react'
import { fetchReport } from '../../api/reportService'
import type { ExecutionEvidenceOutcome, ReportCalibrationRevocationImpact } from '../../types/api'
import type { ReportContentData } from '../../types/report'
import { ChartsTab } from './ChartsTab'
import { CalibrationAuditExport } from './CalibrationAuditExport'
import { TrajectoryMapTab } from './TrajectoryMapTab'

interface Props {
  /** Report ID to fetch from API */
  reportId?: string
  /** Direct content data (if already available) */
  contentData?: ReportContentData
  /** Report title override */
  title?: string
}

const MODE_LABELS: Record<string, string> = {
  digital_twin: '数字孪生',
  conducted: '传导测试',
  ota: 'OTA测试',
}

const RESULT_CONFIG = {
  passed: { color: 'green', label: '通过', icon: IconCheck },
  failed: { color: 'red', label: '失败', icon: IconX },
  pending: { color: 'blue', label: '等待中', icon: IconClock },
  incomplete: { color: 'yellow', label: '未完成', icon: IconClock },
  // ⚠️ 跑完了但一条 KPI 都没有可信判决（P1-48）——
  //    跟「未完成」是两回事：那个是执行中断了，这个是执行跑完但结论无从判起。
  undetermined: { color: 'gray', label: '未判定', icon: IconClock },
}

const EVENT_ICONS: Record<string, typeof IconCheck> = {
  handover: IconArrowsExchange,
  beam_switch: IconAntenna,
  default: IconActivity,
}

/**
 * Unified Report Viewer
 * Supports two modes:
 * 1. Fetch by reportId from API
 * 2. Direct contentData passed as prop
 */
export function ReportViewer({ reportId, contentData, title }: Props) {
  const { data: report, isLoading, error } = useQuery({
    queryKey: ['report', reportId],
    queryFn: () => fetchReport(reportId!),
    enabled: !!reportId && !contentData,
  })

  // Use direct contentData or from API response
  const raw = contentData || report?.content_data
  const content = raw && !contentData && report?.road_test_execution_id ? roadReportContent(raw) : raw

  if (reportId && !contentData) {
    if (isLoading) {
      return (
        <Center py="xl">
          <Loader size="lg" />
          <Text ml="md" c="dimmed">加载报告...</Text>
        </Center>
      )
    }

    if (error) {
      return (
        <Alert icon={<IconAlertCircle size={16} />} title="加载失败" color="red">
          {(error as Error).message}
        </Alert>
      )
    }
  }

  if (!content) {
    return (
      <Alert icon={<IconAlertCircle size={16} />} title="无报告数据" color="gray">
        报告内容不可用
      </Alert>
    )
  }

  const outcome = contentData
    ? contentData.execution_evidence_outcome
    : report?.execution_evidence_outcome
  return (
    <Stack>
      {!contentData && report && !report.road_test_execution_id && report.test_execution_ids?.length === 1 &&
        <CalibrationAuditExport key={report.id} reportId={report.id} />}
      {(content.mode === 'digital_twin' || content.execution?.mode === 'digital_twin') && <Alert title="数字孪生模拟报告">
        模拟样本不参与正式性能判定。
        {content.twin_playback && <Text>播放时长 {formatVrtNumber(content.twin_playback.playback_s)} 秒 · 实际耗时 {formatVrtNumber(content.twin_playback.wall_time_s)} 秒
          {content.twin_playback.finish_reason && ' · ' + ({
            natural: '到达路线终点', manual: '主动补全剩余模拟样本', stopped: '已提前停止', interrupted: '服务中断，仅保留已保存进度',
          }[content.twin_playback.finish_reason] ?? '结束原因未知')}</Text>}
        <ModelInput input={content.simulation_input} />
        {content.simulation_timeline && <SimulationTimeline timeline={content.simulation_timeline}
          terminal={['completed','stopped','failed'].includes(content.execution?.status)} />}
      </Alert>}
      {content.ota_setup && <OtaSetup snapshot={content.ota_setup} />}
      {content.conducted_setup && <ConductedSetup snapshot={content.conducted_setup} />}
      {(content.execution?.mode === 'conducted' || content.conducted_setup || content.execution?.mode === 'ota' || content.ota_setup) &&
        <ExecutionObservations samples={content.observations || []} />}
    <ReportContent
      content={content}
      outcome={outcome}
      revocationImpact={contentData?undefined:report?.calibration_revocation_impact}
      title={title || report?.title}
    />
    </Stack>
  )
}

interface ReportContentProps {
  revocationImpact?: ReportCalibrationRevocationImpact | null
  content: ReportContentData
  outcome?: ExecutionEvidenceOutcome | null
  title?: string
}

function ReportContent({ content, outcome, title, revocationImpact }: ReportContentProps) {
  const resultConfig = revocationImpact?.status==='revoked'
    ? {color:'red',label:'校准来源已撤销 · 仅审计',icon:IconAlertCircle}
    : outcome?.compatibility_classification === 'invalid'
    ? { color: 'red', label: '证据无效 · 仅审计', icon: IconAlertCircle }
    : outcome?.completion_semantic === 'not_completed'
      ? { color: 'gray', label: '流程未完成 · 非正式', icon: IconClock }
    : outcome?.completion_semantic === 'diagnostic_completed'
      ? { color: 'yellow', label: '诊断完成 · 仅审计', icon: IconAlertCircle }
      : outcome?.completion_semantic === 'pipeline_completed'
        ? { color: 'gray', label: '流程完成 · 非有效测试结论', icon: IconClock }
        : RESULT_CONFIG[content.overall_result] || RESULT_CONFIG.incomplete
  const ResultIcon = resultConfig.icon
  const displayTitle = title || content.title || content.scenario?.name || '测试报告'

  return (
    <Stack gap="lg">
      {revocationImpact?.status==='revoked'&&<Alert color="red" title="停止交付，保留历史证据">
        <Text>原历史结论：{content.overall_result}。当前撤销影响独立核对，不改写原始数据；请由质量负责人核查。</Text>
        {revocationImpact.items.map((item,index)=><Text size="sm" key={index}>执行{item.execution_id} · 链{item.chain_id} · 来源{item.source_id}：{item.revocation.reason}（{item.revocation.revoked_at}）</Text>)}
        <Text size="xs">{revocationImpact.limitation} · 核对时间{revocationImpact.checked_at}</Text>
      </Alert>}
      {/* Header with Result */}
      <Card withBorder p="md" bg={`${resultConfig.color}.0`}>
        <Group justify="space-between" align="center">
          <div>
            <Text size="lg" fw={600}>{displayTitle}</Text>
            <Group gap="xs" mt={4}>
              {content.execution?.mode && (
                <Badge size="sm">{MODE_LABELS[content.execution.mode] || content.execution.mode}</Badge>
              )}
              <Badge size="sm" color={resultConfig.color} leftSection={<ResultIcon size={12} />}>
                {resultConfig.label}
              </Badge>
              {content.scenario?.category && (
                <Badge size="sm" variant="outline">{content.scenario.category}</Badge>
              )}
              <Badge size="sm" variant="light" color="gray">
                {content.source === 'road_test' ? '虚拟路测' : '测试计划'}
              </Badge>
            </Group>
            {content.description && (
              <Text size="sm" c="dimmed" mt="xs">{content.description}</Text>
            )}
          </div>
          <div style={{ textAlign: 'right' }}>
            {/* ⚠️ 后端在一条 KPI 都没有可信判决时返回 null（P1-48）——
                原来无条件渲染成 `null%`/`0%`，读者以为「一条都没过」，
                实际是**一条都没判**。 */}
            {outcome?.compatibility_classification === 'diagnostic' ||
            outcome?.compatibility_classification === 'invalid' ||
            content.pass_rate === null || content.pass_rate === undefined ? (
              <>
                <Text size="xl" fw={700} c="dimmed">—</Text>
                <Text size="xs" c="dimmed">通过率未判定</Text>
              </>
            ) : (
              <>
                <Text size="xl" fw={700} c={resultConfig.color}>
                  {content.pass_rate}%
                </Text>
                <Text size="xs" c="dimmed">{revocationImpact?.status==='revoked'?'历史通过率（非当前有效结果）':'通过率'}</Text>
              </>
            )}
          </div>
        </Group>
      </Card>

      <Card withBorder p="md" data-testid="calibration-traceability">
        <Text fw={600}>原执行校准来源追溯</Text>
        {!content.calibration_traceability ? (
          <Text c="dimmed">{content.conducted_setup?.simulated_calibration || content.conducted_setup?.calibration?.mock_only ? '本次逐端口模拟参考见传导接线明细。' : content.ota_setup?.calibration?.mock_only ? '本次模拟校准范围见暗室接线明细。' : '历史追溯未生成；不从当前配置补值。'}</Text>
        ) : <Stack gap="xs" mt="xs">
          <Text size="sm">执行频率：{content.calibration_traceability.execution_frequency_mhz ?? '未知'} MHz；来源：{content.calibration_traceability.provenance}；总状态：{content.calibration_traceability.status}</Text>
          <Text size="sm" c="dimmed">采用不等于认证；执行频率与来源覆盖分开记录。原始读数未内嵌，采集与交换索引仅为追溯指针，不代表附件可下载。</Text>
          {content.calibration_traceability.routes.map((route, index) => (
            <Card withBorder p="xs" key={`${route.chain_id}-${index}`}>
              <Text size="sm" fw={500}>{route.chain_id ?? '未知链'} · {route.application_state === 'applied' ? '已应用' : route.application_state === 'selected' ? '仅选择，未应用' : '应用未知'}</Text>
              <Text size="sm">来源类型：{route.source_kind ?? '未知'}；来源 ID：{route.source_id ?? '未知'}；认证状态：{route.certification_status ?? 'unknown'}</Text>
              <Text size="sm">来源频率/覆盖：{String(route.source_snapshot?.frequency_mhz ?? '未知')} MHz（不等同执行频率）</Text>
              <details>
                <summary>来源快照（原参考面、采集证据、前序及覆盖按原字段保留）</summary>
                <Code block>{JSON.stringify(route.source_snapshot ?? { status: 'unknown' }, null, 2)}</Code>
              </details>
            </Card>
          ))}
          {content.calibration_traceability.routes.length === 0 && <Text c="dimmed">无可关联逐链来源；保持未知。</Text>}
        </Stack>}
      </Card>

      {/* Tabs for different sections */}
      <Tabs defaultValue="overview">
        <Tabs.List>
          <Tabs.Tab value="overview" leftSection={<IconReportAnalytics size={14} />}>
            概览
          </Tabs.Tab>
          <Tabs.Tab value="config" leftSection={<IconNetwork size={14} />}>
            配置信息
          </Tabs.Tab>
          {content.step_configs && content.step_configs.length > 0 && (
            <Tabs.Tab value="steps" leftSection={<IconSettings size={14} />}>
              步骤参数
            </Tabs.Tab>
          )}
          <Tabs.Tab value="results" leftSection={<IconListDetails size={14} />}>
            执行过程
          </Tabs.Tab>
          {content.time_series && content.time_series.length > 0 && (
            <Tabs.Tab value="charts" leftSection={<IconChartLine size={14} />}>
              时间序列
            </Tabs.Tab>
          )}
          {content.source === 'road_test' && content.trajectory && content.trajectory.length > 0 && (
            <Tabs.Tab value="map" leftSection={<IconMap size={14} />}>
              路径地图
            </Tabs.Tab>
          )}
          {content.logs && content.logs.length > 0 && (
            <Tabs.Tab value="logs" leftSection={<IconTerminal2 size={14} />}>
              运行日志
            </Tabs.Tab>
          )}
        </Tabs.List>

        {/* Overview Tab */}
        <Tabs.Panel value="overview" pt="md">
          <OverviewTab content={content} />
        </Tabs.Panel>

        {/* Configuration Tab */}
        <Tabs.Panel value="config" pt="md">
          <ConfigurationTab content={content} />
        </Tabs.Panel>

        {/* Steps Tab */}
        {content.step_configs && content.step_configs.length > 0 && (
          <Tabs.Panel value="steps" pt="md">
            <StepsTab stepConfigs={content.step_configs} />
          </Tabs.Panel>
        )}

        {/* Results Tab */}
        <Tabs.Panel value="results" pt="md">
          <ResultsTab content={content} />
        </Tabs.Panel>

        {/* Charts Tab */}
        {content.time_series && content.time_series.length > 0 && (
          <Tabs.Panel value="charts" pt="md">
            <ChartsTab timeSeries={content.time_series} />
          </Tabs.Panel>
        )}

        {/* Map Tab */}
        {content.source === 'road_test' && content.trajectory && content.trajectory.length > 0 && (
          <Tabs.Panel value="map" pt="md">
            <TrajectoryMapTab
              trajectory={content.trajectory}
              baseStations={content.base_stations}
            />
          </Tabs.Panel>
        )}

        {/* Logs Tab */}
        {content.logs && content.logs.length > 0 && (
          <Tabs.Panel value="logs" pt="md">
            <LogsTab logs={content.logs} />
          </Tabs.Panel>
        )}
      </Tabs>
    </Stack>
  )
}

function OverviewTab({ content }: { content: ReportContentData }) {
  return (
    <Stack gap="md">
      {/* Summary Stats */}
      <SimpleGrid cols={4} spacing="md">
        <Card withBorder p="sm">
          <Text size="xs" c="dimmed" fw={500}>开始时间</Text>
          <Text size="sm">
            {content.execution?.start_time
              ? parseServerDateTime(content.execution.start_time).toLocaleString('zh-CN')
              : '-'}
          </Text>
        </Card>
        <Card withBorder p="sm">
          <Text size="xs" c="dimmed" fw={500}>结束时间</Text>
          <Text size="sm">
            {content.execution?.end_time
              ? parseServerDateTime(content.execution.end_time).toLocaleString('zh-CN')
              : '-'}
          </Text>
        </Card>
        <Card withBorder p="sm">
          <Text size="xs" c="dimmed" fw={500}>持续时间</Text>
          <Text size="sm">
            {content.source === 'road_test'
              ? formatVrtNumber(content.execution?.duration_s) + ' 秒'
              : content.execution?.duration_s ? `${Math.round(content.execution.duration_s)}s` : '-'}
          </Text>
        </Card>
        <Card withBorder p="sm">
          <Text size="xs" c="dimmed" fw={500}>执行ID</Text>
          {/* P1-39: 原来 slice(0,12) 截断且不可复制 —— 而日志过滤要**全长**,
              日志列表又显示前 8 位, 正好卡在「看得见但用不了」。改共享组件。 */}
          <CopyableId value={content.execution_id} head={12} size="sm" />
        </Card>
      </SimpleGrid>

      {/* KPI Summary Table */}
      <Divider label="KPI 指标汇总" labelPosition="center" />
      {content.kpi_summary ? <KPISummaryTable kpiSummary={content.kpi_summary} /> : <Text c="dimmed">此报告未提供通用 KPI 汇总；以下载报告原字段为准。</Text>}

      {/* Events */}
      {content.events && content.events.length > 0 && (
        <>
          <Divider label="关键事件" labelPosition="center" />
          <EventsList events={content.events} />
        </>
      )}
    </Stack>
  )
}

function ConfigurationTab({ content }: { content: ReportContentData }) {
  const hasConfig = content.network || content.environment || content.route ||
    (content.base_stations && content.base_stations.length > 0)

  if (!hasConfig) {
    return (
      <Alert color="gray" title="无配置信息">
        该报告没有关联的配置信息
      </Alert>
    )
  }

  return (
    <Stack gap="md">
      {/* Network Configuration */}
      {content.network && (
        <Card withBorder p="md">
          <Group gap="xs" mb="sm">
            <ThemeIcon size="sm" variant="light" color="blue">
              <IconNetwork size={14} />
            </ThemeIcon>
            <Text fw={500}>网络配置</Text>
          </Group>
          <SimpleGrid cols={3} spacing="md">
            <div>
              <Text size="xs" c="dimmed">网络类型</Text>
              <Text size="sm" fw={500}>{content.network.type}</Text>
            </div>
            <div>
              <Text size="xs" c="dimmed">频段</Text>
              <Text size="sm" fw={500}>{content.network.band}</Text>
            </div>
            <div>
              <Text size="xs" c="dimmed">带宽</Text>
              <Text size="sm" fw={500}>{content.network.bandwidth_mhz} MHz</Text>
            </div>
            <div>
              <Text size="xs" c="dimmed">双工模式</Text>
              <Text size="sm" fw={500}>{content.network.duplex_mode}</Text>
            </div>
            {content.network.scs_khz && (
              <div>
                <Text size="xs" c="dimmed">子载波间隔</Text>
                <Text size="sm" fw={500}>{content.network.scs_khz} kHz</Text>
              </div>
            )}
          </SimpleGrid>
        </Card>
      )}

      {/* Environment */}
      {content.environment && (
        <Card withBorder p="md">
          <Group gap="xs" mb="sm">
            <ThemeIcon size="sm" variant="light" color="green">
              <IconMapPin size={14} />
            </ThemeIcon>
            <Text fw={500}>环境配置</Text>
          </Group>
          <SimpleGrid cols={4} spacing="md">
            <div>
              <Text size="xs" c="dimmed">环境类型</Text>
              <Text size="sm" fw={500}>{content.environment.type}</Text>
            </div>
            <div>
              <Text size="xs" c="dimmed">信道模型</Text>
              <Text size="sm" fw={500}>{content.environment.channel_model}</Text>
            </div>
            <div>
              <Text size="xs" c="dimmed">天气</Text>
              <Text size="sm" fw={500}>{content.environment.weather}</Text>
            </div>
            <div>
              <Text size="xs" c="dimmed">交通密度</Text>
              <Text size="sm" fw={500}>{content.environment.traffic_density}</Text>
            </div>
          </SimpleGrid>
        </Card>
      )}

      {/* Route Info */}
      {content.route && (
        <Card withBorder p="md">
          <Group gap="xs" mb="sm">
            <ThemeIcon size="sm" variant="light" color="orange">
              <IconMapPin size={14} />
            </ThemeIcon>
            <Text fw={500}>路径信息</Text>
          </Group>
          <SimpleGrid cols={4} spacing="md">
            <div>
              <Text size="xs" c="dimmed">持续时间</Text>
              <Text size="sm" fw={500}>{content.source === 'road_test' ? formatVrtNumber(content.route.duration_s) : content.route.duration_s.toFixed(1)}s</Text>
            </div>
            <div>
              <Text size="xs" c="dimmed">总距离</Text>
              <Text size="sm" fw={500}>{(content.route.distance_m / 1000).toFixed(2)} km</Text>
            </div>
            <div>
              <Text size="xs" c="dimmed">航点数</Text>
              <Text size="sm" fw={500}>{content.route.waypoint_count}</Text>
            </div>
            {content.route.avg_speed_kmh != null && (
              <div>
                <Text size="xs" c="dimmed">平均速度</Text>
                <Text size="sm" fw={500}>{content.source === 'road_test' ? formatVrtNumber(content.route.avg_speed_kmh) : content.route.avg_speed_kmh} km/h</Text>
              </div>
            )}
          </SimpleGrid>
        </Card>
      )}

      {/* Base Stations */}
      {content.base_stations && content.base_stations.length > 0 && (
        <Card withBorder p="md">
          <Group gap="xs" mb="sm">
            <ThemeIcon size="sm" variant="light" color="violet">
              <IconAntenna size={14} />
            </ThemeIcon>
            <Text fw={500}>基站配置 ({content.base_stations.length})</Text>
          </Group>
          <Table>
            <Table.Thead>
              <Table.Tr>
                <Table.Th>ID</Table.Th>
                <Table.Th>名称</Table.Th>
                <Table.Th>发射功率</Table.Th>
                <Table.Th>天线配置</Table.Th>
                <Table.Th>天线高度</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {content.base_stations.map((bs) => (
                <Table.Tr key={bs.bs_id}>
                  <Table.Td><Text size="sm" ff="monospace">{bs.bs_id}</Text></Table.Td>
                  <Table.Td><Text size="sm">{bs.name}</Text></Table.Td>
                  <Table.Td><Text size="sm">{bs.tx_power_dbm} dBm</Text></Table.Td>
                  <Table.Td><Text size="sm">{bs.antenna_config}</Text></Table.Td>
                  <Table.Td><Text size="sm">{bs.antenna_height_m} m</Text></Table.Td>
                </Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
        </Card>
      )}
    </Stack>
  )
}

function StepsTab({ stepConfigs }: { stepConfigs: ReportContentData['step_configs'] }) {
  if (!stepConfigs || stepConfigs.length === 0) {
    return (
      <Alert color="gray" title="无步骤配置">
        该报告未配置测试步骤参数
      </Alert>
    )
  }

  return (
    <Accordion variant="separated">
      {stepConfigs.map((step, idx) => (
        <Accordion.Item key={idx} value={step.step_name}>
          <Accordion.Control>
            <Group gap="sm">
              <Badge size="sm" color={step.enabled ? 'green' : 'gray'}>
                {step.enabled ? '启用' : '禁用'}
              </Badge>
              <Text fw={500}>{step.step_name}</Text>
            </Group>
          </Accordion.Control>
          <Accordion.Panel>
            <Stack gap="xs">
              {Object.entries(step.parameters).map(([key, value]) => (
                <Stack key={key} gap={4} style={{ borderBottom: '1px solid #eee', paddingBottom: 8 }}>
                  <Text size="xs" c="dimmed" fw={500}>{key}</Text>
                  {typeof value === 'object' ? (
                    <Code block style={{ fontSize: 11 }}>
                      {JSON.stringify(value, null, 2)}
                    </Code>
                  ) : (
                    <Text size="sm" ff="monospace">
                      {String(value)}
                    </Text>
                  )}
                </Stack>
              ))}
              {Object.keys(step.parameters).length === 0 && (
                <Text size="xs" c="dimmed" fs="italic">无参数配置</Text>
              )}
            </Stack>
          </Accordion.Panel>
        </Accordion.Item>
      ))}
    </Accordion>
  )
}

function ResultsTab({ content }: { content: ReportContentData }) {
  return (
    <Stack gap="md">
      <Divider label="执行阶段" labelPosition="center" />
      <Card withBorder p="md">
        {!content.phases && <Text c="dimmed">此报告未提供通用阶段时间线；以下载报告原字段为准。</Text>}
        <Timeline active={content.phases?.length ?? 0} bulletSize={24} lineWidth={2}>
          {content.phases?.map((phase) => {
            const isCompleted = phase.status === 'completed'
            const isFailed = phase.status === 'failed'

            return (
              <Timeline.Item
                key={phase.name}
                bullet={
                  isCompleted ? (
                    <IconCheck size={12} />
                  ) : isFailed ? (
                    <IconX size={12} />
                  ) : (
                    <IconClock size={12} />
                  )
                }
                color={isCompleted ? 'green' : isFailed ? 'red' : 'gray'}
                title={
                  <Group gap="xs">
                    <Text size="sm" fw={500}>{phase.name}</Text>
                    <Badge size="xs" color={isCompleted ? 'green' : isFailed ? 'red' : 'gray'}>
                      {phase.duration_s.toFixed(1)}s
                    </Badge>
                  </Group>
                }
              >
                <Text size="xs" c="dimmed">
                  {parseServerDateTime(phase.start_time).toLocaleTimeString('zh-CN')} -{' '}
                  {parseServerDateTime(phase.end_time).toLocaleTimeString('zh-CN')}
                </Text>
              </Timeline.Item>
            )
          })}
        </Timeline>
      </Card>
    </Stack>
  )
}

function KPISummaryTable({ kpiSummary }: { kpiSummary: ReportContentData['kpi_summary'] }) {
  return (
    <Card withBorder p={0}>
      <Table striped highlightOnHover>
        <Table.Thead>
          <Table.Tr>
            <Table.Th>指标</Table.Th>
            <Table.Th style={{ textAlign: 'right' }}>平均值</Table.Th>
            <Table.Th style={{ textAlign: 'right' }}>最小值</Table.Th>
            <Table.Th style={{ textAlign: 'right' }}>最大值</Table.Th>
            <Table.Th style={{ textAlign: 'right' }}>目标值</Table.Th>
            <Table.Th style={{ textAlign: 'center' }}>结果</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {kpiSummary.map((kpi) => (
            <Table.Tr key={kpi.name}>
              <Table.Td>
                <Text size="sm" fw={500}>{kpi.name}</Text>
              </Table.Td>
              <Table.Td style={{ textAlign: 'right' }}>
                <Text size="sm">{kpi.mean} {kpi.unit}</Text>
              </Table.Td>
              <Table.Td style={{ textAlign: 'right' }}>
                <Text size="sm" c="dimmed">{kpi.min}</Text>
              </Table.Td>
              <Table.Td style={{ textAlign: 'right' }}>
                <Text size="sm" c="dimmed">{kpi.max}</Text>
              </Table.Td>
              <Table.Td style={{ textAlign: 'right' }}>
                <Text size="sm" c="dimmed">{kpi.target ?? '-'}</Text>
              </Table.Td>
              <Table.Td style={{ textAlign: 'center' }}>
                {/* ⚠️ 必须同时排除 null（P1-48）：后端在没有可信判决时写 passed=null，
                    序列化成 JSON null。原来只判 !== undefined，null 会掉进 false 分支、
                    渲染成红色 ✗ —— **把「未判定」显示成「不合格」，那是新造的假信息**。 */}
                {kpi.passed !== undefined && kpi.passed !== null ? (
                  <ThemeIcon
                    size="sm"
                    radius="xl"
                    color={kpi.passed ? 'green' : 'red'}
                    variant="light"
                  >
                    {kpi.passed ? <IconCheck size={12} /> : <IconX size={12} />}
                  </ThemeIcon>
                ) : (
                  <Text size="sm" c="dimmed" title="没有可信的合格判定">未判定</Text>
                )}
              </Table.Td>
            </Table.Tr>
          ))}
        </Table.Tbody>
      </Table>
    </Card>
  )
}

function EventsList({ events }: { events: ReportContentData['events'] }) {
  return (
    <Card withBorder p="md">
      <Stack gap="xs">
        {events.map((event, idx) => {
          const EventIcon = EVENT_ICONS[event.type] || EVENT_ICONS.default
          return (
            <Group key={idx} gap="sm">
              <ThemeIcon size="sm" variant="light" color="blue">
                <EventIcon size={12} />
              </ThemeIcon>
              <Text size="sm" c="dimmed" style={{ minWidth: 80 }}>
                {parseServerDateTime(event.time).toLocaleTimeString('zh-CN')}
              </Text>
              <Text size="sm">{event.description}</Text>
            </Group>
          )
        })}
      </Stack>
    </Card>
  )
}

function LogsTab({ logs }: { logs: NonNullable<ReportContentData['logs']> }) {
  return (
    <Stack gap="md">
      <Card withBorder p={0}>
        <Table stickyHeader striped highlightOnHover horizontalSpacing="md" verticalSpacing="xs">
          <Table.Thead>
            <Table.Tr>
              <Table.Th w={180}>时间戳</Table.Th>
              <Table.Th w={100}>级别</Table.Th>
              <Table.Th w={120}>来源</Table.Th>
              <Table.Th>消息内容</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {logs.map((log, idx) => (
              <Table.Tr key={idx}>
                <Table.Td>
                  <Text size="xs" c="dimmed" ff="monospace">
                    {parseServerDateTime(log.timestamp).toLocaleString('zh-CN')}
                  </Text>
                </Table.Td>
                <Table.Td>
                  <Badge
                    size="sm"
                    color={log.level === 'ERROR' ? 'red' : log.level === 'WARNING' ? 'orange' : 'gray'}
                    variant="light"
                  >
                    {log.level}
                  </Badge>
                </Table.Td>
                <Table.Td>
                  <Text size="xs">{log.source}</Text>
                </Table.Td>
                <Table.Td>
                  <Text size="sm" style={{ whiteSpace: 'pre-wrap', fontFamily: 'monospace' }}>
                    {log.message}
                  </Text>
                </Table.Td>
              </Table.Tr>
            ))}
          </Table.Tbody>
        </Table>
      </Card>
    </Stack>
  )
}

export default ReportViewer
