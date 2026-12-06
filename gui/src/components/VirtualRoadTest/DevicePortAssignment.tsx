import { useState } from 'react'
import { Alert, Button, Select, Stack, Text } from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import client from '../../api/client'
import { fetchConductedOptions } from '../../api/roadTestService'
import { preparationError } from './preparationError'

interface Assignment {
  preview: string
  registered: boolean
  port_mapping: { tx: number; rx: number; input_port: number; output_port: number }[]
}

export function DevicePortAssignment({scenarioId, assetId, sha256}: {scenarioId:string; assetId:string; sha256:string}) {
  const [lab, setLab] = useState<string | null>(null)
  const cache = useQueryClient()
  const options = useQuery({queryKey:['vrt-options'], queryFn:fetchConductedOptions})
  const topology = options.data?.labs.find(item=>item.id===lab)?.current_topology_id
  const args = {scenario_id:scenarioId, asset_id:assetId, sha256, lab_profile_id:lab, topology_id:topology}
  const preview = useQuery({queryKey:['conducted-device-ports',args],enabled:!!topology,
    queryFn: async () => (await client.post<Assignment>('/road-test/conducted/wiring',args)).data})
  const save = useMutation({mutationFn: async () => {
    await client.post('/road-test/conducted/wiring',{...args,confirmed_preview:preview.data?.preview})
    await Promise.all(['conducted-device-ports','vrt-options','vrt-prepare','vrt-test-channels'].map(key=>
      cache.invalidateQueries({queryKey:[key]})))
  }})
  const error = options.error || preview.error || save.error
  return <details><summary>补登记已有设备工程的端口分配</summary><Stack>
    <Select label="工程使用的实验室" value={lab} disabled={save.isPending} data={(options.data?.labs || []).map(item=>({value:item.id,label:item.name}))}
      onChange={value=>{setLab(value);save.reset()}}/>
    {lab && !topology && <Text>请先在实验室的射频拓扑中保存当前接线。</Text>}
    {preview.data && <><Text>{preview.data.port_mapping.map(p=>`发 ${p.tx} → 输入 ${p.input_port}，输出 ${p.output_port} → 收 ${p.rx}`).join('；')}</Text>
      {preview.data.registered ? <Text>已登记此工程的端口分配。</Text> :
        <Button loading={save.isPending} onClick={()=>save.mutate()}>设备工程的端口分配与上表一致，保存对应关系</Button>}</>}
    {error && <Alert color="red">{preparationError(error)}</Alert>}
  </Stack></details>
}
