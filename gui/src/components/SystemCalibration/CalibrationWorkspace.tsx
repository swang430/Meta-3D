import { useEffect, useState } from 'react'
import { Alert, Button, Group, Select, Stack, Table, Text, Title } from '@mantine/core'
import { useQuery } from '@tanstack/react-query'
import { switchTopologyService } from '../../api/switchTopologyService'
import { fetchRouteCalibrationPaths } from '../../api/labProfileService'
import { loadTopologyLibrary } from '../../features/TopologyEditor/topologyLibraryState'
import { RouteAvailabilityCard } from '../../features/LabWorkspace/RouteAvailabilityCard'
import { useOperationalLabSwitchGuard } from '../../features/OperationalLab'
import { routeMatchesSaved } from '../../features/TopologyEditor/routeCalibrationState'
import { ReplacementPanel, useReplacementImpact } from './ReplacementPanel'
import { EmquestImportPanel } from './EmquestImportPanel'
import { ExternalSourceCalibrationPanel } from './ExternalSourceCalibrationPanel'
import { VnaSweepPanel } from './VnaSweepPanel'
import { RouteCalibrationPanel } from '../../features/TopologyEditor/RouteCalibrationPanel'
import { loadDraft, storeDraft, type CalibrationDraft } from './calibrationTask'

const noChange = () => {}
const blank = (kind:CalibrationDraft['kind']):CalibrationDraft => ({kind,topology:'',revision:0,mode:'',part:''})

export function CalibrationWorkspace({labId,chamberId,entry,consume}:{labId:string;chamberId:string;entry?:CalibrationDraft;consume:()=>void}) {
  const [draft,setDraft]=useState<CalibrationDraft|null>(null)
  const [busy,setBusy]=useState(false)
  useOperationalLabSwitchGuard('calibration-workspace', busy ? '校准操作尚未确认结束' : null)
  const [storageError,setStorageError]=useState('')
  const [collect,setCollect]=useState(false)
  const [notice,setNotice]=useState('')
  const graphs=useQuery({queryKey:['calibration-task-topologies',labId,chamberId],enabled:!!draft,
    queryFn:()=>loadTopologyLibrary((skip,limit)=>switchTopologyService.getTopologies(labId,undefined,skip,limit)),retry:false})
  const graph=graphs.data?.find(g=>g.id===draft?.topology && g.chamber_id===chamberId)
  const current=!!graph && graph.revision===draft?.revision && !graphs.isFetching && !graphs.isError && !graphs.isPaused
  const mode=draft?.mode??''
  const paths=useQuery({queryKey:['calibration-task-paths',labId,graph?.id,graph?.revision,mode],
    enabled:current && !!mode,
    queryFn:async () => {
      if (!graph?.id) throw new Error('请选择已保存的接线图。')
      const topologyId = graph.id
      const routes = await fetchRouteCalibrationPaths(labId, topologyId, mode, 'individual')
      // 核对集合所属修订。即使通路已被删除，剩下的行也可能逐一匹配旧图。
      const latest = await switchTopologyService.getTopology(topologyId, labId)
      const scope = { labId, topologyId, mode, graph, dirty: false }
      if (latest.id !== topologyId || latest.chamber_id !== chamberId || latest.revision !== graph.revision ||
          !routes.every(route => route.chamber_id === chamberId && routeMatchesSaved(scope, route))) {
        throw new Error('服务器的接线与所选版本不一致，请重新读取接线并核对范围。')
      }
      return routes
    },retry:false})
  async function reloadScope() {
    const refreshed = await graphs.refetch()
    const latest = refreshed.data?.find(item => item.id === graph?.id && item.chamber_id === chamberId)
    if (refreshed.isSuccess && latest && latest.revision === draft?.revision) await paths.refetch()
  }
  function update(next:CalibrationDraft) {
    setCollect(false);setDraft(next);setNotice('')
    try {storeDraft(localStorage,labId,chamberId,next);setStorageError('')}
    catch {setStorageError('本机无法保存草稿；离开页面前请记录本次选择。')}
  }
  useEffect(()=>{
    if(entry) { update(entry); consume() }
  },[entry,consume])
  function resume() {
    try {
      const last=loadDraft(localStorage,labId,chamberId)
      if(last){setDraft(last);setNotice('');setCollect(false)}
      else setNotice('本浏览器没有此实验室和暗室的校准草稿。')
    } catch {setStorageError('无法读取本机草稿。')}
  }
  const choices=graph?.operating_modes.filter(m=>m.id!=='calibration')??[]
  const parts=graph ? [
    ...graph.connections.map(e=>({value:'edge:'+e.id,label:`${graph.nodes.find(n=>n.id===e.source)?.label??e.source}（${e.source_pin??'接头未知'}） → ${graph.nodes.find(n=>n.id===e.target)?.label??e.target}（${e.target_pin??'接头未知'}） · ${e.id}` })),
    ...graph.nodes.map(n=>({value:'node:'+n.id,label:n.label+' · '+n.id}))
  ]:[]
  const maintenance = draft?.kind==='maintenance'
  const impact = useReplacementImpact(labId,graph?.id??'',draft?.revision??0,draft?.part??'',current&&maintenance&&!!draft?.part)
  const verified=current && !!mode && paths.isSuccess && !paths.isFetching && !paths.isPaused &&
    (!maintenance || !draft.part || (impact.isSuccess && !impact.isFetching && !impact.isPaused))
  const included = impact.data?.routes.filter(r=>r.mode===mode && r.status!=='unaffected').map(r=>r.digest)??[]
  const rows=verified ? (maintenance ? paths.data.filter(r=>included.includes(r.route_digest)) : paths.data):[]
  return <Stack gap="sm">
    <Group><Button disabled={busy} onClick={()=>update(blank('initial'))}>首次校准系统</Button>
      <Button disabled={busy} variant="light" onClick={()=>update(blank('maintenance'))}>更换部件后复校</Button>
      <Button disabled={busy} variant="subtle" onClick={resume}>继续上次校准</Button></Group>
    {storageError&&<Alert color="yellow">{storageError}</Alert>}{notice&&<Text>{notice}</Text>}
    {draft&&<><Title order={4}>{draft.kind==='initial'?'首次校准范围':'更换部件的复校范围'}</Title>
      <Select searchable label="本次采用的接线图" disabled={busy||graphs.isFetching} value={graph?.id??null}
        data={(graphs.data??[]).filter(g=>g.id&&g.chamber_id===chamberId).map(g=>({value:g.id!,label:g.name+' · 修订 '+g.revision}))}
        onChange={id=>{const g=graphs.data?.find(item=>item.id===id);if(g)update({...blank(draft.kind),topology:g.id!,revision:g.revision,mode:g.operating_modes.find(m=>m.id!=='calibration')?.id??''})}}/>
      {graphs.isError&&<Alert color="red">接线图读取失败：{graphs.error.message}</Alert>}
      {graphs.isSuccess&&!graphs.isFetching&&!graph&&<Text>{draft.topology?'原接线图已不在当前暗室，请重新选择。':'请选择已保存的接线图。'}</Text>}
      {graph&&graph.revision!==draft.revision&&<Alert color="yellow">原草稿使用修订 {draft.revision}，当前接线为修订 {graph.revision}。
        <Button disabled={busy} onClick={()=>update({...draft,revision:graph.revision,part:'',mode:choices[0]?.id??''})}>按当前接线重新核对</Button></Alert>}
      {current&&<><Select label="使用接线的测试模式" disabled={busy} value={mode||null} data={choices.map(m=>({value:m.id,label:m.name}))}
        onChange={m=>update({...draft,mode:m??'',part:''})}/>
        {draft.kind==='maintenance'&&<Select searchable label="更换的部件或接线" disabled={busy} value={draft.part||null} data={parts}
          onChange={part=>update({...draft,part:part??''})}/>}</>}
      {current&&draft.kind==='maintenance'&&draft.part&&<ReplacementPanel impact={impact} key={JSON.stringify(['replacement',graph.id,graph.revision,draft.part])}
        labId={labId} topologyId={graph.id!} revision={graph.revision} part={draft.part} busy={busy}/>}
      {current&&<VnaSweepPanel key={JSON.stringify([graph.id,graph.revision,draft.part])} labId={labId} graph={graph} selectedPart={draft.part}/>}
      {verified&&graph?.id&&<EmquestImportPanel key={JSON.stringify(['emquest',graph.id,graph.revision,mode])} labId={labId} topologyId={graph.id} mode={mode} routes={paths.data}/>}
      {verified&&graph?.id&&<ExternalSourceCalibrationPanel key={JSON.stringify(['ext-src',graph.id,graph.revision,mode])} labId={labId} topologyId={graph.id} mode={mode} routes={paths.data}/>}
      {paths.isError&&current&&<Alert color="yellow">通路范围待核对：{paths.error.message}<Button variant="subtle" disabled={busy} onClick={reloadScope}>重新读取接线与通路</Button></Alert>}
      {verified&&<><Text>{draft.kind==='maintenance'&&!draft.part?'请选择被更换的部件或接线。':maintenance && impact.data?.routes.some(r=>r.mode===mode && r.status==='unknown')?`确认受影响 ${impact.data.routes.filter(r=>r.mode===mode && r.status==='affected').length} 条，范围待核对 ${impact.data.routes.filter(r=>r.mode===mode && r.status==='unknown').length} 条。`:rows.length?`在已保存的接线图中匹配到 ${rows.length} 条通路。`:'范围待核对：当前接线没有可确认的匹配通路。'}</Text>
        {rows.length>0&&<Table><Table.Thead><Table.Tr><Table.Th>起点端口</Table.Th><Table.Th>探头及极化</Table.Th><Table.Th>接头与经过的部件</Table.Th></Table.Tr></Table.Thead>
          <Table.Tbody>{rows.map(r=><Table.Tr key={r.route_digest}><Table.Td>{r.ce_port}</Table.Td><Table.Td>{r.probe_id} · {r.polarization}</Table.Td><Table.Td><details><summary>{r.chain_id}</summary>{r.ports.map(p=><Text key={p.connection_id} size="sm">{p.source}（{p.source_pin}） → {p.target}（{p.target_pin}）</Text>)}
          <Text size="sm">校准参考接线：{r.calibration_connection_ids.join(' → ') || '待核对'}</Text></details></Table.Td></Table.Tr>)}</Table.Tbody></Table>}
      </>}
      {graph&&mode&&(draft.kind==='initial'||!!draft.part)&&<>{!collect&&<Button disabled={busy||!verified||(maintenance&&!rows.length)} variant="light" onClick={()=>setCollect(true)}>{draft.kind==='initial'?'打开接线、采集与采用':'打开受影响通路的复测与采用'}</Button>}
        {collect&&<RouteCalibrationPanel key={graph.id+mode} labId={labId} topologyId={graph.id!} mode={mode} dirty={!verified} saving={false}
          allowedDigests={maintenance?included:undefined} showGraphHighlight={false} revision={JSON.stringify([graph.nodes,graph.connections,graph.operating_modes])} graph={graph}
          onSelectRoute={noChange} onRunningRoute={noChange} onBusyChange={setBusy}/>}</>}
      {current&&<details><summary>核对当前实验室的目标频点校准来源</summary><RouteAvailabilityCard labId={labId}/></details>}
    </>}
  </Stack>
}
