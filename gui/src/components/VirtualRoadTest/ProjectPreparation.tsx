import { PropsimBuildPanel } from './PropsimBuildPanel'
import { ConductedWiring } from './ConductedWiring'
import { isAxiosError } from 'axios'
import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Select, SegmentedControl, Stack, Text } from '@mantine/core'
import client from '../../api/client'
import { ConductedExecutionModal } from './ConductedExecutionModal'
import { OtaExecutionModal } from './OtaExecutionModal'
import type { OtaSelection, ConductedSelection } from '../../types/roadTest'

export interface Project {
  source_sha256?: string
  source_id: string
  project_id: string
  mode: 'ota' | 'conducted'
  tx_ports: number[]
  rx_ports: number[]
  source_frames?: number
  source_kind?: 'standard_cdl_conducted'
  response_count?: number
  carrier_hz?: number | null
  model_settings?: {delay_spread_ns?: number | null}
  generated_at?: string | null
  package_modified_at?: string | null
}
export interface Scene extends Project {
  package_sha256?: string
  version: string
  source_sha256: string
  available: boolean
  name: string
  carrier_hz: number
  time_source: string | null
}
export function clockLabel(source: string | null) {
  if (!source) return '源帧时间未核验'
  if (source === 'operator_constant_speed') return '按距离和恒速推算时间'
  if (source === 'operator_segment_durations') return '采用逐段指定的时长'
  return '时间来源：' + source
}
export function projectLabel(p: Project) {
  return (p.mode === 'ota' ? '空口' : '传导') + ' · ' + p.tx_ports.length + ' 发 ' + p.rx_ports.length + ' 收 · ' +
    (p.source_kind==='standard_cdl_conducted' ? p.response_count+' 个生成响应' : p.source_frames+' 个源帧')
}
interface Conditions {
  reasons: string[]
  registrations: { name: string; scenario_id: string; asset_kind: string; selection: ConductedSelection | OtaSelection; ready: boolean; reasons: string[] }[]
}
export function ProjectPreparation({scene, initiallyExpanded=false, scenarioId, onViewExecution,onPrepare}: {scene: Scene; initiallyExpanded?:boolean; scenarioId?:string|null;onPrepare?:(choice:import("./TestChannelPicker").Choice)=>void; onViewExecution?:(id:string,scenarioId:string)=>void}) {
  const [chosen, configure] = useState<ConductedSelection | OtaSelection | null>(null)
  const [expanded, expand] = useState(initiallyExpanded)
  const [lab, selectLab] = useState<string | null>(null)
  const [playbackMode, setPlaybackMode] = useState('simulated')
  const matchProject = scene.mode === 'conducted' && !!scenarioId
  const backend = scene.mode === 'ota' ? 'ota' : 'conducted'
  const options = useQuery({queryKey:['project-labs', backend], enabled:expanded,
    queryFn:async () => (await client.get<{labs:{id:string;name:string}[]}>('/road-test/'+backend+'/options')).data})
  const check = useQuery({queryKey:['project-conditions',scene.source_sha256,scene.version,lab,scenarioId,playbackMode],enabled:expanded,
    queryFn:async () => (await client.get<Conditions>('/road-test/project-capabilities/'+scene.source_sha256+'/'+scene.version,
      {params:{lab_id:lab || undefined, scenario_id:scenarioId || undefined, playback_mode:matchProject ? playbackMode : undefined}})).data})
  const registrations = check.data?.registrations.filter(r=>!scenarioId || r.scenario_id===scenarioId)
  const error = check.error || options.error
  return <Stack gap="xs">
    <Button variant="light" onClick={()=>expand(!expanded)}>{expanded?'收起准备条件':'准备测试'}</Button>
    {chosen && "topology_id" in chosen && <ConductedExecutionModal opened lockChannel channelName={scene.name + (scene.source_kind==='standard_cdl_conducted'?' · 标准 CDL 传导工程':' · MPDB 工程')} onViewExecution={onViewExecution && (id=>onViewExecution(id,chosen.scenario_id))} onClose={()=>configure(null)} initialSelection={chosen} scenario={{id:chosen.scenario_id,name:scene.name}}/>}
    {chosen && "chamber_id" in chosen && <OtaExecutionModal opened lockChannel channelName={scene.name + " · MPDB 工程"} onViewExecution={onViewExecution && (id=>onViewExecution(id,chosen.scenario_id))} onClose={()=>configure(null)} initialSelection={chosen} scenario={{id:chosen.scenario_id,name:scene.name}}/>}
    {expanded && <>
      <Text>{scene.mode==='ota'?'辐射测试 · 当前仅支持模拟硬件':'传导测试 · 按本次工程核对实验室接线'}</Text>
      <Select label="实验室" clearable value={lab} onChange={selectLab}
        data={(options.data?.labs ?? []).map(x=>({value:x.id,label:x.name}))}/>
      {matchProject && <SegmentedControl aria-label="本次播放方式" value={playbackMode} onChange={setPlaybackMode}
        data={[{value:'simulated', label:'模拟播放'},{value:'real',label:'真机播放'}]}/>}
      {matchProject && lab && <ConductedWiring key={lab} labId={lab}/>}
      {lab && scene.available && !scene.source_kind && <PropsimBuildPanel key={[scene.version,lab].join('/')} scene={scene} lab={lab} onPrepare={onPrepare} onReturned={()=>check.refetch()}/>}
      {error && <Alert color="red">{isAxiosError(error) && typeof error.response?.data?.detail === 'string'
        ? error.response.data.detail : '准备条件读取失败，请重新核对。'}</Alert>}
      {check.isFetching && <Text>正在核对准备条件</Text>}
      {check.data?.reasons.map(r=><Text key={r}>{!lab && r.includes('待选择') ? '待核对：请选择实验室，以读取本工程的接线登记。' : r}</Text>)}
      {scenarioId && check.data && !!check.data.registrations.length && !registrations?.length &&
        <Alert color="orange">本实验室的工程登记属于其他场景。请更换测试场景，或核对本场景的工程登记。</Alert>}
      {matchProject && (registrations?.length ?? 0)>1 && <Text>有多种配置可选，请按接线方案和播放文件选择本次配置。</Text>}
      {registrations?.map((r,i)=><Stack key={i} gap={2}><Text>{r.name} · {r.asset_kind} · {r.ready?'准备检查已通过':'待核对'}</Text>
        <Button variant="light" onClick={()=>configure({...r.selection, road_project: {source_sha256:scene.source_sha256,version:scene.version}})}>{scene.mode === 'conducted'?'配置本次传导测试':r.selection.channel_reference?.kind==='smu'?'核对本次空口设备工程':'配置本次空口模拟测试'}</Button>
        {r.reasons.map(reason=><Text key={reason}>{reason}</Text>)}</Stack>)}
      <Text size="sm">数字孪生使用独立的软件仿真配置。</Text>
    </>}
  </Stack>
}
