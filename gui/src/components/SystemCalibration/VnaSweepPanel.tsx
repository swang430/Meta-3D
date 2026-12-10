import { VnaDirectCapture } from './VnaDirectCapture'
import { useCallback, useState, type FormEvent } from 'react'
import { Alert, Button, FileInput, Group, Select, Stack, Table, Text, TextInput } from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import api from '../../api/client'
import type { SwitchTopology } from '../../api/switchTopologyService'

import type { components } from '../../types/api.generated'
type RecordSummary = components['schemas']['SweepSummary']
type Delta = components['schemas']['SweepDifference']
const sourceNames: Record<string,string> = {instrument_export:'仪器导出（操作员声明）',simulated:'模拟演练',unknown:'来源待核对'}
function message(e: Error) {
  const detail = isAxiosError(e) ? e.response?.data?.detail : undefined
  if (Array.isArray(detail) && detail.some(item => item?.loc?.includes('frequency_hz'))) return '请输入大于零的有效频率，单位为 Hz。'
  return typeof detail === 'string' ? detail : e.message
}

export function VnaSweepPanel({labId, graph, selectedPart, onBusyChange}:{labId:string; graph:SwitchTopology; selectedPart:string; onBusyChange?:(busy:boolean)=>void}) {
  const [edge, setEdge] = useState(selectedPart.startsWith('edge:') ? selectedPart.slice(5) : '')
  const [captureBusy, setCaptureBusy] = useState(false)
  const handleBusyChange = useCallback((next: boolean) => {
    setCaptureBusy(next)
    onBusyChange?.(next)
  }, [onBusyChange])
  const connections = graph.connections.map(e => ({value:e.id, label:
    [e.source, e.source_pin || '接头待填', '→', e.target, e.target_pin || '接头待填', '·', e.id].join(' ')}))
  return <details><summary>网络分析仪扫频：直接采集或导入（无需 F64）</summary><Stack mt="sm">
    <Select label="本次测量的物理接线" searchable disabled={captureBusy} data={connections} value={edge || null} onChange={v=>{if(!captureBusy)setEdge(v||'')}}/>
    {edge && <SweepForm key={edge} labId={labId} graph={graph} edge={edge} onBusyChange={handleBusyChange}/>}
  </Stack></details>
}

function SweepForm({labId,graph,edge,onBusyChange}:{labId:string;graph:SwitchTopology;edge:string;onBusyChange?:(busy:boolean)=>void}) {
  const [file,setFile]=useState<File|null>(null)
  const [direction,setDirection]=useState('forward')
  const [source,setSource]=useState('unknown')
  const [selected,setSelected]=useState('')
  const [before,setBefore]=useState('')
  const [skip,setSkip]=useState(0)
  const [frequency,setFrequency]=useState('')
  const [purpose,setPurpose]=useState('gain')
  const [target,setTarget]=useState<string|null>(null)
  const cache=useQueryClient()
  const base='/lab-profiles/'+labId+'/vna-sweeps'
  const key=['vna-sweeps',labId,graph.id,edge]
  const history=useQuery({queryKey:[...key,skip],queryFn:async()=>(await api.get<RecordSummary[]>(base,
    {params:{topology_id:graph.id,connection_id:edge,skip}})).data,retry:false})
  const detail=useQuery({queryKey:[...key,selected,target,purpose],enabled:!!selected,queryFn:async()=>(await api.get<components['schemas']['SweepDetail']>(
    base+'/'+selected,{params:{frequency_hz:target??undefined,purpose}})).data,retry:false})
  const compare=useQuery({queryKey:[...key,'compare',selected,before,target],enabled:!!before&&!!selected,queryFn:async()=>
    (await api.get<{samples:Delta[]}>(base+'/'+selected+'/compare/'+before,{params:{frequency_hz:target??undefined}})).data,retry:false})
  const save=useMutation({mutationFn:async (form:FormData)=>(await api.post<RecordSummary>(base,form,{params:{topology_id:graph.id}})).data,
    onSuccess:row=>{setSelected(row.id);setBefore('');setSkip(0);setTarget(null);void cache.invalidateQueries({queryKey:key})}})
  function submit(event:FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if(!file) return
    const fields = new FormData(event.currentTarget)
    const data = new FormData()
    data.append('file',file)
    data.append('measurement',JSON.stringify({revision:graph.revision,connection_id:edge,direction,source,
      instrument:fields.get('instrument'), measured_at:new Date(String(fields.get('measured_at'))).toISOString(),
      reference_ohms:fields.get('impedance') ? Number(fields.get('impedance')) : null,
      reference_planes:fields.get('planes')||null, calibration_reference:fields.get('reference')||null,
      applied_corrections:fields.get('corrections')||null}))
    save.mutate(data)
  }
  const records=(history.data??[]).map(r=>({value:r.id,label:r.filename+' · '+r.measurement.measured_at+' · '+r.id.slice(0,8)}))
  const result=detail.data?.record
  const differences = compare.data?.samples ?? []
  const visibleDifferences = differences.slice(0, 20)
  return <Stack>
      <Select label="仪器端口 1 到端口 2 的测量方向" value={direction} allowDeselect={false}
        onChange={v=>v&&setDirection(v)} data={[{value:'forward',label:'沿所选接线箭头'},{value:'reverse',label:'与所选接线箭头相反'}]}/>
    {graph.id && <VnaDirectCapture labId={labId} topologyId={graph.id} revision={graph.revision} connection={edge}
      direction={direction} onBusyChange={onBusyChange} openSweep={id=>{setSelected(id);setBefore('');setTarget(null);setSkip(0);void cache.invalidateQueries({queryKey:key})}}/>}
    <form onSubmit={submit}><Stack gap="xs">
      <FileInput required label="原始扫频文件" description="两端口 .s2p，或 CSV 表头 frequency_hz,s21_db，可另加 phase_deg。" accept=".s2p,.csv" value={file} onChange={setFile}/>
      <Select label="原始数据来源" value={source} allowDeselect={false} onChange={v=>v&&setSource(v)}
        data={Object.entries(sourceNames).map(([value,label])=>({value,label}))}/>
      <TextInput name="instrument" label="网络分析仪型号与设备编号" required maxLength={300}/>
      <TextInput name="measured_at" type="datetime-local" label="原始测量时间（本地时间）" required/>
      <TextInput type="number" step="any" min="0" name="impedance" label="参考阻抗（Ω，.s2p 从文件读取）"/>
      <TextInput name="planes" label="两端的校准参考面和转接件" maxLength={300}/>
      <TextInput name="reference" label="仪器校准状态和参考记录" maxLength={300}/>
      <TextInput name="corrections" label="测量已扣除的引线或补偿" maxLength={300}/>
      <Button type="submit" disabled={!file} loading={save.isPending}>保存原始记录，待审阅</Button>
    </Stack></form>
    {save.isError&&<Alert color="red">{message(save.error)}</Alert>}
    <Select label="查看该接线的历史扫频" value={selected||null} data={records}
      onChange={v=>{setSelected(v||'');setBefore('');setTarget(null)}}/>
    <Group><Button variant="subtle" disabled={!skip} onClick={()=>setSkip(skip-50)}>前 50 份</Button>
      <Button variant="subtle" disabled={history.data?.length!==50} onClick={()=>setSkip(skip+50)}>后 50 份</Button></Group>
    {history.isError&&<Alert color="red">{message(history.error)}</Alert>}
    {selected&&<Group><TextInput label="要核对的实际频点（Hz）" inputMode="decimal" value={frequency} onChange={e=>setFrequency(e.currentTarget.value)}/>
      <Button disabled={!frequency.trim()} onClick={()=>setTarget(frequency.trim())}>核对该频点</Button>
      {target!==null&&<Button variant="subtle" onClick={()=>{setFrequency('');setTarget(null)}}>返回频点概览</Button>}</Group>}
    {detail.isError&&<Alert color="red">{message(detail.error)}</Alert>}
    {result&&<><Text>{result.measurement.source === 'instrument_direct' ? '从仪器直接采集' : sourceNames[result.measurement.source]} · 待审阅 · 本记录不进入正式判定</Text>
      <Text>{result.endpoints.map(e=>e.join(' / ')).join(' → ')} · {result.start_hz} 至 {result.end_hz} Hz · 共 {result.count} 点，其中 {result.phase_count} 点有相位</Text>
      <Text size="xs">原始文件 SHA-256：{result.sha256}</Text>
      <a href={'/api/v1'+base+'/'+result.id+'/raw'} download>下载原始文件</a>
      <Select label="本次核对的用途" value={purpose} allowDeselect={false} onChange={v=>v&&setPurpose(v)} data={[
        {value:'gain',label:'两端接头间的传输增益'},{value:'phase',label:'两端接头间的传输相位'},
        {value:'field',label:'测试区场强'},{value:'system',label:'整机与空间均匀性'}]}/>
      {detail.data?.review_notes.map(note=><Text size="sm" key={note}>{note}</Text>)}

      {detail.data?.samples.length===0&&<Text>此记录没有该频点的实测值。</Text>}
      {!!detail.data?.samples.length&&<><Text>显示前 {Math.min(20,detail.data.samples.length)} 个实测点，可按频点查询其余数据。</Text>
      <Table><Table.Thead><Table.Tr><Table.Th>频率（Hz）</Table.Th><Table.Th>传输增益（dB）</Table.Th><Table.Th>相位（°）</Table.Th></Table.Tr></Table.Thead>
      <Table.Tbody>{detail.data.samples.slice(0,20).map(s=><Table.Tr key={s.frequency_hz}><Table.Td>{s.frequency_hz}</Table.Td><Table.Td>{s.gain_db??'无有限读数'}</Table.Td><Table.Td>{s.phase_deg??'未测得'}</Table.Td></Table.Tr>)}</Table.Tbody></Table></>}
      <Select label="选择要对照的另一份扫频" clearable value={before||null} data={records.filter(r=>r.value!==selected)} onChange={v=>setBefore(v||'')}/>
      {compare.isError&&<Alert color="yellow">{message(compare.error)}</Alert>}
      {compare.data&&<><Text>相同实测频点 {compare.data.samples.length} 个，差值为当前减对照。没有批准公差和不确定度，合格性待核对。</Text>
      {target===null&&differences.length>20&&<Text>当前显示前 20 个差值。输入实际频点可查看其余差值。</Text>}
      {target!==null&&!visibleDifferences.length&&<Text>两份记录在该频点没有共同实测值。</Text>}
      {visibleDifferences.map(s=><Text key={s.frequency_hz}>{s.frequency_hz} Hz · 幅度变化 {s.gain_change_db??'未知'} dB · 相位变化 {s.phase_change_deg??'未知'} °</Text>)}</>}
    </>}
  </Stack>
}
