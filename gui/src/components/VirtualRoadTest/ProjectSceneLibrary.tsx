import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Alert, Button, Group, Paper, Stack, Text } from '@mantine/core'
import { isAxiosError } from 'axios'
import client from '../../api/client'
import { ProjectPreparation, projectLabel, clockLabel, type Scene } from './ProjectPreparation'
import { TestChannelPicker } from './TestChannelPicker'

const root = '/channel-assets/mpdb-projects'
export function ProjectSceneLibrary() {
  const [adding, setAdding] = useState(false)
  const scenes = useQuery({queryKey:['mpdb-road-scenes'], queryFn:async () => (await client.get<Scene[]>(root+'/scenes')).data})
  const error = scenes.error
  const grouped = new Map<string, Scene[]>()
  for (const scene of scenes.data ?? []) grouped.set(scene.source_sha256,[...(grouped.get(scene.source_sha256) ?? []),scene])
  return <Stack>
    <Group><Button onClick={()=>setAdding(!adding)}>{adding?'收起信道选择':'选择测试信道'}</Button></Group>
    {adding && <TestChannelPicker/>}
    {error && <Alert color="red">{isAxiosError(error) && typeof error.response?.data?.detail==='string'?error.response.data.detail:error.message}</Alert>}
    {[...grouped].map(([source,versions])=><Paper key={source} withBorder p="md"><Stack gap="xs">
      <Text fw={600}>下行道路场景 · 来源 {source.slice(0,12)}</Text>
      {versions.map(v=><details key={v.version}><summary>{v.name} · {projectLabel(v)}</summary>
        <Text>MPDB 原始轨迹（只读） · {v.source_frames} 个源帧</Text>
        <Text>载频 {v.carrier_hz/1e6} MHz · {clockLabel(v.time_source)}</Text>
        <Text>发射端口 {v.tx_ports.join('、')} · 接收端口 {v.rx_ports.join('、')}</Text>
        <Text>工程版本 {v.version} · {v.available?'已保存工程包':'工程文件缺失'}</Text>
        <ProjectPreparation scene={v}/>
      </details>)}
    </Stack></Paper>)}
  </Stack>
}
