import { useState } from 'react'
import { Alert, Button, Select, Stack, Table, Text } from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import client from '../../api/client'
import { fetchConductedOptions } from '../../api/roadTestService'

type Row = { tx:number; rx:number; input_port:number; output_port:number }
type Preview = { preview:string; port_mapping:Row[]; registered:boolean }

type Props = {scenarioId:string; assetId:string; sha256:string; labId?:never} |
  {labId:string; scenarioId?:never; assetId?:never; sha256?:never}

export function ConductedWiring({scenarioId,assetId,sha256,labId}:Props) {
  const cache = useQueryClient()
  const [lab,setLab] = useState<string|null>(null)
  const [topology,setTopology] = useState<string|null>(null)
  const [expanded,setExpanded] = useState(false)
  const options = useQuery({queryKey:['vrt-options'],queryFn:fetchConductedOptions,enabled:expanded})
  const wiring = useMutation({mutationFn:async (confirmed_preview:string|null) => {
    const response = await client.post<Preview>(labId ? '/road-test/conducted/lab-wiring' : '/road-test/conducted/wiring', {
      scenario_id:scenarioId, asset_id:assetId, sha256, lab_profile_id:labId || lab, topology_id:topology, confirmed_preview,
    })
    return response.data
  },onSuccess:async result=>{
    if(result.registered) await Promise.all([cache.invalidateQueries({queryKey:['vrt-test-channels']}),cache.invalidateQueries({queryKey:['vrt-prepare']}),cache.invalidateQueries({queryKey:['project-conditions']})])
  }})
  const validate = useMutation({mutationFn:async()=>{
    const {data} = await client.post<{is_valid:boolean; errors:string[]}>('/road-test/topologies/'+topology+'/validate')
    if(!data.is_valid) throw new Error(data.errors.join('；') || '接线方案验证未通过，请修正端口。')
  }})
  const error=wiring.error || validate.error || options.error
  const busy=wiring.isPending || validate.isPending
  function clear() { wiring.reset(); validate.reset() }
  return <Stack gap="xs">
    <Button variant="subtle" onClick={()=>setExpanded(!expanded)}>{expanded?'收起接线登记':labId?'核对并登记传导接线':'正式测试：登记此工程的传导接线'}</Button>
    {expanded && <>
      {!labId && <Select label="登记接线的实验室" value={lab} disabled={busy} data={(options.data?.labs||[]).map(v=>({value:v.id,label:v.name}))} onChange={v=>{setLab(v);clear()}}/>}
      <Select label="登记用接线方案" value={topology} disabled={busy} data={(options.data?.topologies||[]).map(v=>({value:v.id,label:v.name+' · '+v.id.slice(0,8)}))} onChange={v=>{setTopology(v);clear()}}/>
      <Button variant="light" disabled={!topology || busy} onClick={()=>{wiring.reset();validate.mutate()}}>验证接线方案</Button>
      {validate.isSuccess && <Text>接线方案验证已通过，请预览各路端口。</Text>}
      <Button disabled={(!lab && !labId) || !topology || busy} onClick={()=>wiring.mutate(null)}>预览传导端口</Button>
      {wiring.data && <>
        <Table><Table.Thead><Table.Tr>{['基站发射口','仿真器输入','仿真器输出','车载接收口'].map(k=><Table.Th key={k}>{k}</Table.Th>)}</Table.Tr></Table.Thead>
        <Table.Tbody>{wiring.data.port_mapping.map(r=><Table.Tr key={r.tx+'-'+r.rx}>{[r.tx,r.input_port,r.output_port,r.rx].map((v,i)=><Table.Td key={i}>{v}</Table.Td>)}</Table.Tr>)}</Table.Tbody></Table>
        <Text>共 {wiring.data.port_mapping.length} 条通路。{labId ? "请核对这套实验室接线。换场景或工程时可以复用。" : "这是正式测试的接线登记。传导诊断直接使用所选射频拓扑，不需要为每次测试登记接线。"}</Text>
        {wiring.data.registered ? <Text>{labId ? "实验室接线已保存。" : "该场景、工程文件和接线方案的登记已保存。"}</Text> :
          <Button disabled={busy} onClick={()=>wiring.mutate(wiring.data!.preview)}>{labId ? "确认并保存实验室接线" : "确认接线与工程一致并登记"}</Button>}
      </>}
      {error && <Alert color="red">{isAxiosError(error) && typeof error.response?.data?.detail==='string'?error.response.data.detail:error.message}</Alert>}
    </>}
  </Stack>
}
