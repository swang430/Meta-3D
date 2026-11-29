import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Alert, Anchor, Button, Group, NumberInput, Paper, Stack, Text, TextInput, Title } from '@mantine/core'
import { isAxiosError } from 'axios'
import client from '../../api/client'
import type { components } from '../../types/api.generated'
import { standardResponseCount } from './standardClock'

const endpoint = '/channel-assets/standard-cdl-projects'

export function StandardConductedPanel() {
  const cache = useQueryClient()
  const [name, setName] = useState('高速道路 · CDL-C 四发两收')
  const [fields, setFields] = useState<Record<'delay_spread_ns'|'speed_kmh'|'duration_s'|'seed',number|string>>({
    delay_spread_ns:300, speed_kmh:120, duration_s:66.6, seed:1,
  })
  const job = useMutation({mutationFn:async () =>
    (await client.post<components['schemas']['StandardConductedScene']>(endpoint, {name:name.trim(), ...fields}, {timeout:0})).data,
  onSuccess:()=>cache.invalidateQueries({queryKey:['vrt-test-channels']})})
  const inputs = [
    ['delay_spread_ns','目标均方根时延扩展（ns）',0.001,10000],
    ['speed_kmh','车速（km/h）',0,350],['duration_s','播放时长（秒）',0.001,120],
    ['seed','随机种子',0,4294967295],
  ] as const
  const within = inputs.every(([k,,min,max])=>typeof fields[k] === 'number' && Number(fields[k])>=min && Number(fields[k])<=max)
  const count = within ? standardResponseCount(Number(fields.speed_kmh), Number(fields.duration_s)) : NaN
  const saved = job.data
  return <Paper withBorder p="md"><Stack>
    <Title order={3}>生成标准 CDL-C 传导工程</Title>
    <Text>直接按 3GPP TR 38.901 表 7.7.1-3 计算 3.5 GHz 下行四个发射口到两个接收口的八路波形，不需要传播数据库或暗室探头。每簇含 20 条子径，两端采用同极化、半波长间距的理想线阵。</Text>
    <Text>时延扩展是本次测试设定，不是标准固定值。接收阵列沿正 X 方向匀速运动；各簇平均功率之和归一为 1，不表示实测接收功率。相同设定和种子可复算。</Text>
    <TextInput label="工程名称" value={name} maxLength={160} disabled={job.isPending} onChange={e=>setName(e.currentTarget.value)}/>
    <Group>{inputs.map(([key,label,min,max])=><NumberInput key={key} label={label} min={min} max={max}
      value={fields[key]} allowDecimal={key!=='seed'} disabled={job.isPending} onChange={v=>setFields(f=>({...f,[key]:v}))}/>)}</Group>
    <Text size="sm">每条通路从零到设定时长取样，更新率不低于最大多普勒的四倍；本次每路 {within ? count : '—'} 个响应（上限 140001）。工程时长短于场景时长时，只能播放已生成的片段。</Text>
    <Button disabled={!within || count>140001 || !name.trim()} loading={job.isPending} onClick={()=>job.mutate()}>生成并保存标准 CDL-C 传导工程</Button>
    {job.isPending && <Text>正在计算八路端口波形并核对文件，大工程需要几分钟。</Text>}
    {job.error && <Alert color="red">{isAxiosError(job.error) && typeof job.error.response?.data?.detail === 'string' ? job.error.response.data.detail : '未能确认工程已保存，请核对输入、计算引擎和持久目录。'}</Alert>}
    {saved && <Stack gap={3}><Text>已保存标准传导工程：{saved.name} · 八路端口 · 每路 {saved.response_count} 个响应</Text>
      <Text style={{overflowWrap:'anywhere'}}>工程版本 {saved.version}</Text>
      <Text>可在虚拟路测的“选择测试信道”中选用此版本。仅供模拟执行；未连接仪器，也未构建设备工程。</Text>
      <Anchor href={'/api/v1'+endpoint+'/'+saved.source_sha256+'/'+saved.version+'/package'}>下载八路 ASC 和工程清单</Anchor></Stack>}
  </Stack></Paper>
}
