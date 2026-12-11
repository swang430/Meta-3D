import { useEffect, useState } from 'react'
import { Alert, Badge, Button, Group, Paper, SegmentedControl, Select, Stack, Table, Tabs, Text, Title } from '@mantine/core'
import { useQuery } from '@tanstack/react-query'
import { switchTopologyService, type SwitchTopology } from '../../api/switchTopologyService'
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

function pickDefaultTopology(items: SwitchTopology[], chamberId: string): SwitchTopology | undefined {
  const scoped = items.filter((g) => g.id && g.chamber_id === chamberId)
  if (!scoped.length) return undefined
  const active = scoped.filter((g) => g.is_active)
  const pool = active.length ? active : scoped
  const ts = (g: SwitchTopology) => Date.parse(g.updated_at ?? g.created_at ?? '') || 0
  return [...pool].sort((a, b) => ts(b) - ts(a))[0]
}

export function CalibrationWorkspace({labId,chamberId,entry,consume,onBusyChange}:{labId:string;chamberId:string;entry?:CalibrationDraft;consume:()=>void;onBusyChange?:(busy:boolean)=>void}) {
  const [draft,setDraft]=useState<CalibrationDraft|null>(null)
  const [manualSelection,setManualSelection]=useState(false)
  const [section,setSection]=useState<string|null>('scope')
  const [dataSource,setDataSource]=useState<string>('emquest')
  const [routeBusy,setRouteBusy]=useState(false)
  const [vnaBusy,setVnaBusy]=useState(false)
  const busy = routeBusy || vnaBusy
  useOperationalLabSwitchGuard('calibration-workspace', busy ? '校准操作尚未确认结束' : null)
  useEffect(()=>{
    onBusyChange?.(busy)
    return ()=>{ onBusyChange?.(false) }
  },[busy,onBusyChange])
  const [storageError,setStorageError]=useState('')
  const [collect,setCollect]=useState(false)
  const [notice,setNotice]=useState('')
  const graphs=useQuery({queryKey:['calibration-task-topologies',labId,chamberId],enabled:true,
    queryFn:()=>loadTopologyLibrary((skip,limit)=>switchTopologyService.getTopologies(labId,undefined,skip,limit)),retry:false})
  const chamberGraphs=(graphs.data??[]).filter(g=>g.id&&g.chamber_id===chamberId)
  const graph=chamberGraphs.find(g=>g.id===draft?.topology)
  const matchedRevision=!!graph && graph.revision===draft?.revision && !graphs.isError
  const current=matchedRevision && !graphs.isFetching && !graphs.isPaused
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
  function update(next:CalibrationDraft, opts?:{manual?:boolean}) {
    setCollect(false);setDraft(next);setNotice('')
    if (opts?.manual !== undefined) setManualSelection(opts.manual)
    try {storeDraft(localStorage,labId,chamberId,next);setStorageError('')}
    catch {setStorageError('本机无法保存草稿；离开页面前请记录本次选择。')}
  }
  useEffect(()=>{
    if(entry) { update(entry, {manual:true}); consume() }
  },[entry,consume])
  useEffect(()=>{
    if (draft || manualSelection || entry || !graphs.isSuccess) return
    const preferred = pickDefaultTopology(graphs.data ?? [], chamberId)
    if (!preferred?.id) return
    const defaultMode = preferred.operating_modes.find(m=>m.id!=='calibration')?.id ?? ''
    setDraft(previous => previous ?? {kind:'initial', topology:preferred.id!, revision:preferred.revision, mode:defaultMode, part:''})
  },[draft, manualSelection, entry, graphs.isSuccess, graphs.data, chamberId])
  function resume() {
    try {
      const last=loadDraft(localStorage,labId,chamberId)
      if(last){setDraft(last);setManualSelection(true);setSection('scope');setNotice('');setCollect(false)}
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
  const canCollect = !!(graph && mode && (draft?.kind==='initial' || !!draft?.part))
  const openRouteCollect = () => {
    setCollect(true)
    setDataSource('route_collect')
    setSection('acquire')
  }
  return <Paper p="md" withBorder>
    <Stack gap="sm">
      <Group justify="space-between" align="center" wrap="wrap">
        <div>
          <Title order={4}>空口暗室通路校准工作台</Title>
          <Text size="xs" c="dimmed">默认自动加载当前暗室最新启用的接线图与主测试模式；也可切换为更换部件复校或恢复上次草稿。</Text>
        </div>
        <Group gap="xs">
          <Button size="xs" variant={draft?.kind==='initial'?'filled':'light'} disabled={busy} onClick={()=>{setSection('scope');update(blank('initial'),{manual:true})}}>首次校准系统</Button>
          <Button size="xs" variant={draft?.kind==='maintenance'?'filled':'light'} disabled={busy} onClick={()=>{setSection('scope');update(blank('maintenance'),{manual:true})}}>更换部件后复校</Button>
          <Button size="xs" variant="subtle" disabled={busy} onClick={resume}>继续上次校准</Button>
        </Group>
      </Group>
      {storageError&&<Alert color="yellow">{storageError}</Alert>}
      {notice&&<Text size="sm">{notice}</Text>}
      {graphs.isError&&<Alert color="red">接线图读取失败：{graphs.error.message}</Alert>}
      {graphs.isSuccess&&!chamberGraphs.length&&<Alert color="yellow">当前暗室尚未保存射频开关拓扑图，请先进入射频拓扑建立并保存接线图。</Alert>}
      {draft&&<>
        <Group align="flex-end" grow>
          <Select key={`${labId}:${chamberId}:${draft.kind}:${draft.topology}`} allowDeselect={false} searchable label="本次采用的接线图" disabled={busy||graphs.isFetching} value={graph?.id??null}
            data={chamberGraphs.map(g=>({value:g.id!,label:`${g.name} · 修订 ${g.revision}${g.is_active?'（已启用）':''}`}))}
            onChange={id=>{const g=chamberGraphs.find(item=>item.id===id);if(g)update({...blank(draft.kind),topology:g.id!,revision:g.revision,mode:g.operating_modes.find(m=>m.id!=='calibration')?.id??''},{manual:true})}}/>
          {current&&<Select label="使用接线的测试模式" disabled={busy} value={mode||null} data={choices.map(m=>({value:m.id,label:m.name}))}
            onChange={m=>update({...draft,mode:m??'',part:''},{manual:true})}/>}
          {current&&draft.kind==='maintenance'&&<Select searchable label="更换的部件或接线" disabled={busy} value={draft.part||null} data={parts}
            onChange={part=>update({...draft,part:part??''},{manual:true})}/>}
        </Group>
        {graphs.isSuccess&&!graphs.isFetching&&!graph&&<Text size="sm">{draft.topology?'原接线图已不在当前暗室，请重新选择。':'请选择已保存的接线图。'}</Text>}
        {graph&&graph.revision!==draft.revision&&<Alert color="yellow">原草稿使用修订 {draft.revision}，当前接线为修订 {graph.revision}。
          <Button ml="sm" size="xs" disabled={busy} onClick={()=>update({...draft,revision:graph.revision,part:'',mode:choices[0]?.id??''},{manual:true})}>按当前接线重新核对</Button></Alert>}
        {paths.isError&&current&&<Alert color="yellow">通路范围待核对：{paths.error.message}<Button ml="sm" size="xs" variant="subtle" disabled={busy} onClick={reloadScope}>重新读取接线与通路</Button></Alert>}

        {current&&<Group gap="xs">
          <Badge variant="light">{draft.kind==='initial'?'首次校准范围':'更换部件的复校范围'}</Badge>
          {graph&&<Badge variant="light" color={graph.is_active?'green':'gray'}>{graph.is_active?'当前启用拓扑':'非启用拓扑'} · 修订 {graph.revision}</Badge>}
          {verified&&<Badge variant="light" color={rows.length?'blue':'orange'}>匹配通路 {rows.length} 条</Badge>}
        </Group>}

        {matchedRevision&&<Tabs value={section} onChange={next=>{if(!busy)setSection(next)}} keepMounted={false}>
          <Tabs.List>
            <Tabs.Tab value="scope" disabled={busy}>通路范围与缺口核对</Tabs.Tab>
            <Tabs.Tab value="acquire" disabled={busy}>采集与导入数据</Tabs.Tab>
            <Tabs.Tab value="availability" disabled={busy}>目标频点校准来源</Tabs.Tab>
          </Tabs.List>

          <Tabs.Panel value="scope" pt="md">
            <Stack gap="sm">
              <Title order={5}>{draft.kind==='initial'?'首次校准范围':'更换部件的复校范围'}</Title>
              {draft.kind==='maintenance'&&draft.part&&<ReplacementPanel impact={impact} key={JSON.stringify(['replacement',graph.id,graph.revision,draft.part])}
                labId={labId} topologyId={graph.id!} revision={graph.revision} part={draft.part} busy={busy}/>}
              {verified&&<>
                <Group justify="space-between" align="center">
                  <Text size="sm">{draft.kind==='maintenance'&&!draft.part?'请选择被更换的部件或接线。':maintenance && impact.data?.routes.some(r=>r.mode===mode && r.status==='unknown')?`确认受影响 ${impact.data.routes.filter(r=>r.mode===mode && r.status==='affected').length} 条，范围待核对 ${impact.data.routes.filter(r=>r.mode===mode && r.status==='unknown').length} 条。`:rows.length?`在已保存的接线图中匹配到 ${rows.length} 条通路。`:'范围待核对：当前接线没有可确认的匹配通路。'}</Text>
                  {canCollect&&<Button size="xs" disabled={busy||!verified||(maintenance&&!rows.length)} variant="light" onClick={openRouteCollect}>{draft.kind==='initial'?'打开接线、采集与采用':'打开受影响通路的复测与采用'}</Button>}
                </Group>
                {rows.length>0&&<Table><Table.Thead><Table.Tr><Table.Th>起点端口</Table.Th><Table.Th>探头及极化</Table.Th><Table.Th>接头与经过的部件</Table.Th></Table.Tr></Table.Thead>
                  <Table.Tbody>{rows.map(r=><Table.Tr key={r.route_digest}><Table.Td>{r.ce_port}</Table.Td><Table.Td>{r.probe_id} · {r.polarization}</Table.Td><Table.Td><details><summary>{r.chain_id}</summary>{r.ports.map(p=><Text key={p.connection_id} size="sm">{p.source}（{p.source_pin}） → {p.target}（{p.target_pin}）</Text>)}
                  <Text size="sm">校准参考接线：{r.calibration_connection_ids.join(' → ') || '待核对'}</Text></details></Table.Td></Table.Tr>)}</Table.Tbody></Table>}
              </>}
            </Stack>
          </Tabs.Panel>

          <Tabs.Panel value="acquire" pt="md">
            <Stack gap="sm">
              <SegmentedControl disabled={busy} value={dataSource} onChange={next=>{if(!busy)setDataSource(next)}} data={[
                { value: 'emquest', label: '导入 EMQuest' },
                { value: 'vna', label: '网分（VNA）扫频' },
                { value: 'external_source', label: '外接信号源实测' },
                { value: 'route_collect', label: '逐路采集与采用' },
              ]} />
              {dataSource==='emquest'&&(verified&&graph?.id
                ? <EmquestImportPanel key={JSON.stringify(['emquest',graph.id,graph.revision,mode])} labId={labId} topologyId={graph.id} mode={mode} routes={paths.data}/>
                : <Alert color="yellow">请先确认接线图与测试模式已完成通路核对，再导入 EMQuest 校准文件。</Alert>)}
              {dataSource==='vna'&&<VnaSweepPanel key={JSON.stringify([graph.id,graph.revision,draft.part])} labId={labId} graph={graph} selectedPart={draft.part} onBusyChange={setVnaBusy}/>}
              {dataSource==='external_source'&&(verified&&graph?.id
                ? <ExternalSourceCalibrationPanel key={JSON.stringify(['ext-src',graph.id,graph.revision,mode])} labId={labId} topologyId={graph.id} mode={mode} routes={paths.data}/>
                : <Alert color="yellow">请先确认接线图与测试模式已完成通路核对，再启动外接信号源校准任务。</Alert>)}
              {dataSource==='route_collect'&&(canCollect
                ? (collect
                  ? <RouteCalibrationPanel key={graph.id+mode} labId={labId} topologyId={graph.id!} mode={mode} dirty={!verified} saving={false}
                      allowedDigests={maintenance?included:undefined} showGraphHighlight={false} revision={JSON.stringify([graph.nodes,graph.connections,graph.operating_modes])} graph={graph}
                      onSelectRoute={noChange} onRunningRoute={noChange} onBusyChange={setRouteBusy}/>
                  : <Button disabled={busy||!verified||(maintenance&&!rows.length)} variant="light" onClick={()=>setCollect(true)}>{draft.kind==='initial'?'打开接线、采集与采用':'打开受影响通路的复测与采用'}</Button>)
                : <Alert color="yellow">{maintenance?'请先选择更换部件并确认存在受影响通路。':'请先确认接线图与测试模式已完成通路核对。'}</Alert>)}
            </Stack>
          </Tabs.Panel>

          <Tabs.Panel value="availability" pt="md">
            <RouteAvailabilityCard labId={labId}/>
          </Tabs.Panel>
        </Tabs>}
      </>}
    </Stack>
  </Paper>
}
