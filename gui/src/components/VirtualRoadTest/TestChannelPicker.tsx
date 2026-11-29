import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Button, Paper, SegmentedControl, Select, Stack, Text, TextInput } from '@mantine/core'
import { isAxiosError } from 'axios'
import client from '../../api/client'
import { fetchScenarios } from '../../api/roadTestService'
import { ConductedExecutionModal } from './ConductedExecutionModal'
import { OtaExecutionModal } from './OtaExecutionModal'
import { ProjectPreparation, type Project, type Scene } from './ProjectPreparation'

type Mode = 'conducted' | 'ota'
type Kind = 'cdl' | 'smu' | 'mpdb'
type Channel = { kind: Kind; id: string; name: string; modes: Mode[]; path?: string; sha256?:string; reason?: string; project?: Project | Scene }
const kinds: Record<Kind, string> = { cdl: '标准 CDL', smu: '已登记的 .smu', mpdb: 'MPDB 工程' }
const modes = { conducted: '传导', ota: 'OTA' }
const keyOf = (c: Channel) => c.kind + ':' + c.id + (c.kind === 'smu' ? ':' + (c.sha256 || '') : '')

export function TestChannelPicker() {
  const cache = useQueryClient()
  const [mode, setMode] = useState<Mode>('conducted')
  const [id, setId] = useState<string | null>(null)
  const [scenarioId, setScenarioId] = useState<string | null>(null)
  const [open, setOpen] = useState(false)
  const [name, setName] = useState('')
  const channels = useQuery({queryKey:['vrt-test-channels'], queryFn:async () =>
    (await client.get<Channel[]>('/road-test/test-channels')).data})
  const selected = channels.data?.find(c => keyOf(c) === id)
  const project = selected?.project
  const scene = project && 'version' in project ? project : undefined
  const scenarios = useQuery({queryKey:['scenarios', null, null], queryFn:() => fetchScenarios(), enabled:!!selected && !project})
  const scenario = scenarios.data?.find(s => s.id === scenarioId)
  const archive = useMutation({mutationFn:async () => {
    if (!project) throw new Error('请选择 MPDB 工程')
    return (await client.post<Scene>(`/channel-assets/mpdb-projects/${project.source_id}/${project.project_id}/scene`, {name:name.trim()})).data
  }, onSuccess:async saved => {
    await Promise.all([cache.invalidateQueries({queryKey:['vrt-test-channels']}), cache.invalidateQueries({queryKey:['mpdb-road-scenes']})])
    setId('mpdb:' + saved.source_sha256 + '/' + saved.version)
  }})
  const error = channels.error || scenarios.error || archive.error
  const groups = Object.entries(kinds).map(([kind, label]) => {
    const items = (channels.data || []).filter(c => c.kind === kind).map(c => ({value:keyOf(c), label:c.project ? c.name + ' · ' + modes[c.project.mode] + ' · ' + c.project.project_id.slice(0, 8) : c.name}))
    return {group:label + '（' + items.length + '）', items}
  })
  const mismatch = selected && !selected.modes.includes(mode)
  const reason = selected?.reason || (mismatch && selected
    ? (selected.kind === 'cdl' ? '标准 CDL 生成的是暗室探头波形，本次传导测试需要车载接收口工程。'
      : '该工程登记用于' + selected.modes.map(m => modes[m]).join('、') + '，本次选择的是' + modes[mode] + '。') : null)
  return <Paper withBorder p="md"><Stack gap="sm">
    <SegmentedControl aria-label="本次测试模式" value={mode} disabled={archive.isPending}
      onChange={value => {setMode(value as Mode);setOpen(false)}} data={[{value:'conducted',label:'传导'},{value:'ota',label:'OTA'}]}/>
    {channels.isSuccess && <Text size="sm">{groups.map(g => g.group).join(' · ')}</Text>}
    <Select label="测试信道" placeholder={channels.isPending?'正在读取信道':'按名称选择'} searchable value={id}
      disabled={archive.isPending} nothingFoundMessage="没有符合条件的信道" data={groups.filter(g => g.items.length)}
      onChange={value=>{setId(value);setName('');setOpen(false);archive.reset()}}/>
    {id && !selected && channels.isSuccess && <Alert color="orange">所选信道的文件或登记已改变，请重新选择。</Alert>}
    {selected?.path && <Text size="sm">登记的设备路径：{selected.path}</Text>}
    {reason && <Alert color="orange">{reason}</Alert>}
    {selected && !reason && (project ? (scene ? <ProjectPreparation key={id} scene={scene} initiallyExpanded/> : <>
      <TextInput label="场景版本名称" value={name} onChange={e=>setName(e.currentTarget.value)}/>
      <Button disabled={!name.trim()} loading={archive.isPending} onClick={()=>archive.mutate()}>保存版本并准备测试</Button>
    </>) : <>
      <Select label="本次测试场景" searchable value={scenarioId} onChange={setScenarioId}
        data={(scenarios.data || []).map(s=>({value:s.id,label:s.name + ' · ' + (s.source === 'standard' ? '标准场景' : '自定义场景') + ' · ' + s.id.slice(0, 8)}))}/>
      <Button disabled={!scenario} onClick={()=>setOpen(true)}>用此信道准备测试</Button>
      {open && scenario && (mode === 'ota'
        ? <OtaExecutionModal opened lockChannel onClose={()=>setOpen(false)} scenario={scenario}
            initialSelection={{scenario_id:scenario.id,asset_id:selected.id,channel_reference:{kind:selected.kind === 'smu'?'smu':'cdl', sha256:selected.sha256},lab_profile_id:null,chamber_id:null,direction:'downlink'}}/>
        : <ConductedExecutionModal opened lockChannel onClose={()=>setOpen(false)} scenario={scenario}
            initialSelection={{scenario_id:scenario.id,asset_id:selected.id,channel_reference:{kind:selected.kind === 'smu'?'smu':'cdl', sha256:selected.sha256},lab_profile_id:null,topology_id:null,direction:'downlink'}}/>)}
    </>)}
    {error && <Alert color="red">{isAxiosError(error) && typeof error.response?.data?.detail === 'string' ? error.response.data.detail : error.message}</Alert>}
  </Stack></Paper>
}
