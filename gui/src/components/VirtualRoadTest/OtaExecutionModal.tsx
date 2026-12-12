import { preparationError } from './preparationError'
import { useState } from 'react'
import { Alert, Button, NumberInput, Group, Modal, Select, Stack, Text } from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import {
  archiveExecutionReport, controlExecution, fetchOtaOptions, fetchExecutionDetail,
  fetchExecutionObservations, fetchExecutionStatus, prepareOta, saveOta,
} from '../../api/roadTestService'
import { TrialSceneSettings } from './ScenarioEditorDialog'
import { ConductedBusinessSettings } from './ConductedBusinessSettings'
import { CdlChamberSetup } from './CdlChamberSetup'
import { formatVrtNumber } from './vrtNumber'
import { OtaSetup } from './OtaSetup'
import type { OtaPreparation, OtaSelection, ExecutionStatus } from '../../types/roadTest'
import { TestReportModal } from './TestReportModal'
import { ExecutionObservations } from './ExecutionObservations'

const labels: Record<ExecutionStatus, string> = {
  idle: '等待启动', initializing: '正在初始化', configured: '配置完成', running: '运行中',
  paused: '已暂停', stopped: '已停止', failed: '执行失败', completed: '执行完成',
}
const fields = [
  ['实验室', 'labs', 'lab_profile_id'], ['暗室', 'chambers', 'chamber_id'], ['信道工程', 'assets', 'asset_id'],
] as const

export function OtaExecutionModal({ opened, onClose, scenario, initialId, initialSelection, onViewExecution, channelName, lockChannel = false }: {
  opened: boolean
  onClose: () => void
  scenario: { id: string; name: string }
  onViewExecution?: (id: string) => void
  initialSelection?: OtaSelection
  channelName?: string
  lockChannel?: boolean
  initialId?: string
}) {
  const cache = useQueryClient()
  const key = 'vrt-ota:' + scenario.id + (initialSelection?.road_project?.version || '')
  const [id, setId] = useState(() => initialId || (!initialSelection && sessionStorage.getItem(key)) || '')
  const [selection, setSelection] = useState<OtaSelection>(initialSelection ?? {
    scenario_id: scenario.id, direction: 'downlink', lab_profile_id: null, chamber_id: null, asset_id: null,
  })
  const [report, setReport] = useState(false)
  const options = useQuery({ queryKey: ['vrt-ota-options'], queryFn: fetchOtaOptions, enabled: opened })
  const detail = useQuery({ queryKey: ['vrt-detail', id], queryFn: () => fetchExecutionDetail(id), enabled: opened && !!id })
  const missing = isAxiosError(detail.error) && detail.error.response?.status === 404
  const matches = !missing && detail.data?.mode === 'ota' && (initialId === id || detail.data.scenario_id === selection.scenario_id)
  const preview = useQuery({ queryKey: ['vrt-ota-prepare', selection], placeholderData: previous => previous, queryFn: () => prepareOta(selection), enabled: opened && !id })
  const snapshot: OtaPreparation | undefined = id ? (matches && detail.data?.config.ota || undefined) : preview.data
  const state = useQuery({
    queryKey: ['vrt-status', id], queryFn: () => fetchExecutionStatus(id),
    enabled: opened && matches, refetchInterval: opened && matches ? 2000 : false,
  })
  const status = state.data?.status
  const stopPending = false
  const terminal = status === 'failed' || status === 'completed' || status === 'stopped'
  const samples = useQuery({ queryKey: ['vrt-samples', id], queryFn: () => fetchExecutionObservations(id),
    enabled: opened && matches, refetchInterval: opened && matches && !terminal ? 2000 : false })
  const save = useMutation({
    mutationFn: () => saveOta(snapshot?.asset?.kind === 'standard_cdl' && snapshot.calibration_id
      ? {...selection, calibration_id:snapshot.calibration_id} : selection),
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
  const canStart = snapshot?.ready === true && snapshot.asset?.mock_only === true
    && mode === 'simulated'
    && (snapshot.calibration?.mock_only === true || snapshot.calibration?.source === 'system_route_calibration')
  const controlling = start.isPending || stop.isPending
  const archive = useMutation({ mutationFn: () => archiveExecutionReport(id) })
  function retry() {
    if (!snapshot && detail.data) setSelection(previous => ({ ...previous, scenario_id: detail.data!.scenario_id }))
    if (snapshot) setSelection({ scenario_id: snapshot.scenario_id, direction: 'downlink', lab_profile_id: snapshot.lab_profile_id,
      chamber_id: snapshot.chamber_id, asset_id: snapshot.asset_id, device_configuration_key:snapshot.device_configuration_key, channel_reference:snapshot.channel_reference, road_project:snapshot.road_project, scene_edits:snapshot.scene_edits,test_settings:snapshot.test_settings, target_field_v_m:snapshot.target_field_v_m, standard_station_id:snapshot.standard_station_id, calibration_id:snapshot.calibration_id, dut_profile_id:snapshot.dut_profile_id ?? null, sim_profile_id:snapshot.sim_profile_id ?? null })
    const storedKey = key
    if (sessionStorage.getItem(storedKey) === id) sessionStorage.removeItem(storedKey)
    setId(''); archive.reset(); start.reset(); stop.reset(); save.reset()
  }
  const error = stop.error || start.error || save.error || archive.error || state.error || samples.error || detail.error || preview.error || options.error
  return <Modal opened={opened} onClose={onClose} closeOnEscape={!report} closeOnClickOutside={!report} title="辐射测试准备与执行" size="xl">
    <Stack>
      <Text fw={600}>{id ? snapshot?.scenario_snapshot?.name || '已保存的辐射执行' : scenario.name} · 下行 OTA</Text>
      {!id && <TrialSceneSettings scenario={{id:selection.scenario_id}} edits={selection.scene_edits} onChange={scene_edits=>{
        setSelection(previous=>({...previous,scene_edits}))
      }}/>}
      <Text fw={600}>本次网络、终端和业务</Text>
      {!id && (selection.test_settings || snapshot?.scenario_snapshot?.traffic) && <ConductedBusinessSettings settings={selection.test_settings} frequency={snapshot?.operating_frequency_mhz}
        preset={snapshot?.scenario_snapshot} onChange={test_settings=>setSelection(prev=>({...prev,test_settings}))} mockOnly={false}/>}
      <Text fw={600}>启动检查 · 设备、工程和校准</Text>
      {lockChannel && <Group>
        <Text>本次测试信道：{id ? snapshot?.asset?.name || channelName : channelName}</Text>
        {!id && <Button variant="subtle" disabled={save.isPending} onClick={onClose}>更换测试信道</Button>}
      </Group>}
      {fields.filter(([, , field]) => !lockChannel || field !== 'asset_id').map(([label, list, field]) => <Select key={field} label={label} value={id ? snapshot?.[field] || null : selection[field]}
        disabled={!!id || save.isPending || !!selection.device_configuration_key || (lockChannel && field === 'asset_id')} placeholder={'请选择' + label} clearable searchable
        data={(options.data?.[list] || []).map(x => ({ value: x.id, label: x.name }))}
        onChange={value => { save.reset(); setSelection(previous => {
          const resetAsset = lockChannel ? {} : { asset_id: null, channel_reference: null, standard_station_id: null }
          if (field === 'lab_profile_id') {
            const boundChamber = options.data?.labs.find(item => item.id === value)?.chamber_id ?? null
            return { ...previous, lab_profile_id: value, calibration_id: null, chamber_id: boundChamber, ...resetAsset }
          }
          return field === 'chamber_id'
            ? { ...previous, chamber_id: value, calibration_id: null, ...resetAsset }
            : { ...previous, asset_id: value, calibration_id: null, channel_reference: null, standard_station_id: null }
        }) }} />)}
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
      {!id && snapshot?.asset?.kind === 'standard_cdl' && <Select label="标准 CDL 发射基站"
        value={selection.standard_station_id ?? snapshot.asset.station_id ?? null}
        data={(snapshot.scenario_snapshot.base_stations ?? []).map(bs => ({value:bs.bs_id,label:bs.name+' · '+bs.antenna_config}))}
        onChange={value=>setSelection(previous=>({...previous,standard_station_id:value}))}/>}
      {!id && <NumberInput label="本次测试区目标场强（V/m，仅记录）" min={0} value={selection.target_field_v_m ?? ''}
        onChange={v=>setSelection(prev=>({...prev,target_field_v_m:typeof v==='number'?v:null}))}/>}
      {!id && snapshot?.chamber_id && !preview.isPlaceholderData && !preview.isError &&
        <CdlChamberSetup key={[selection.lab_profile_id,selection.chamber_id,selection.asset_id].join('/')} snapshot={snapshot}
          selectCalibration={calibration_id=>setSelection(previous=>({...previous,calibration_id}))} />}
      {snapshot && <OtaSetup snapshot={snapshot} />}
      {!id && <Button disabled={!snapshot || preview.isFetching || preview.isError || preview.isPlaceholderData} loading={save.isPending} onClick={() => save.mutate()}>保存准备记录</Button>}
      {id && <Text>执行编号 {id} · 服务端状态 {status ? labels[status] : '尚未取得'}</Text>}
      {state.data && <Text>服务端进度 {formatVrtNumber(state.data.progress_percent)}% · 已用 {formatVrtNumber(state.data.elapsed_time_s)} 秒</Text>}
      {state.data?.last_error && <Alert color="red">{state.data.last_error}</Alert>}
      {state.data?.warnings.map((message, i) => <Text key={i}>{message}</Text>)}
      {error && <Alert color="red" title="请求失败">{preparationError(error)}</Alert>}
      {!terminal && <Group>
        <Button disabled={!id || !canStart || detail.isError || status !== 'idle' || controlling || state.isError}
          onClick={() => start.mutate()}>启动辐射测试</Button>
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
      {terminal && <Group>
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
