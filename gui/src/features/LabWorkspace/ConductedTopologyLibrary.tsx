import { useState } from 'react'
import { Alert, Button, Select, Stack, Table, Text, TextInput, NumberInput } from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import client from '../../api/client'
import { fetchConductedOptions } from '../../api/roadTestService'
import { preparationError } from '../../components/VirtualRoadTest/preparationError'
import type { components } from '../../types/api.generated'
import { useOperationalLab } from '../OperationalLab'

interface Maintenance {
  topology_id: string | null
  revision: string
  changes: {changed_at:string; new_cable:string; paths:{tx:number;rx:number}[]}[]
}

export function ConductedTopologyLibrary() {
  const { selectedLabProfileId, loading, error } = useOperationalLab()
  if (loading || error || !selectedLabProfileId) return <Text>请选择可读取的实验室。</Text>
  return <WiringEditor key={selectedLabProfileId} lab={selectedLabProfileId}/>
}

function WiringEditor({lab}:{lab:string}) {
  const cache = useQueryClient()
  const [choice, select] = useState<string|null>(null)
  const [edge, setEdge] = useState<string|null>(null)
  const [cable, setCable] = useState('')
  const [ports,setPorts] = useState<Record<string,number>>({})
  const options = useQuery({queryKey:['vrt-options'],queryFn:fetchConductedOptions})
  const state = useQuery({queryKey:['conducted-maintenance',lab],
    queryFn:async ()=>(await client.get<Maintenance>('/road-test/conducted/labs/'+lab+'/wiring')).data})
  const id = choice ?? state.data?.topology_id
  const topology = useQuery({queryKey:['conducted-rf-topology',id],enabled:!!id,
    queryFn:async () => {
      const response = await client.get<components['schemas']['NetworkTopology']>('/road-test/topologies/'+id)
      return { ...response.data, digest: response.headers['x-wiring-digest'] }
    }})
  const graph = topology.data
  const update = useMutation({mutationFn:async (action:'use'|'replace'|'ports')=>{
    const args = {lab_profile_id:lab, topology_id:id}
    const {data:validation} = await client.post('/road-test/topologies/'+id+'/validate')
    if (!validation.is_valid) throw new Error(validation.errors.join('；'))
    return (await client.post<Maintenance>('/road-test/conducted/maintenance',{...args,
      confirmed_preview:graph?.digest,previous_revision:state.data?.revision,
      ...(action==='replace' ? {connection_id:edge,new_cable:cable} : {}),
      ...(action==='ports' ? {emulator_ports:ports} : {})})).data
  },onSuccess:async data=>{
    cache.setQueryData(['conducted-maintenance',lab],data)
    setCable('');setEdge(null);setPorts({});select(data.topology_id)
    await Promise.all(['vrt-options','project-conditions','vrt-prepare','vrt-test-channels'].map(k=>cache.invalidateQueries({queryKey:[k]})))
  }})
  const failure = update.error || state.error || options.error || topology.error
  const devices = graph && [graph.base_station,graph.channel_emulator,graph.dut]
  const name=(key:string)=>devices?.find(d=>d.device_id===key)?.name||key
  return <Stack>
    <Select label="传导射频拓扑" value={id || null} disabled={update.isPending} onChange={v=>{select(v);setEdge(null);setPorts({});update.reset()}} searchable
      data={(options.data?.topologies??[]).map(t=>({value:t.id,label:t.name+' · '+t.id.slice(0,8)}))}/>
    {graph && <>
      <Table><Table.Thead><Table.Tr><Table.Th>起点</Table.Th><Table.Th>端口</Table.Th><Table.Th>终点</Table.Th><Table.Th>端口</Table.Th></Table.Tr></Table.Thead>
        <Table.Tbody>{graph.connections.map(c=><Table.Tr key={c.connection_id}><Table.Td>{name(c.source_device_id)}</Table.Td><Table.Td>{c.source_port}</Table.Td>
          <Table.Td>{name(c.target_device_id)}</Table.Td><Table.Td>{c.target_port}</Table.Td></Table.Tr>)}</Table.Tbody></Table>
      <Button disabled={!state.data || update.isPending} onClick={()=>update.mutate('use')}>保存为本实验室当前接线</Button>
      {id===state.data?.topology_id && <>
        <details><summary>修改仿真器端口接线</summary>
          {graph.connections.map(c=><NumberInput key={c.connection_id} min={1} allowDecimal={false}
            label={name(c.source_device_id)+' '+c.source_port+' → '+name(c.target_device_id)+' '+c.target_port+' 的仿真器端口'}
            value={ports[c.connection_id] ?? (c.target_device_id===graph.channel_emulator.device_id?c.target_port:c.source_port)}
            onChange={v=>{if(typeof v==='number')setPorts(previous=>({...previous,[c.connection_id]:v}))}}/>)}
          <Button disabled={!Object.keys(ports).length || update.isPending} onClick={()=>update.mutate('ports')}>保存本实验室的新接法</Button>
        </details>
        <Select label="同端口更换的电缆" value={edge} onChange={setEdge} data={graph.connections.map(c=>({value:c.connection_id,
          label:name(c.source_device_id)+' '+c.source_port+' → '+name(c.target_device_id)+' '+c.target_port}))}/>
        <TextInput label="新电缆标识" value={cable} onChange={e=>setCable(e.currentTarget.value)}/>
        <Button disabled={!edge || !cable.trim() || update.isPending} onClick={()=>update.mutate('replace')}>登记换线并查看复校范围</Button>
      </>}
    </>}
    {state.data?.changes.slice().reverse().map((c,i)=><Text key={c.changed_at+i}>{c.changed_at} · {c.new_cable} · 换线时涉及的发射→接收路径：{c.paths.map(p=>p.tx+'→'+p.rx).join('、')}</Text>)}
    {failure && <Alert color="red">{preparationError(failure)}</Alert>}
  </Stack>
}
