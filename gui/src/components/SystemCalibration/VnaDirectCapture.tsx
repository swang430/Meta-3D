import { useEffect, useState, type FormEvent } from 'react'
import { Alert, Button, Checkbox, Group, Select, Stack, Text, TextInput } from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import api from '../../api/client'
import type { components } from '../../types/api.generated'

type Capture = components['schemas']['CaptureStatus']
type Request = components['schemas']['CaptureRequest']

type Props = {
  labId: string
  topologyId: string
  revision: number
  connection: string
  direction: string
  openSweep: (id: string) => void
  onBusyChange?: (busy: boolean) => void
}

function errorText(err: Error) {
  const detail = isAxiosError(err) ? err.response?.data?.detail : undefined
  return typeof detail === 'string' ? detail : err.message
}

export function VnaDirectCapture({ labId, topologyId, revision, connection, direction, openSweep, onBusyChange }: Props) {
  const [mode, setMode] = useState<Request['mode']>('simulated')
  const [confirmed, setConfirmed] = useState(false)
  const [checkedStopped, setCheckedStopped] = useState(false)
  const cache = useQueryClient()
  const base = '/lab-profiles/' + labId + '/vna-captures'
  const key = ['vna-captures', labId]
  const history = useQuery({queryKey: key, queryFn: async () => (await api.get<Capture[]>(base)).data,
    refetchInterval: query => query.state.data?.some(row => row.status === 'running') ? 500 : false})
  const rows = history.data ?? []
  const outstanding = rows.find(row => row.status === 'running' || row.status === 'stop_unknown')
  const row = outstanding ?? rows.find(item => item.topology_id === topologyId && item.connection_id === connection)
  const update = (next: Capture) => {
    cache.setQueryData<Capture[]>(key, prior => [next, ...(prior ?? []).filter(item => item.id !== next.id)])
    void cache.invalidateQueries({queryKey: key})
    setCheckedStopped(false)
  }
  const start = useMutation({mutationFn: async (request: Request) => (await api.post<Capture>(base, request)).data,
    onSuccess: update})
  const action = useMutation({mutationFn: async (path: string) => (await api.post<Capture>(path)).data, onSuccess: update})
  const isBusy = Boolean(outstanding || start.isPending || action.isPending)
  useEffect(() => {
    onBusyChange?.(isBusy)
    return () => { onBusyChange?.(false) }
  }, [isBusy, onBusyChange])
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!confirmed || outstanding) return
    const fields = new FormData(event.currentTarget)
    start.mutate({topology_id: topologyId, revision, connection_id: connection,
      direction: direction === 'reverse' ? 'reverse' : 'forward', mode, passive_cable_confirmed: true,
      reference_planes: String(fields.get('planes')), calibration_reference: String(fields.get('reference')),
      applied_corrections: String(fields.get('corrections')),
      reference_ohms: fields.get('ohms') ? Number(fields.get('ohms')) : null})
  }
  return <details><summary>从网络分析仪直接采集</summary><Stack mt="sm">
    <form onSubmit={submit}><Stack gap="xs">
      <Select label="本次采集方式" value={mode} allowDeselect={false} onChange={value => {
        setMode(value === 'real' ? 'real' : 'simulated'); setConfirmed(false)
      }} data={[{value:'simulated', label:'模拟演练'},{value:'real', label:'已登记的 ZNA 实机'}]}/>
      <Text size="sm">两端从原设备断开，按上方方向接到分析仪端口 1 和 2。通道 1 须准备好单次频率扫频及一条 S21 轨迹。采集结束后关闭整台仪器的射频输出。</Text>
      <TextInput name="planes" required maxLength={300} label="本次采集的校准参考面和转接件"/>
      <TextInput name="reference" required maxLength={300} label="本次仪器校准依据"/>
      <TextInput name="corrections" required maxLength={300} label="本次已扣除的补偿（没有请填无）"/>
      <TextInput name="ohms" type="number" min="0" step="any" label="本次参考阻抗（Ω，可选）"/>
      <Checkbox checked={confirmed} onChange={e=>setConfirmed(e.currentTarget.checked)}
        label="已确认所选测段为两端断开的无源线缆，仪器专用，源功率与接收保护已核对"/>
      <Button type="submit" loading={start.isPending} disabled={!confirmed || !!outstanding}>开始直接采集</Button>
    </Stack></form>
    {history.error && <Alert color="red">{errorText(history.error)}</Alert>}
    {start.error && <Alert color="red">{errorText(start.error)}</Alert>}
    {action.error && <Alert color="red">{errorText(action.error)}</Alert>}
    {row && <Stack gap="xs"><Text>{row.connection_id} · {row.message}</Text>
      {row.status === 'running' && <Button variant="light" onClick={()=>action.mutate(base+'/'+row.id+'/cancel')}>取消采集并等待停发</Button>}
      {row.status === 'stop_unknown' && <>
        <Checkbox label="已在仪器面板核对扫频停止、射频关闭" checked={checkedStopped} onChange={e=>setCheckedStopped(e.currentTarget.checked)}/>
        <Button disabled={!checkedStopped} onClick={()=>action.mutate(base+'/'+row.id+'/confirm-stopped')}>登记人工核对结果</Button>
      </>}
      {row.sweep_id && row.connection_id === connection && row.topology_id === topologyId &&
        <Group><Button variant="light" onClick={()=>row.sweep_id && openSweep(row.sweep_id)}>查看本次逐频原件</Button></Group>}
    </Stack>}
  </Stack></details>
}
