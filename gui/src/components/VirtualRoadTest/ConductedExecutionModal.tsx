import { preparationError } from './preparationError'
import { useState, type SetStateAction } from 'react'
import { Alert, Button, Checkbox, NumberInput, Group, Modal, Select, Stack, Text } from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import {
  archiveExecutionReport, controlExecution, fetchConductedOptions, fetchExecutionDetail,
  fetchExecutionObservations, fetchExecutionStatus, prepareConducted, saveConducted, configureIdleConductedCell,
} from '../../api/roadTestService'
import { TrialSceneSettings } from './ScenarioEditorDialog'
import { ConductedBusinessSettings } from './ConductedBusinessSettings'
import { CmwLteNetworkImport } from './CmwLteNetworkImport'
import { ConductedCalibration, ConductedRehearsal } from './ConductedCalibration'
import { ConductedNoisePreview } from './ConductedNoisePreview'
import { formatVrtNumber } from './vrtNumber'
import { ConductedSetup } from './ConductedSetup'
import type { ConductedPreparation, ConductedSelection, ExecutionStatus } from '../../types/roadTest'
import { TestReportModal } from './TestReportModal'
import { ExecutionObservations } from './ExecutionObservations'

const labels: Record<ExecutionStatus, string> = {
  idle: '等待启动', initializing: '正在初始化', configured: '配置完成', running: '运行中',
  paused: '已暂停', stopped: '已停止', failed: '执行失败', completed: '执行完成',
}
const fields = [
  ['实验室', 'labs', 'lab_profile_id'], ['传导射频拓扑', 'topologies', 'topology_id'], ['信道工程', 'assets', 'asset_id'],
] as const


export function ConductedExecutionModal({ opened, onClose, scenario, initialId, initialSelection, onViewExecution, channelName, lockChannel = false }: {
  opened: boolean
  onClose: () => void
  scenario: { id: string; name: string }
  onViewExecution?: (id: string) => void
  initialSelection?: ConductedSelection
  channelName?: string
  lockChannel?: boolean
  initialId?: string
}) {
  const cache = useQueryClient()
  const key = 'vrt-conducted:' + scenario.id + (initialSelection?.road_project?.version || '')
  const [id, setId] = useState(() => initialId || (!initialSelection && sessionStorage.getItem(key)) || '')
  const [selection, updateSelection] = useState<ConductedSelection>(initialSelection ?? {
    scenario_id: scenario.id, direction: 'downlink', lab_profile_id: null, topology_id: null, asset_id: null,
  })
  // 变更场景、网络、实验室、接线、设备或模式后均须重新明确选择演练记录。
  function setSelection(next: SetStateAction<ConductedSelection>) {
    updateSelection(previous => ({
      ...(typeof next === 'function' ? next(previous) : next), simulated_calibration_id: null,
    }))
  }
  const [report, setReport] = useState(false)
  const options = useQuery({ queryKey: ['vrt-options'], queryFn: fetchConductedOptions, enabled: opened })
  const registeredTopology = options.data?.labs.find(item=>item.id===selection.lab_profile_id)?.current_topology_id
  const detail = useQuery({ queryKey: ['vrt-detail', id], queryFn: () => fetchExecutionDetail(id), enabled: opened && !!id })
  const missing = isAxiosError(detail.error) && detail.error.response?.status === 404
  const matches = !missing && detail.data?.mode === 'conducted' && (initialId === id || detail.data.scenario_id === selection.scenario_id)
  const preview = useQuery({ queryKey: ['vrt-prepare', selection], placeholderData: previous => previous, queryFn: () => prepareConducted(selection), enabled: opened && !id,
    retry: selection.simulated_calibration_id ? false : undefined })
  const snapshot: ConductedPreparation | undefined = id ? (matches && detail.data?.config.conducted || undefined) : preview.data
  const state = useQuery({
    queryKey: ['vrt-status', id], queryFn: () => fetchExecutionStatus(id),
    enabled: opened && matches, refetchInterval: opened && matches ? 2000 : false,
  })
  const status = state.data?.status
  const partial = status === 'stopped' && state.data?.diagnostic_result === 'partial'
  const stopPending = matches && state.data?.conducted_stop_pending === true
  const terminal = status === 'failed' || status === 'completed' || status === 'stopped'
  // 终态单独取最后一次快照；尚未返回的运行中旧读数不能覆盖它。
  const samples = useQuery({ queryKey: ['vrt-samples', id, terminal ? 'final' : 'live'], queryFn: () => fetchExecutionObservations(id),
    enabled: opened && matches, refetchInterval: opened && matches && !terminal ? 2000 : false })
  const save = useMutation({
    mutationFn: () => saveConducted(selection),
    onSuccess: record => {
      sessionStorage.setItem(key, record.execution_id)
      setId(record.execution_id)
      void cache.invalidateQueries({ queryKey: ['road-test-executions'] })
    },
  })
  function refreshExecution() {
    void cache.invalidateQueries({ queryKey: ['vrt-status', id] })
    void cache.invalidateQueries({ queryKey: ['vrt-detail', id] })
    void cache.invalidateQueries({ queryKey: ['road-test-executions'] })
  }
  const start = useMutation({ mutationFn: () => controlExecution(id, 'start'), onSettled: refreshExecution })
  const idle = useMutation({mutationFn: configureIdleConductedCell})
  const stop = useMutation({ mutationFn: () => controlExecution(id, 'stop'), onSettled: refreshExecution })
  const mode = snapshot?.binding?.execution_mode
  const calibration = snapshot?.binding?.real_preflight?.calibration
  const diagnostic = id || mode === 'simulated' ? snapshot?.diagnostic : selection.diagnostic
  const simulatedProject = mode === 'simulated' && snapshot?.binding?.simulated_device_project === true
  const canStart = snapshot?.ready === true && !!snapshot.asset && (
    (mode === 'real' && !snapshot.asset.mock_only && calibration?.applicable === true
      && !!snapshot.calibration_id && calibration.id === snapshot.calibration_id && !!calibration.evidence_sha256)
    || (mode === 'real' && diagnostic && !snapshot.asset.mock_only && !!snapshot.topology_id)
    || (mode === 'simulated' && (snapshot.asset.mock_only === true || simulatedProject))
  )
  const controlling = start.isPending || stop.isPending
  const archive = useMutation({ mutationFn: () => archiveExecutionReport(id) })
  function retry() {
    const current = options.data?.labs.find(lab => lab.id === snapshot?.lab_profile_id)?.current_topology_id
    const changed = current && current !== snapshot?.topology_id
    if (!snapshot && detail.data) setSelection(previous => ({ ...previous, scenario_id: detail.data!.scenario_id }))
    if (snapshot) setSelection({ scenario_id: snapshot.scenario_id, direction: 'downlink', lab_profile_id: snapshot.lab_profile_id,
      diagnostic:snapshot.diagnostic ? {} : null,
      topology_id: current || snapshot.topology_id, asset_id: snapshot.asset_id, calibration_id: changed ? null : snapshot.calibration_id, receiver_power: snapshot.receiver_power, device_configuration_key: changed ? null : snapshot.device_configuration_key, channel_reference:snapshot.channel_reference, use_lab_wiring:snapshot.use_lab_wiring, road_project: snapshot.road_project, scene_edits:snapshot.scene_edits,test_settings: snapshot.test_settings, dut_profile_id: snapshot.dut_profile_id ?? null, sim_profile_id: snapshot.sim_profile_id ?? null })
    const storedKey = key
    if (sessionStorage.getItem(storedKey) === id) sessionStorage.removeItem(storedKey)
    setId(''); archive.reset(); start.reset(); stop.reset(); save.reset(); idle.reset()
  }
  const error = stop.error || start.error || save.error || archive.error || state.error || samples.error || detail.error || preview.error || options.error
  return <Modal opened={opened} onClose={onClose} closeOnEscape={!report} closeOnClickOutside={!report} title="传导测试准备与执行" size="xl">
    <Stack>
      <Text fw={600}>{id ? snapshot?.scenario_snapshot?.name || '已保存的传导执行' : scenario.name} · 下行传导</Text>
      {!id && <TrialSceneSettings scenario={{id:selection.scenario_id}} edits={selection.scene_edits} onChange={scene_edits=>{
        setSelection(previous=>({...previous,scene_edits}))
      }}/>}
      <Text fw={600}>本次网络、终端和业务</Text>
      {!id && <CmwLteNetworkImport settings={selection.test_settings}
        onApply={test_settings=>setSelection(prev=>({...prev,test_settings}))}/>}
      {!id && (selection.test_settings || snapshot?.scenario_snapshot?.traffic) && <ConductedBusinessSettings settings={selection.test_settings} frequency={snapshot?.operating_frequency_mhz}
        preset={snapshot?.scenario_snapshot} onChange={test_settings=>setSelection(prev=>({...prev,test_settings}))} mockOnly={snapshot?.asset?.mock_only === true}/>}
      <Text fw={600}>本次实验室、信道工程和射频拓扑</Text>
      {lockChannel && <Group>
        <Text>本次测试信道：{id ? snapshot?.asset?.name || channelName : channelName}</Text>
        {!id && <Button variant="subtle" disabled={save.isPending} onClick={onClose}>更换测试信道</Button>}
      </Group>}
      {fields.filter(([, , field]) => !lockChannel || field !== 'asset_id').map(([label, list, field]) => <Select key={field} label={label} value={id ? snapshot?.[field] || null : selection[field] || (field === "topology_id" ? registeredTopology : null)}
        disabled={!!id || save.isPending || (field === "topology_id" && !!registeredTopology) || (!!selection.device_configuration_key && !(diagnostic && field==='topology_id')) || (lockChannel && field === 'asset_id')} placeholder={'请选择' + label} clearable searchable
        data={(options.data?.[list] || []).map(x => ({ value: x.id, label: x.name }))}
        onChange={value => setSelection(previous => ({ ...previous, [field]: value,
          ...(field === "lab_profile_id" ? {topology_id:options.data?.labs.find(item=>item.id===value)?.current_topology_id || null, calibration_id:null} : {}),
          ...(field==='topology_id'&&previous.diagnostic ? {device_configuration_key:null,use_lab_wiring:null} : {diagnostic:null}),
          ...(field === "asset_id" ? {channel_reference:null} : {}) }))} />)}
      <Group grow>
        <Select label="被测设备（DUT，可选）" placeholder="可选：绑定 DUT 档案用于追溯" clearable searchable
          disabled={!!id || save.isPending}
          value={id ? snapshot?.dut_profile_id || null : selection.dut_profile_id || null}
          data={(options.data?.dut_profiles || []).map(d => ({ value: d.id, label: [d.name, d.model_name].filter(Boolean).join(' · ') }))}
          onChange={value => setSelection(previous => ({ ...previous, dut_profile_id: value }))} />
        <Select label="SIM 卡（可选）" placeholder="可选：绑定 SIM 卡档案用于追溯" clearable searchable
          disabled={!!id || save.isPending}
          value={id ? snapshot?.sim_profile_id || null : selection.sim_profile_id || null}
          data={(options.data?.sim_profiles || []).map(s => ({ value: s.id, label: [s.name, s.imsi].filter(Boolean).join(' · ') }))}
          onChange={value => setSelection(previous => ({ ...previous, sim_profile_id: value }))} />
      </Group>
      {!id && mode === "real" && (selection.test_settings?.expected_network ?? snapshot?.scenario_snapshot?.network?.type) === 'LTE' && <Checkbox label="真机传导诊断（仅 LTE B41 两发两收，不出正式结论）"
        checked={!!diagnostic} onChange={e=>setSelection({...selection,calibration_id:null,receiver_power:null,diagnostic:e.currentTarget.checked?
          {}:null})}/>}
      {diagnostic && mode === 'real' && <Alert title="真机诊断 · 不生成正式报告" color="orange"><Stack>
        {!id && <Text>使用选定传导拓扑的接线。本次诊断不核验端口功率，不代表接收端功率已验证。</Text>}
        {!id && <Button variant="light" disabled={!snapshot?.idle_cell_configuration_available || preview.isFetching || preview.isError || idle.isPending || save.isPending}
          loading={idle.isPending} onClick={()=>idle.mutate(selection)}>按用例配置基站（不发射）</Button>}
        {!id && idle.variables === selection && idle.error && <Text c="red">{preparationError(idle.error)}</Text>}
        {!id && idle.variables === selection && idle.data && <Text>基站已回读：{idle.data.center_frequency_hz/1e6} MHz，{idle.data.bandwidth_mhz} MHz，参考信号功率 {idle.data.lte_rs_epre_dbm} dBm；小区关闭。此回读不代表允许发射。</Text>}
      </Stack></Alert>}
      {!id && mode === "real" && !diagnostic && <ConductedCalibration value={selection.calibration_id || snapshot?.calibration_id || null} disabled={save.isPending}
        onSelect={calibration_id => setSelection(previous => ({ ...previous, calibration_id }))} />}
      {!id && selection.simulated_calibration_id && <Group>
        <Text>所选模拟演练编号：{selection.simulated_calibration_id}</Text>
        <Button variant="light" disabled={save.isPending} onClick={() => setSelection(selection)}>取消引用</Button>
      </Group>}
      {opened && !id && !selection.simulated_calibration_id && simulatedProject && !preview.isPlaceholderData &&
        <ConductedRehearsal key={JSON.stringify(selection)} selection={selection}
          disabled={save.isPending || !snapshot?.ready || preview.isFetching || preview.isError}
          onSelect={simulated_calibration_id => updateSelection({ ...selection, simulated_calibration_id })} />}
      {!id && !diagnostic && <Checkbox label="按接收插口功率准备" checked={!!selection.receiver_power}
        onChange={e => { const enabled = e.currentTarget.checked; setSelection(prev => ({...prev, receiver_power: enabled ? {reference_frame:0, targets_dbm:{}} : null})) }} />}
      {!id && selection.receiver_power && <>
        <NumberInput label="参考源帧" min={0} allowDecimal={false} value={selection.receiver_power.reference_frame}
          onChange={v => typeof v === 'number' && setSelection(prev=>({...prev, receiver_power:{...prev.receiver_power!,reference_frame:v}}))} />
        {[0,1].map(rx=><NumberInput key={rx} label={`源接收口 ${rx} 的目标平均功率（dBm，可留空以采用场景功率）`}
          value={selection.receiver_power?.targets_dbm[rx] ?? ''} onChange={v=>setSelection(prev=>{
            const targets={...prev.receiver_power!.targets_dbm}
            if(typeof v==='number') targets[rx]=v
            else delete targets[rx]
            return {...prev,receiver_power:{...prev.receiver_power!,targets_dbm:targets}}
          })} />)}
      </>}
      <ConductedNoisePreview />
      {snapshot && !preview.isPlaceholderData && <ConductedSetup snapshot={snapshot} />}
      {!id && <Button disabled={!snapshot || preview.isPlaceholderData || preview.isError} loading={save.isPending} onClick={() => save.mutate()}>保存准备记录</Button>}
      {id && <Text>执行编号 {id} · 服务端状态 {partial ? '部分完成' : status ? labels[status] : '尚未取得'}</Text>}
      {partial && <Alert color="orange">已保留完整吞吐窗口。最后一次功率核查跨过播放截止时间，已确认停机；本次诊断未完整完成，不作正式判定。</Alert>}
      {state.data && <Text>服务端进度 {formatVrtNumber(state.data.progress_percent)}% · 已用 {formatVrtNumber(state.data.elapsed_time_s)} 秒</Text>}
      {state.data?.last_error && <Alert color="red">{state.data.last_error}</Alert>}
      {diagnostic && Object.entries(state.data?.instrument_status ?? {}).filter(([k]) => k.startsWith('diagnostic'))
        .map(([k,value]) => <Text key={k}>{value}</Text>)}
      {state.data?.warnings.map((message, i) => <Text key={i}>{message}</Text>)}
      {error && <Alert color="red" title="请求失败">{preparationError(error)}</Alert>}
      {!terminal && <Group>
        <Button disabled={!id || !canStart || detail.isError || status !== 'idle' || controlling || state.isError}
          onClick={() => start.mutate()}>启动传导测试</Button>
        <Button disabled>暂停或恢复（设备支持情况未知）</Button>
        {id && matches && <Button disabled={stop.isPending} onClick={() => stop.mutate()}>停止本次执行</Button>}
      </Group>}
      {id && <Button variant="light" onClick={() => { void detail.refetch(); if (matches) { void state.refetch(); void samples.refetch() } }}>重新读取执行状态</Button>}
      {samples.data && <ExecutionObservations samples={samples.data} />}
      {terminal && stopPending && <Alert color="orange" title="设备停止状态待复核">
        <Stack gap="xs">
          <Text>本次执行已结束，仍有设备端口未确认停止。请对原执行重新请求停止。</Text>
          <Button loading={stop.isPending} onClick={() => stop.mutate()}>重新停止并核对设备状态</Button>
        </Stack>
      </Alert>}
      {terminal && (!diagnostic || simulatedProject) && <Group>
        <Button onClick={() => setReport(true)}>查看报告</Button>
        <Button loading={archive.isPending} disabled={archive.isSuccess} onClick={() => archive.mutate()}>归档报告</Button>
      </Group>}
      {(terminal || status === 'idle' || (missing && !!selection.scenario_id)) && !stopPending && !controlling && <Button variant="light" onClick={retry}>重新准备一次执行</Button>}
      {archive.data && <Group><Text>归档报告编号 {archive.data.id}</Text>
        <Button component="a" href={`/api/v1/reports/${encodeURIComponent(archive.data.id)}/download`} download variant="light">下载归档报告</Button>
      </Group>}
    </Stack>
    {matches && onViewExecution && <Button variant="light" onClick={() => onViewExecution(id)}>在执行历史中查看本次执行</Button>}
    {report && <TestReportModal opened onClose={() => setReport(false)} executionId={id} />}
  </Modal>
}
