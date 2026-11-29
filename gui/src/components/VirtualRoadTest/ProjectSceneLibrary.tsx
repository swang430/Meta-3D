import { useTestChannelLibrary } from './useTestChannelLibrary'
import { Alert, Button, Paper, Stack, Text } from '@mantine/core'
import { isAxiosError } from 'axios'
import { projectLabel, clockLabel, type Scene } from './ProjectPreparation'

export function ProjectSceneLibrary({onPrepare}: {onPrepare:(scene:Scene)=>void}) {
  const library = useTestChannelLibrary(null)
  const error = library.error
  const grouped = new Map<string, Scene[]>()
  for (const channel of library.data?.channels ?? []) {
    const scene = channel.project
    if (scene && 'version' in scene) grouped.set(scene.source_sha256,[...(grouped.get(scene.source_sha256) ?? []),scene])
  }
  return <Stack>
    {error && <Alert color="red">{isAxiosError(error) && typeof error.response?.data?.detail==='string'?error.response.data.detail:error.message}</Alert>}
    {library.data?.read_errors.map(message=><Alert key={message} color="orange">{message}</Alert>)}
    {[...grouped].map(([source,versions])=><Paper key={source} withBorder p="md"><Stack gap="xs">
      <Text fw={600}>下行道路场景 · 来源 {source.slice(0,12)}</Text>
      {versions.map(v=><details key={v.version}><summary>{v.name} · {projectLabel(v)}</summary>
        <Text>{v.source_kind==='standard_cdl_conducted'?'标准 CDL-C 模型生成，无外部轨迹源帧':'MPDB 原始轨迹（只读） · '+v.source_frames+' 个源帧'}</Text>
        <Text>载频 {v.carrier_hz/1e6} MHz · {clockLabel(v.time_source)}</Text>
        <Text>发射端口 {v.tx_ports.join('、')} · 接收端口 {v.rx_ports.join('、')}</Text>
        <Text>工程版本 {v.version} · {v.available?'已保存工程包':'工程文件缺失'}</Text>
        <Button variant="light" onClick={()=>onPrepare(v)}>准备测试</Button>
      </details>)}
    </Stack></Paper>)}
  </Stack>
}
