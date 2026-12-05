import { DeviceProjectLinks } from './DeviceProjectLinks'
import { useRef, useState, type Dispatch, type SetStateAction } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Paper, SegmentedControl, Select, Stack, Text, TextInput } from '@mantine/core'
import { isAxiosError } from 'axios'
import client from '../../api/client'
import { fetchScenarios } from '../../api/roadTestService'
import { ConductedWiring } from './ConductedWiring'
import { ConductedExecutionModal } from './ConductedExecutionModal'
import { OtaExecutionModal } from './OtaExecutionModal'
import { ProjectPreparation, type Project, type Scene } from './ProjectPreparation'

import { useTestChannelLibrary, type Channel, type Kind, type Mode } from './useTestChannelLibrary'
const kinds: Record<Kind, string> = { cdl: '标准 CDL', standard_cdl_conducted:'标准 CDL 传导工程', smu: '已登记的 .smu', mpdb: 'MPDB 工程', manifest:'实验室模拟清单' }
const modes = { conducted: '传导', ota: 'OTA' }
const keyOf = (c: Channel) => c.kind + ':' + c.id + (c.kind === 'manifest' ? ':' + c.modes[0] + ':' + c.sha256 : c.kind === 'smu' ? ':' + (c.sha256 || '') : '')

function utcTime(value?: string | null) {
  if (!value || !/(Z|[+-]\d\d:\d\d)$/i.test(value)) return null
  const date = new Date(value)
  return Number.isFinite(date.valueOf()) ? date.toISOString().slice(0, 19).replace('T', ' ') + ' UTC' : null
}

function projectOption(name: string, project: Project) {
  const frequency = project.carrier_hz
  const delay = project.model_settings?.delay_spread_ns
  const generated = utcTime(project.generated_at)
  const modified = utcTime(project.package_modified_at)
  return [name, modes[project.mode], project.project_id.slice(0, 8),
    typeof frequency === 'number' && Number.isFinite(frequency) && frequency > 0 ? '载频 ' + frequency / 1e9 + ' GHz' : '载频未记录',
    project.source_kind !== 'standard_cdl_conducted' ? '时延扩展无单一模型设定'
      : typeof delay === 'number' && Number.isFinite(delay) && delay > 0 ? '时延扩展 ' + delay + ' ns' : '时延扩展未记录',
    generated ? '首次生成时间 ' + generated : '生成时间未记录',
    !generated && (modified ? '本机文件修改时间 ' + modified : '本机文件修改时间不可用'),
  ].filter(Boolean).join(' · ')
}

export type Choice = {configurationKey?:string;sourceVersion?:string;mode:Mode; id:string|null; scenarioId:string|null}
function limitations(channel:Channel, mode:Mode) {
  const issues:string[] = []
  if (!channel.modes.includes(mode) && channel.modes.length) {
    issues.push(channel.kind === 'cdl' ? '当前标准 CDL 生成的是暗室探头波形。请选择 OTA，或选择下行四发两收的传导工程。'
      : '该工程登记用于' + channel.modes.map(m=>modes[m]).join('、') + '。请切换模式或更换工程。')
  }
  if (channel.reason) issues.push(channel.reason + (channel.kind === 'smu'
    ? (channel.sha256 ? ' 请核对所选实验室的接线登记。' : ' 请在信道工作台扫描 F64 工程并确认同步。')
    : ' 请恢复已保存的工程包。'))
  if (mode === 'conducted' && channel.project?.mode === 'conducted' &&
      (channel.project.tx_ports.length !== 4 || channel.project.rx_ports.length !== 2))
    issues.push('该工程有 ' + channel.project.tx_ports.length + ' 个发射口和 ' + channel.project.rx_ports.length + ' 个接收口。当前下行传导执行需要四发两收，请更换工程。')
  if (mode === 'conducted' && channel.kind === 'smu' && channel.mimo && !['2x2', '4x2'].includes(channel.mimo.toLowerCase()))
    issues.push('该设备工程登记为 ' + channel.mimo + '。请选择两发两收或四发两收的下行传导工程。')
  if (mode==='conducted' && channel.kind==='smu' && channel.sha256 && !channel.mimo)
    issues.push('设备工程的端口规模待核对。请补齐工程配置并重新扫描。')
  return issues
}

export function TestChannelPicker({choice, change, onViewHistory}: {
  choice:Choice; change:Dispatch<SetStateAction<Choice>>; onViewHistory:import('./index').SceneHistoryLink
}) {
  const cache = useQueryClient()
  const {mode,id,scenarioId} = choice
  const setId = (id:string|null) => change(prev=>({...prev,id,configurationKey:undefined,sourceVersion:undefined}))
  const [open, setOpen] = useState(false)
  const channelInput = useRef<HTMLInputElement>(null)
  const [readyOnly, setReadyOnly] = useState(false)
  const [name, setName] = useState('')
  const channels = useTestChannelLibrary(scenarioId)
  const selected = channels.data?.channels.find(c => keyOf(c) === id)
  const pinned = channels.data?.device_configurations.find(r=>r.configuration_key===choice.configurationKey && r.asset_id===selected?.id && r.asset_sha256===selected?.sha256 && r.mode===mode && (!choice.sourceVersion || r.source_available && r.version===choice.sourceVersion))
  const prepare = (next: Choice) => {change(p=>({...next,scenarioId:p.scenarioId}));setOpen(!!scenarioId && !!next.configurationKey)}
  const pinnedFields = pinned ? {device_configuration_key:pinned.configuration_key,lab_profile_id:pinned.lab_id,
    ...(pinned.source_available && pinned.source_sha256 && pinned.version ? {road_project:{source_sha256:pinned.source_sha256,version:pinned.version}} : {})} : {}
  const canPrepare = !choice.configurationKey || !!pinned
  const workingPoint = choice.configurationKey ? pinned : selected
  const project = selected?.project
  const scene = project && 'version' in project ? project : undefined
  const scenarios = useQuery({queryKey:['scenarios', null, null], queryFn:() => fetchScenarios()})
  const scenario = scenarios.data?.find(s => s.id === scenarioId)
  const archive = useMutation({mutationFn:async ({project, name}: {project:Project; name:string; selection:Choice}) => {
    return (await client.post<Scene>(`/channel-assets/mpdb-projects/${project.source_id}/${project.project_id}/scene`, {name})).data
  }, onSuccess:async (saved, {selection}) => {
    await cache.invalidateQueries({queryKey:['vrt-test-channels']})
    change(current => current === selection
      ? {...current, id:'mpdb:' + saved.source_sha256 + '/' + saved.version, configurationKey:undefined, sourceVersion:undefined}
      : current)
  }})
  const error = channels.error || scenarios.error || archive.error
  const ready = channels.data?.channels.filter(c=>!limitations(c,mode).length) ?? []
  const groupChannels = (channels: Channel[]) => Object.entries(kinds).map(([kind, label]) => {
    const items = channels.filter(c => c.kind === kind).map(c => ({value:keyOf(c), label:c.project ? projectOption(c.name,c.project) : c.kind==='manifest' ? c.name+' · '+modes[c.modes[0]]+' · '+c.sha256?.slice(0,8) : c.name}))
    return {group:label + '（' + items.length + '）', items}
  })
  const groups = groupChannels(channels.data?.channels ?? [])
  const options = readyOnly ? groupChannels(ready) : groups
  const issues = selected ? limitations(selected,mode) : []
  const history = (executionId:string, sceneId:string, sceneName:string) => onViewHistory({id:sceneId,name:sceneName},{id:executionId,mode})
  return <Paper withBorder p="md"><Stack gap="sm">
    {scenario && <Text fw={600}>{scenario.name} · {modes[mode]}测试准备</Text>}
    <SegmentedControl aria-label="本次测试模式" value={mode} disabled={archive.isPending}
      onChange={value => {change(prev=>({...prev,mode:value as Mode,configurationKey:undefined,sourceVersion:undefined}));setOpen(false)}} data={[{value:'conducted',label:'传导'},{value:'ota',label:'OTA'}]}/>
    {channels.isSuccess && <Text size="sm">{channels.data.read_errors.length ? '已读取' : '已登记'}：{groups.map(g => g.group).join(' · ')}。本模式可进入准备：{ready.length} 项。</Text>}
    {channels.data && <details open={!!channels.data.read_errors.length || !channels.data.channels.some(c=>c.kind==='mpdb')}>
      <summary>工程读取位置</summary>
      <Text size="sm">页面服务 {window.location.origin} · 数据库 {channels.data.database}</Text>
      <Text size="sm">MPDB 工程目录 {channels.data.directory}（已生成包在 mpdb-projects，已保存版本在 road-scenes）</Text>
      {channels.data.read_errors.map(e=><Text key={e} c="red">{e}</Text>)}
      {!channels.data.channels.some(c=>c.kind==='mpdb') && <Text>{channels.data.read_errors.length
        ? '有工程读取失败，当前无法确认总数。请核对目录权限和工程清单。'
        : '本服务在上述目录未找到 MPDB 工程。请核对持久目录，或在信道工作台从 MPDB 生成工程。'}</Text>}
    </details>}
    <Select ref={channelInput} label="测试信道" placeholder={channels.isPending?'正在读取信道':'按名称选择'} searchable value={id}
      disabled={archive.isPending} nothingFoundMessage="没有符合条件的信道" data={options.filter(g => g.items.length)} onDropdownClose={()=>setReadyOnly(false)}
      onChange={value=>{setId(value);setName('');setOpen(false);archive.reset()}}/>
    {!id && scenario && <Text size="sm">请选择本次{modes[mode]}测试使用的信道。</Text>}
    {id && !selected && channels.isSuccess && <Alert color="orange">所选信道的文件或登记已改变，请重新选择。</Alert>}
    {selected?.kind==='smu' && <DeviceProjectLinks onPrepare={prepare} key={id} assetId={selected.id} onChoose={r=>{change(p=>({...p,configurationKey:undefined,sourceVersion:undefined,mode:r.mode,id:'mpdb:'+r.source_sha256+'/'+r.version}));setOpen(false)}}/>}
    {project?.source_sha256 && selected?.kind==='mpdb' && <DeviceProjectLinks onPrepare={prepare} key={id} source={project.source_sha256} version={scene?.version} mode={project.mode}
      onChoose={r=>{change(p=>({...p,mode:r.mode,id:'smu:'+r.asset_id+':'+r.asset_sha256}));setOpen(false)}}/>}
    {selected?.path && <Text size="sm">登记的设备路径：{selected.path}</Text>}
      <Select label="本次测试场景" searchable value={scenarioId} clearable onChange={scenarioId=>{change(prev=>({...prev,scenarioId}));setOpen(false)}}
        data={(scenarios.data || []).map(s=>({value:s.id,label:s.name + ' · ' + (s.source === 'standard' ? '标准场景' : '自定义场景') + ' · ' + s.id.slice(0, 8)}))}/>
    {workingPoint?.center_mhz != null && <Text size="sm">设备工程中心频率 {workingPoint.center_mhz} MHz · 带宽 {workingPoint.bandwidth_mhz ?? '未登记'} MHz</Text>}
    {!!workingPoint?.network_notes?.length && <Alert color="orange">{workingPoint.network_notes.join(' ')} 进入准备后可在本次网络设置中调整工作点。</Alert>}
    {choice.configurationKey && !channels.isFetching && !pinned && <Alert color="orange">所选实验室配置已变化。请重新选择设备文件与接线。</Alert>}
    {pinned && <Text>本次使用 {pinned.lab_name} · {pinned.configuration_name} · {pinned.asset_name}。{!scenarioId && '请选择本次测试场景。'}</Text>}
    {issues.map(issue=><Alert key={issue} color="orange">{issue}</Alert>)}
    {channels.isSuccess && (issues.length > 0 || !selected) && (ready.length > 0
      ? <Button variant="light" onClick={() => {
          setReadyOnly(true)
          channelInput.current?.focus()
          channelInput.current?.click()
        }}>{id ? '改选' : '选择'}可准备的{modes[mode]}信道</Button>
      : channels.data.read_errors.length ? <Text>已读取的信道中没有可准备项。请展开“工程读取位置”查看读取失败的原因。</Text>
      : <Text>当前没有可准备的{modes[mode]}信道。请到信道工作台生成相应模式的信道工程，或在“厂商文件”扫描并同步已有设备工程。</Text>)}
    {!choice.configurationKey && mode==='conducted' && selected?.kind==='smu' && selected.sha256 && ['2x2', '4x2'].includes(selected.mimo?.toLowerCase() ?? '') &&
      (scenarioId ? <ConductedWiring key={selected.id+selected.sha256+scenarioId} scenarioId={scenarioId} assetId={selected.id} sha256={selected.sha256}/>
        : <Text size="sm">接线登记待核对：请先选择本次测试场景。</Text>)}
    {selected && !issues.length && (project ? (scene ? (scene.mode === 'conducted' && !scenarioId ? <Text>请选择本次测试场景，再核对实验室接线。</Text> : <ProjectPreparation onPrepare={prepare} key={id + String(scenarioId)} scene={scene} scenarioId={scenarioId} initiallyExpanded onViewExecution={(executionId,sceneId)=>history(executionId,sceneId,scenario?.name || scene.name)}/>) : <>
      <TextInput label="场景版本名称" value={name} onChange={e=>setName(e.currentTarget.value)}/>
      <Button disabled={!name.trim()} loading={archive.isPending} onClick={()=>archive.mutate({selection:choice, project, name:name.trim()})}>保存版本并准备测试</Button>
    </>) : <>
      <Button disabled={!scenario || !canPrepare} onClick={()=>setOpen(true)}>用此信道准备测试</Button>
      {open && scenario && canPrepare && (mode === 'ota'
        ? <OtaExecutionModal opened lockChannel channelName={kinds[selected.kind]+" · "+selected.name} onViewExecution={executionId=>history(executionId,scenario.id,scenario.name)} onClose={()=>setOpen(false)} scenario={scenario}
            initialSelection={{scenario_id:scenario.id,asset_id:selected.id,channel_reference:{kind:selected.kind==='manifest'?'ota_manifest':selected.kind==='smu'?'smu':'cdl', sha256:selected.sha256},lab_profile_id:null,chamber_id:pinned?.configuration_id??null,direction:'downlink',...pinnedFields}}/>
        : <ConductedExecutionModal opened lockChannel channelName={kinds[selected.kind]+" · "+selected.name} onViewExecution={executionId=>history(executionId,scenario.id,scenario.name)} onClose={()=>setOpen(false)} scenario={scenario}
            initialSelection={{scenario_id:scenario.id,asset_id:selected.id,channel_reference:{kind:selected.kind==='manifest'?'asc_manifest':selected.kind==='smu'?'smu':'cdl', sha256:selected.sha256},lab_profile_id:null,topology_id:pinned?.configuration_id??null,direction:'downlink',...pinnedFields}}/>)}
    </>)}
    {error && <Alert color="red">{isAxiosError(error) && typeof error.response?.data?.detail === 'string' ? error.response.data.detail : error.message}</Alert>}
  </Stack></Paper>
}
