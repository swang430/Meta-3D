import { useState } from 'react'
import { Alert, Select, Stack, Table, Text } from '@mantine/core'
import { useQuery } from '@tanstack/react-query'
import client from '../../api/client'
import { fetchConductedOptions } from '../../api/roadTestService'
import type { components } from '../../types/api.generated'

/** 直接读取传导执行所用的拓扑，不从暗室图推断接线，也不改变实验室绑定。 */
export function ConductedTopologyLibrary() {
  const [id, select] = useState<string|null>(null)
  const options = useQuery({queryKey:['vrt-options'],queryFn:fetchConductedOptions})
  const topology = useQuery({queryKey:['conducted-rf-topology',id],enabled:!!id,
    queryFn:async ()=>(await client.get<components['schemas']['NetworkTopology']>('/road-test/topologies/'+id)).data})
  const graph=topology.data
  return <Stack>
    <Text>这里列出虚拟路测可选的传导射频拓扑。查看不会切换实验室配置。</Text>
    <Select label="传导射频拓扑" value={id} onChange={select} searchable
      data={(options.data?.topologies??[]).map(t=>({value:t.id,label:t.name+' · '+t.id.slice(0,8)}))}/>
    {(options.isError||topology.isError) && <Alert color="red">读取传导射频拓扑失败。</Alert>}
    {graph && <><Text>{graph.name} · {graph.topology_type} · 暗室与探头不参与</Text>
      <Table><Table.Thead><Table.Tr><Table.Th>起点</Table.Th><Table.Th>端口</Table.Th><Table.Th>终点</Table.Th><Table.Th>端口</Table.Th></Table.Tr></Table.Thead>
        <Table.Tbody>{graph.connections.map(c=>{
          const devices=[graph.base_station,graph.channel_emulator,graph.dut]
          const name=(key:string)=>devices.find(d=>d.device_id===key)?.name||key
          return <Table.Tr key={c.connection_id}><Table.Td>{name(c.source_device_id)}</Table.Td><Table.Td>{c.source_port}</Table.Td>
            <Table.Td>{name(c.target_device_id)}</Table.Td><Table.Td>{c.target_port}</Table.Td></Table.Tr>
        })}</Table.Tbody></Table>
    </>}
  </Stack>
}
