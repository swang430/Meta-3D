import { preparationError } from './preparationError'
import { useState } from 'react'
import { Alert, Button, Checkbox, NumberInput, Group, Modal, Select, Stack, Text, TextInput } from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import {
  archiveExecutionReport, controlExecution, fetchConductedOptions, fetchExecutionDetail,
  fetchExecutionObservations, fetchExecutionStatus, prepareConducted, saveConducted,
} from '../../api/roadTestService'
import { TrialSceneSettings } from './ScenarioEditorDialog'
import { ConductedBusinessSettings } from './ConductedBusinessSettings'
import { ConductedCalibration } from './ConductedCalibration'
import { ConductedNoisePreview } from './ConductedNoisePreview'
import { ConductedSetup } from './ConductedSetup'
import type { ConductedPreparation, ConductedSelection, ExecutionStatus } from '../../types/roadTest'
import { TestReportModal } from './TestReportModal'
import { ExecutionObservations } from './ExecutionObservations'

const labels: Record<ExecutionStatus, string> = {
  idle: '等待启动', initializing: '正在初始化', configured: '配置完成', running: '运行中',
  paused: '已暂停', stopped: '已停止', failed: '执行失败', completed: '执行完成',
}
const fields = [
  ['实验室', 'labs', 'lab_profile_id'], ['接线方案', 'topologies', 'topology_id'], ['信道工程', 'assets', 'asset_id'],
] as const

function downloadPowerWorksheet(snapshot:ConductedPreparation) {
  const scope = snapshot.binding?.real_preflight?.calibration?.scope
  if (!scope) return
  const plane = {peak_dbm:null,uncertainty_db:null,max_safe_input_dbm:null,limit_source:null,instrument_reply_dbm:null}
  const worksheet = {source:'all_paths_active_peak_at_input_planes',scope,meter:null,measured_at:null,valid_until:null,required_margin_db:null,
    ports:snapshot.port_mapping.map(p=>({...p,tx_reference_plane:scope.base_station_id+'/out/'+p.tx,
      emulator_input_reference_plane:scope.channel_emulator_id+'/in/'+p.input_port,
      emulator_output_reference_plane:scope.channel_emulator_id+'/out/'+p.output_port,dut_reference_plane:scope.dut_id+'/in/'+p.rx,
      emulator_input:plane,dut_input:plane,emulator_output_dbm:null,emulator_output_setting_dbm:null}))}
  const url=URL.createObjectURL(new Blob([JSON.stringify(worksheet,null,2)],{type:'application/json'}))
  const a=document.createElement('a'); a.href=url; a.download='lte-b41-power.json'; a.click(); setTimeout(()=>URL.revokeObjectURL(url),1000)
}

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
  const [selection, setSelection] = useState<ConductedSelection>(initialSelection ?? {
    scenario_id: scenario.id, direction: 'downlink', lab_profile_id: null, topology_id: null, asset_id: null,
  })
  const [report, setReport] = useState(false)
  const options = useQuery({ queryKey: ['vrt-options'], queryFn: fetchConductedOptions, enabled: opened })
  const detail = useQuery({ queryKey: ['vrt-detail', id], queryFn: () => fetchExecutionDetail(id), enabled: opened && !!id })
  const missing = isAxiosError(detail.error) && detail.error.response?.status === 404
  const matches = !missing && detail.data?.mode === 'conducted' && (initialId === id || detail.data.scenario_id === selection.scenario_id)
  const preview = useQuery({ queryKey: ['vrt-prepare', selection], placeholderData: previous => previous, queryFn: () => prepareConducted(selection), enabled: opened && !id })
  const snapshot: ConductedPreparation | undefined = id ? (matches && detail.data?.config.conducted || undefined) : preview.data
  const state = useQuery({
    queryKey: ['vrt-status', id], queryFn: () => fetchExecutionStatus(id),
    enabled: opened && matches, refetchInterval: opened && matches ? 2000 : false,
  })
  const status = state.data?.status
  const stopPending = matches && state.data?.conducted_stop_pending === true
  const terminal = status === 'failed' || status === 'completed' || status === 'stopped'
  const samples = useQuery({ queryKey: ['vrt-samples', id], queryFn: () => fetchExecutionObservations(id),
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
  const stop = useMutation({ mutationFn: () => controlExecution(id, 'stop'), onSettled: refreshExecution })
  const mode = snapshot?.binding?.execution_mode
  const calibration = snapshot?.binding?.real_preflight?.calibration
  const diagnostic = id ? snapshot?.diagnostic : selection.diagnostic
  const canStart = snapshot?.ready === true && !!snapshot.asset && (
    (mode === 'real' && !snapshot.asset.mock_only && calibration?.applicable === true
      && !!snapshot.calibration_id && calibration.id === snapshot.calibration_id && !!calibration.evidence_sha256)
    || (mode === 'real' && diagnostic && snapshot.binding?.real_preflight?.diagnostic_power?.applicable === true)
    || (mode === 'simulated' && snapshot.asset.mock_only === true)
  )
  const controlling = start.isPending || stop.isPending
  const archive = useMutation({ mutationFn: () => archiveExecutionReport(id) })
  function retry() {
    if (!snapshot && detail.data) setSelection(previous => ({ ...previous, scenario_id: detail.data!.scenario_id }))
    if (snapshot) setSelection({ scenario_id: snapshot.scenario_id, direction: 'downlink', lab_profile_id: snapshot.lab_profile_id,
      diagnostic:snapshot.diagnostic ? {...snapshot.diagnostic, four_cables_confirmed:false, rf1c_confirmed:false} : null,
      topology_id: snapshot.topology_id, asset_id: snapshot.asset_id, calibration_id: snapshot.calibration_id, receiver_power: snapshot.receiver_power, device_configuration_key:snapshot.device_configuration_key, channel_reference:snapshot.channel_reference, use_lab_wiring:snapshot.use_lab_wiring, road_project: snapshot.road_project, scene_edits:snapshot.scene_edits,test_settings: snapshot.test_settings })
    const storedKey = key
    if (sessionStorage.getItem(storedKey) === id) sessionStorage.removeItem(storedKey)
    setId(''); archive.reset(); start.reset(); stop.reset(); save.reset()
  }
  const error = stop.error || start.error || save.error || archive.error || state.error || samples.error || detail.error || preview.error || options.error
  return <Modal opened={opened} onClose={onClose} closeOnEscape={!report} closeOnClickOutside={!report} title="传导测试准备与执行" size="xl">
    <Stack>
      <Text fw={600}>{id ? snapshot?.scenario_snapshot?.name || '已保存的传导执行' : scenario.name} · 下行传导</Text>
      {!id && <TrialSceneSettings scenario={{id:selection.scenario_id}} edits={selection.scene_edits} onChange={scene_edits=>{
        setSelection(previous=>({...previous,scene_edits}))
      }}/>}
      <Text fw={600}>本次网络、终端和业务</Text>
      {!id && (selection.test_settings || snapshot?.scenario_snapshot?.traffic) && <ConductedBusinessSettings settings={selection.test_settings} frequency={snapshot?.operating_frequency_mhz}
        preset={snapshot?.scenario_snapshot} onChange={test_settings=>setSelection(prev=>({...prev,test_settings}))} mockOnly={snapshot?.asset?.mock_only === true}/>}
      <Text fw={600}>启动检查 · 设备、工程和校准</Text>
      {lockChannel && <Group>
        <Text>本次测试信道：{id ? snapshot?.asset?.name || channelName : channelName}</Text>
        {!id && <Button variant="subtle" disabled={save.isPending} onClick={onClose}>更换测试信道</Button>}
      </Group>}
      {fields.filter(([, , field]) => !lockChannel || field !== 'asset_id').map(([label, list, field]) => <Select key={field} label={label} value={id ? snapshot?.[field] || null : selection[field]}
        disabled={!!id || save.isPending || !!selection.device_configuration_key || (lockChannel && field === 'asset_id')} placeholder={'请选择' + label} clearable searchable
        data={(options.data?.[list] || []).map(x => ({ value: x.id, label: x.name }))}
        onChange={value => setSelection(previous => ({ ...previous, [field]: value, diagnostic:null, ...(field === "asset_id" ? {channel_reference:null} : {}) }))} />)}
      {!id && mode === "real" && snapshot?.scenario_snapshot?.network?.type === 'LTE' && <Checkbox label="真机传导诊断（仅 LTE B41 两发两收，不出正式结论）"
        checked={!!diagnostic} onChange={e=>setSelection({...selection,calibration_id:null,receiver_power:null,diagnostic:e.currentTarget.checked?
          {four_cables_confirmed:false,rf1c_confirmed:false,estimated_cable_losses_db:[null,null,null,null]}:null})}/>}
      {diagnostic && <Alert title="真机诊断 · 不生成正式报告" color="orange"><Stack>
        <Text>按本次接线和工作点自动匹配现场记录。无需拆开终端线缆或手填文件。启动时回读两路输出设定，接入后读取两路输入功率；发射前的保护检查须独立通过。</Text>
        <Checkbox label="我已按下面的端口映射逐根核对四根下行线缆" disabled={!!id} checked={diagnostic.four_cables_confirmed}
          onChange={e=>setSelection({...selection,diagnostic:{...diagnostic,four_cables_confirmed:e.currentTarget.checked}})}/>
        <Checkbox label="我已核对 RF1C 上行回路" disabled={!!id} checked={diagnostic.rf1c_confirmed}
          onChange={e=>setSelection({...selection,diagnostic:{...diagnostic,rf1c_confirmed:e.currentTarget.checked}})}/>
        <details><summary>兼容旧方式：指定已有记录或填写线损估值</summary>
        <TextInput label="现场功率保护记录文件名（服务器本机 JSON，不是正式校准报告）" disabled={!!id} value={diagnostic.power_file ?? ''}
          onChange={e=>setSelection({...selection,diagnostic:{...diagnostic,power_file:e.currentTarget.value.trim()||null}})}/>
        <Button variant="light" disabled={!snapshot?.binding?.real_preflight?.calibration?.scope || snapshot.port_mapping.length!==4 || !snapshot.test_settings || snapshot.test_settings.lte_rs_epre_dbm==null || (!id && (preview.isFetching || preview.isError))}
          onClick={()=>snapshot && downloadPowerWorksheet(snapshot)}>下载本工作点的功率记录空表</Button>
        <Text size="sm">先填写基站参考信号功率，再下载空表。填入端口实测值、允许上限、来源、不确定度及有效期，保存到 M5 的 ~/Library/Application Support/Meta-3D/diagnostic-power/（管理员指定其他目录时以其为准）。</Text>
        {['F64 输入口 1','F64 输入口 2','F64 输出口 1','F64 输出口 2'].map((port,i)=><NumberInput key={port} label={port+' 线损估值（dB）'} min={0} disabled={!!id}
          value={diagnostic.estimated_cable_losses_db[i]??''} onChange={v=>setSelection({...selection,diagnostic:{...diagnostic,
            estimated_cable_losses_db:diagnostic.estimated_cable_losses_db.map((old,j)=>i===j?(typeof v==='number'?v:null):old)}})}/>)}
        </details>
      </Stack></Alert>}
      {!id && mode === "real" && !diagnostic && <ConductedCalibration value={selection.calibration_id || null} disabled={save.isPending}
        onSelect={calibration_id => setSelection(previous => ({ ...previous, calibration_id }))} />}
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
      {snapshot && <ConductedSetup snapshot={snapshot} />}
      {!id && <Button disabled={!snapshot || preview.isPlaceholderData || preview.isError} loading={save.isPending} onClick={() => save.mutate()}>保存准备记录</Button>}
      {id && <Text>执行编号 {id} · 服务端状态 {status ? labels[status] : '尚未取得'}</Text>}
      {state.data && <Text>服务端进度 {state.data.progress_percent}% · 已用 {state.data.elapsed_time_s} 秒</Text>}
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
      {id && <Button variant="light" onClick={() => { void detail.refetch(); if (matches) void state.refetch() }}>重新读取执行状态</Button>}
      {samples.data && <ExecutionObservations samples={samples.data} />}
      {terminal && stopPending && <Alert color="orange" title="设备停止状态待复核">
        <Stack gap="xs">
          <Text>本次执行已结束，仍有设备端口未确认停止。请对原执行重新请求停止。</Text>
          <Button loading={stop.isPending} onClick={() => stop.mutate()}>重新停止并核对设备状态</Button>
        </Stack>
      </Alert>}
      {terminal && !diagnostic && <Group>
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
