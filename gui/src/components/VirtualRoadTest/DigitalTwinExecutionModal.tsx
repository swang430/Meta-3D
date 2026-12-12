import { preparationError } from './preparationError'
import { isAxiosError } from 'axios'
import { useState } from 'react'
import { Alert, Button, Group, Modal, NumberInput, Select, Stack, Text } from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { archiveExecutionReport, fetchExecutionObservations, controlExecution, createExecution, fetchExecutionDetail, fetchExecutions, fetchTwinComparison, fetchTwinTimeline } from '../../api/roadTestService'
import { TrialSceneSettings } from './ScenarioEditorDialog'
import type { SceneEdits } from '../../types/roadTest'
import { prepareTwin } from '../../api/roadTestService'
import { TestReportModal } from './TestReportModal'
import { ReportViewer } from '../Report/ReportViewer'
import { generateReport } from '../../features/Reports/api/reportsAPI'
import { formatVrtNumber } from './vrtNumber'

import { ExecutionObservations } from './ExecutionObservations'
import { ModelInput, SimulationTimeline, ThroughputPlot, TwinEventTable } from './SimulationTimeline'

interface Props {
  scenario: { id: string; name: string }
  onViewExecution?: (id: string) => void
  initialId?: string
  onClose: () => void
}

export function DigitalTwinExecutionModal({ scenario, initialId, onViewExecution, onClose }: Props) {
  const client = useQueryClient()
  const [id, setId] = useState(() => initialId || sessionStorage.getItem('vrt-twin:' + scenario.id) || '')
  const [seed, setSeed] = useState<number | string>(0)
  const [edits,setEdits]=useState<SceneEdits|null>(null)
  const [speed,setSpeed]=useState<number|string>(1)
  const [playbackBasis, setPlaybackBasis] = useState<'timed_demo' | 'source_spatiotemporal'>('timed_demo')
  const config={model_parameters:{seed},acceleration_factor:speed,playback_basis:playbackBasis,scene_edits:edits}
  const preparation=useQuery({queryKey:['twin-preparation',scenario.id,config],queryFn:()=>prepareTwin(scenario.id,config),enabled:!id,retry:false})
  const [conducted, setConducted] = useState<string | null>(null)
  const [report, setReport] = useState(false)
  const [archiveDetail, setArchiveDetail] = useState(false)
  const detail = useQuery({ queryKey: ['twin-detail', id], queryFn: () => fetchExecutionDetail(id),
    enabled: !!id, refetchOnMount: 'always',
    refetchInterval: query => ['running', 'paused'].includes(query.state.data?.status ?? '')
      || query.state.data?.twin_archive?.status === 'generating' ? 1500 : false })
  const matches = detail.data?.mode === 'digital_twin'
    && (initialId === id || detail.data.scenario_id === scenario.id)
  const missing = isAxiosError(detail.error) && detail.error.response?.status === 404
  const status = matches ? detail.data?.status : undefined
  const snapshot = matches ? detail.data?.config.digital_twin : undefined
  const timeline = useQuery({ queryKey: ['twin-timeline', id, status], queryFn: () => fetchTwinTimeline(id),
    enabled: !!status && status !== 'idle', refetchInterval: status === 'running' ? 1500 : false, retry: false })
  const records = useQuery({ queryKey: ['twin-conducted'], queryFn: () => fetchExecutions({ mode: 'conducted' }), enabled: !!id })
  const comparison = useQuery({ queryKey: ['twin-comparison', id, conducted, status],
    queryFn: () => fetchTwinComparison(id, conducted!), enabled: !!conducted && !!status && status !== 'idle', refetchInterval: status === 'running' ? 1500 : false, retry: false })
  const observations = useQuery({ queryKey: ['twin-conducted-observations', conducted], queryFn: () => fetchExecutionObservations(conducted!), enabled: !!conducted })
  const playback = matches ? detail.data?.twin_playback : null
  const receipt = matches ? detail.data?.twin_archive : null
  const archive = useMutation({
    mutationFn: () => archiveExecutionReport(id),
    onSettled: () => client.invalidateQueries({ queryKey: ['twin-detail', id] }),
  })
  const retry = useMutation({
    mutationFn: generateReport,
    onSettled: async (_, __, reportId) => {
      await Promise.all([client.invalidateQueries({ queryKey: ['twin-detail', id] }),
        client.invalidateQueries({ queryKey: ['report', reportId] })])
    },
  })
  const action = useMutation({
    mutationFn: async (command: 'start' | 'stop' | 'complete') => {
      let current = id
      if (!current) {
        const record = await createExecution({ mode: 'digital_twin', scenario_id: scenario.id, config: {...config,expected_scenario_sha256:preparation.data?.scenario_sha256} })
        current = record.execution_id
        sessionStorage.setItem('vrt-twin:' + scenario.id, current)
        setId(current)
      }
      await controlExecution(current, command)
    },
    onSettled: async () => {
      await Promise.all([client.invalidateQueries({ queryKey: ['twin-detail'] }), client.invalidateQueries({ queryKey: ['road-test-executions'] })])
    },
  })
  const labels: Record<string, string> = { idle: '待启动', configured: '已配置', initializing: '初始化中', running: '运行中', paused: '已暂停', stopped: '已停止', completed: '已完成', failed: '失败' }
  const terminal = ['completed', 'stopped', 'failed'].includes(status || '')
  const frozenName = snapshot?.scenario_snapshot?.name
  const data = timeline.data
  const result = comparison.data
  return <Modal opened closeOnEscape={!report && !archiveDetail} onClose={onClose} title={`数字孪生（模拟） · ${typeof frozenName === 'string' ? frozenName : id ? (matches && detail.data?.scenario_id || '场景未知') : scenario.name}`} size="lg">
    <Stack>
      <Text>本次执行仅运行软件模型，模拟吞吐率不参与正式性能判定。</Text>
      {!id && <><TrialSceneSettings scenario={scenario} edits={edits} onChange={setEdits}/>
        <Select
          label="回放时间依据"
          description="无原始 RT 时空对应依据时，请使用定时演示，不冒充物理重放。"
          allowDeselect={false}
          value={playbackBasis}
          onChange={v => {
            if (v === 'timed_demo' || v === 'source_spatiotemporal') setPlaybackBasis(v)
          }}
          data={[
            { value: 'timed_demo', label: '定时演示（软件模型，不冒充物理重放）' },
            { value: 'source_spatiotemporal', label: '原始 RT 时空对应重放（需原始 RT 实测轨迹）' },
          ]}
        />
        <NumberInput label="模拟回放倍率" min={0} max={10000} value={speed} onChange={setSpeed}/>
        {preparation.error?<Alert color="orange">{preparationError(preparation.error)}</Alert>:
          <Stack gap={4}>
            <Text>{preparation.isFetching?'正在核对路线和模拟参数…':preparation.data?.working_point_note || '模拟准备已通过'}</Text>
            {preparation.data?.trajectory_summary && <Text size="sm" c="dimmed">
              轨迹来源：{preparation.data.trajectory_summary.trajectory_origin_label} ·
              {preparation.data.trajectory_summary.waypoint_count} 个航点 ·
              车速 {formatVrtNumber(preparation.data.trajectory_summary.min_speed_kmh)} ~ {formatVrtNumber(preparation.data.trajectory_summary.max_speed_kmh)} km/h
              （{preparation.data.trajectory_summary.variable_speed ? '变速' : '恒速'}）
            </Text>}
            {!!preparation.data?.event_schedule?.length && <TwinEventTable events={preparation.data.event_schedule} />}
          </Stack>}
      </>}
      {!id && <NumberInput label="随机种子（相同场景和种子可重现结果）" min={0} max={2147483647} allowDecimal={false} value={seed} onChange={setSeed} />}
      {id && <Text>执行记录 {id} · {status ? labels[status] || '状态待确认' : '正在读取状态'}</Text>}
      {playback && <Text>播放时长 {formatVrtNumber(playback.playback_s)} 秒 · 实际耗时 {formatVrtNumber(playback.wall_time_s)} 秒</Text>}
      {playback?.finish_reason && <Text>{{
        natural: '播放已结束，已到达路线终点。',
        manual: '播放已结束，操作员主动补全了剩余模拟样本。',
        stopped: '播放已停止，未补全剩余模拟样本。',
        interrupted: '播放因服务中断而停止，仅保留最后保存的进度，未补算中断期间的样本。',
      }[playback.finish_reason]}</Text>}
      {receipt?.status === 'generating' && <Alert>报告正在生成，或尚未确认生成任务已结束。请勿重复归档。</Alert>}
      {receipt?.error && <Alert color="orange">{receipt.error}</Alert>}
      {receipt?.status === 'failed' && receipt.report_id &&
        <Button onClick={() => setArchiveDetail(true)}>查看报告详情并重试</Button>}
      <Group>
        {(!id || status === 'idle' || status === 'configured') && <Button disabled={(!id && (!preparation.isSuccess || preparation.isFetching)) || (!!id && !snapshot) || typeof seed !== 'number' || !Number.isInteger(seed) || seed < 0 || seed > 2147483647} loading={action.isPending} onClick={() => action.mutate('start')}>启动数字孪生</Button>}
        {(status === 'running' || status === 'paused') && <Button loading={action.isPending} onClick={() => action.mutate('stop')}>停止数字孪生</Button>}
        {status === 'running' && <Button variant="light" loading={action.isPending} onClick={() => action.mutate('complete')}>生成剩余模拟样本并结束</Button>}
        {id && terminal && <Button variant="light" onClick={() => setReport(true)}>查看模拟报告</Button>}
        {terminal && receipt?.status === 'rebuild' &&
          <Button loading={archive.isPending} onClick={() => archive.mutate()}>从原执行重建模拟报告</Button>}
        {terminal && receipt?.status === 'missing' &&
          <Button disabled={archive.isSuccess} loading={archive.isPending} onClick={() => archive.mutate()}>归档模拟报告</Button>}
        {(terminal || missing || (detail.data && !matches)) && !initialId && <Button variant="subtle" onClick={() => {
          sessionStorage.removeItem('vrt-twin:' + scenario.id)
          setSeed(snapshot?.model_parameters?.seed ?? 0)
          setSpeed(snapshot?.acceleration_factor ?? 1)
          setPlaybackBasis(snapshot?.playback_basis === 'source_spatiotemporal' ? 'source_spatiotemporal' : 'timed_demo')
          setConducted(null)
          archive.reset()
          retry.reset()
          setArchiveDetail(false)
          action.reset()
          setId('')
        }}>重新准备模拟执行</Button>}
      </Group>
      {receipt?.status === 'completed' && receipt.report_id && <Group>
        <Text>报告已归档 · 归档报告编号 {receipt.report_id}</Text>
        <Button component="a" href={`/api/v1/reports/${encodeURIComponent(receipt.report_id)}/download`} download>下载模拟报告</Button>
      </Group>}
      {archiveDetail && receipt?.report_id && <Modal opened onClose={() => setArchiveDetail(false)} title="报告详情" size="xl">
        <Stack>
          <Text>报告编号 {receipt.report_id}</Text>
          {receipt.status === 'failed' && <Button loading={retry.isPending}
            onClick={() => retry.mutate(receipt.report_id!)}>重新生成模拟报告</Button>}
          {receipt.status === 'completed' && <Text>报告已归档</Text>}
          {retry.error && <Alert color="red">{retry.error.message}</Alert>}
          <ReportViewer reportId={receipt.report_id} />
        </Stack>
      </Modal>}
      {[archive.error, observations.error, action.error, detail.error, timeline.error, records.error, comparison.error].map((error, index) => error && <Alert key={index} color="red">{preparationError(error)}</Alert>)}
      {detail.data && !matches && <Alert color="red">保存的执行编号与本场景和模式不符，请重新准备。</Alert>}
      {matches && <ModelInput input={snapshot} />}
      {data && <SimulationTimeline timeline={data} terminal={terminal} />}
      {matches && status !== 'idle' && <Select label="选择传导记录进行对照" searchable clearable value={conducted} onChange={setConducted}
        data={(records.data || []).filter(r => r.mode === 'conducted').map(r => ({ value: r.execution_id, label: r.scenario_name + ' · ' + r.execution_id }))} />}
      {observations.data && <>
        {(['server_measured', 'simulated', 'unverified'] as const).map(origin => {
          const readings = observations.data.filter(p => p.metric === 'dl_throughput_mbps' && p.provenance === origin)
          return readings.length > 0 && <ThroughputPlot key={origin} title={{server_measured:'传导设备实测', simulated:'传导模拟', unverified:'传导来源未核验'}[origin]}
            axis="设备采样时间" x={readings.map(p => p.sampled_at)} y={readings.map(p => typeof p.value === 'number' ? p.value : null)} />
        })}
        <ExecutionObservations samples={observations.data} />
      </>}
      {result && <><Text>{result.reason}</Text>{result.comparable && result.formal_kpi === false ?
        result.differences.map((d, i) => <Text key={i}>{formatVrtNumber(d.source_frame_time_s)} 秒 · 下行吞吐率差值（模拟减实测） {formatVrtNumber(d.delta_dl_throughput_mbps)} Mbps</Text>) :
        <Text>对照未核验。</Text>}</>}
      {matches && onViewExecution && <Button variant="light" onClick={() => onViewExecution(id)}>在执行历史中查看本次执行</Button>}
    {report && <TestReportModal opened executionId={id} onClose={() => setReport(false)} />}
    </Stack>
  </Modal>
}
