import { adoptionHistoryLabel } from './calibrationResultView'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Badge, Button, Card, Checkbox, Code, Group, SegmentedControl, Select, Stack, Table, Text, TextInput, Title } from '@mantine/core'
import { useOperationalLab } from '../OperationalLab'
import { FixedRouteAcquisitionFields } from '../LabWorkspace/FixedRouteAcquisitionCard'
import { fixedRouteDisplay, fixedRouteStillActive } from '../LabWorkspace/fixedRouteDisplay'
import { fetchRouteCalibrationPaths, fetchRouteApplicationPreview, confirmRouteApplication, fetchRouteApplicationHistory,
  startFixedRouteAcquisition, cancelFixedRouteAcquisition, fetchFixedRouteAcquisition, fetchFixedRouteAcquisitions } from '../../api/labProfileService'
import type { FixedRouteRecord, FixedRouteRequest, ConfirmRouteApplication, RouteSelection } from '../../types/api'
import type { SwitchTopology } from '../../api/switchTopologyService'
import { buildRouteAcquisitionRequest, buildRouteConfirmation, canAdoptRoute, routePreviewDisplay,
  routeMatchesSaved, routeForAdoption, routeGraphMatchesSaved, runningRouteIdentity, canReleaseRouteStart, batchChildReady, type RouteFields } from './routeCalibrationState'
import { RouteBatchPanel } from './RouteBatchPanel'
import { fetchInstrumentCatalog, fetchReadiness } from '../../api/service'
import { fieldRouteNotice, fieldRouteUnavailable, routeRehearsalNotice } from './calibrationChainView'
import { MockCalibrationResult } from './MockCalibrationResult'
import { RouteRevocationControl } from './RouteRevocationControl'
import type { ExplicitMockInput } from '../../types/api'

function failure(error:unknown) {
  const detail=(error as {response?:{data?:{detail?:unknown}}})?.response?.data?.detail
  return typeof detail==='string'?detail:error instanceof Error?error.message:'请求未成功，请重新读取服务器状态'
}

/** 当前选择、活动run、历史查看各有身份；后台只读轮询在离开页面后仍保留跨lab锁直到服务器终态。 */
export function RouteCalibrationPanel({labId,topologyId,mode,dirty,saving,revision,graph,onSelectRoute,onRunningRoute,onBusyChange,allowedDigests,showGraphHighlight=true}:{
  labId:string;topologyId:string;mode:string;dirty:boolean;saving:boolean;revision:string;
  graph:SwitchTopology;showGraphHighlight?:boolean;allowedDigests?:string[];
  onSelectRoute:(route:RouteSelection|null)=>void;onBusyChange:(busy:boolean)=>void
  onRunningRoute:(route:RouteSelection)=>void
}) {
  const {beginWork,activeWork}=useOperationalLab(), cache=useQueryClient()
  const catalog=useQuery({queryKey:['instruments','catalog'],queryFn:fetchInstrumentCatalog,retry:false})
  const readiness=useQuery({queryKey:['cockpit','readiness',labId],queryFn:()=>fetchReadiness(labId),retry:false})
  const field=fieldRouteUnavailable(catalog.data?.categories??[],readiness.data?.channel_emulator_binding,labId)
  const [phase,setPhase]=useState<'prepare'|'collect'|'review'>('prepare')
  const [method,setMethod]=useState<'fixed'|'list'>(mode==='mimo_ota'?'list':'fixed')
  useEffect(()=>{setPhase('prepare');setMethod(mode==='mimo_ota'?'list':'fixed')},[labId,topologyId,mode])
  const scope={labId,topologyId,mode,dirty:dirty||saving,graph}
  const [chainId,setChainId]=useState<string|null>(null),[runId,setRunId]=useState<string|null>(null)
  const [activeRunId,setActiveRunId]=useState<string|null>(null),[trackingBusy,setBusy]=useState(false)
  // Global unfinished work survives unmount; unreadable history cannot clear it.
  const busy=trackingBusy||activeWork.length>0
  const [activeSelection,setActiveSelection]=useState<RouteSelection|undefined>(undefined)
  const [batchRoute,setBatchRoute]=useState<RouteSelection|null>(null)
  const [inputError,setInputError]=useState(''),[deadline,setDeadline]=useState('')
  const [values,setValues]=useState<RouteFields>({frequency:'',power:'',antenna:'',cable:'',cableSource:'',samples:'5',fixed:false,safe:false})
  const [mockEnabled,setMockEnabled]=useState(false),[expected,setExpected]=useState('')
  const [modelMock,setModelMock]=useState(false)
  const [mockSamples,setMockSamples]=useState<{before:string;received:string;after:string}[]>([])
  useEffect(()=>{setMockEnabled(false);setExpected('');setMockSamples([]);setRunId(null);setChainId(null)},[labId,topologyId,mode])
  const mounted=useRef(true),tracking=useRef<string|null>(null),pendingRelease=useRef<(()=>void)|null>(null)
  const startPending=useRef(false),startFailureStatus=useRef<number|undefined>(undefined)
  const confirmAttempt=useRef<{signature:string;key:string}|null>(null)
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;onBusyChange(false)}},[onBusyChange])
  // Restore the existing canvas/outer-device guards before the remounted page paints.
  useLayoutEffect(()=>onBusyChange(busy),[busy,onBusyChange])
  const paths=useQuery({queryKey:['route-calibration-paths',labId,topologyId,mode,revision],
    queryFn:()=>fetchRouteCalibrationPaths(labId,topologyId,mode),enabled:!dirty&&!saving&&mode!=='calibration',retry:false})
  const batchPaths=useQuery({queryKey:['individual-route-calibration-paths',labId,topologyId,mode,revision],
    queryFn:()=>fetchRouteCalibrationPaths(labId,topologyId,mode,'individual'),enabled:!dirty&&!saving&&mode==='mimo_ota',retry:false})
  const history=useQuery({queryKey:['fixed-route-acquisitions',labId],queryFn:()=>fetchFixedRouteAcquisitions(labId),retry:false})
  const withinScope=(row:RouteSelection)=>!allowedDigests||allowedDigests.includes(row.route_digest)
  const scopedRoutes=paths.data?.filter(withinScope)
  const route=scopedRoutes?.find(row=>row.chain_id===chainId)
  const progress=useQuery({queryKey:['fixed-route-acquisition',labId,runId],
    queryFn:()=>fetchFixedRouteAcquisition(labId,runId!),enabled:Boolean(runId),retry:false})
  const result=!progress.isError&&!progress.isPaused&&progress.data?.lab_profile_id===labId&&progress.data.run_id===runId?progress.data:undefined
  const activeSnapshot=activeRunId?activeSelection:undefined
  const preview=useQuery({queryKey:['route-application-preview',labId,runId],queryFn:()=>fetchRouteApplicationPreview(labId,runId!),
    enabled:Boolean(result && result.status!=='running'&&batchChildReady(result)),retry:false})
  const adoptedHistory=useQuery({queryKey:['route-application-history',labId,topologyId,chainId],
    queryFn:()=>fetchRouteApplicationHistory(labId,topologyId,chainId!),enabled:Boolean(chainId),retry:false})
  useEffect(()=>{onSelectRoute(activeRunId?
    (activeSnapshot&&activeSnapshot.topology_id===topologyId&&activeSnapshot.operating_mode===mode&&routeGraphMatchesSaved(graph,activeSnapshot)?activeSnapshot:null):
    routeMatchesSaved(scope,batchRoute)?batchRoute:!busy&&routeMatchesSaved(scope,route)?route!:null)
  },[route,batchRoute,busy,activeRunId,activeSnapshot,dirty,saving,mode,labId,topologyId,graph,onSelectRoute])
  useEffect(()=>{setValues(old=>({...old,fixed:false,safe:false}));setDeadline('');confirmAttempt.current=null},[mode,route?.route_digest,runId])

  const changeBusy=(value:boolean)=>{setBusy(value);if(value)onBusyChange(true)}
  const track=(record:FixedRouteRecord)=>{
    setPhase('collect');setMethod('fixed')
    setRunId(record.run_id);cache.setQueryData(['fixed-route-acquisition',labId,record.run_id],record)
    if(tracking.current===record.run_id)return
    const frozen=runningRouteIdentity(record)
    setActiveSelection(frozen)
    if(frozen && frozen.lab_profile_id===labId && frozen.topology_id===topologyId){setChainId(frozen.chain_id);onRunningRoute(frozen)}
    tracking.current=record.run_id;setActiveRunId(record.run_id);changeBusy(true)
    const release=pendingRelease.current??beginWork('route-acquisition','拓扑通路采集尚未确认结束；请回到射频拓扑查看或取消')
    pendingRelease.current=null
    // 不把组件卸载、网络失败或HTTP中断当停发。只有该run服务器终态才释放全局切换锁。
    void(async()=>{
      let current:FixedRouteRecord|undefined=record
      while(fixedRouteStillActive(record.run_id,current)){
        await new Promise(resolve=>setTimeout(resolve,500))
        try {current=await fetchFixedRouteAcquisition(labId,record.run_id);cache.setQueryData(['fixed-route-acquisition',labId,record.run_id],current)}
        catch(error){console.warn('采集状态未知，继续保留实验室切换锁',error);current=undefined}
      }
      release()
      if(mounted.current){setPhase('review');tracking.current=null;setActiveRunId(null);setActiveSelection(undefined);changeBusy(false);void history.refetch()}
    })()
  }
  const recover=async()=>{
    const response=await history.refetch()
    if(response.isSuccess&&!response.isPaused&&!response.isFetching){
      const running=response.data.find(row=>row.status==='running'&&!row.batch_context&&!row.result?.states?.batch_job_id)
      if(running)track(running)
      else if(!tracking.current&&canReleaseRouteStart(startPending.current,startFailureStatus.current,response.data)){
        pendingRelease.current?.();pendingRelease.current=null;changeBusy(false)
      }
    }
  }
  useEffect(()=>{
    const running=history.data?.find(row=>row.status==='running'&&!row.batch_context&&!row.result?.states?.batch_job_id)
    if(running&&!tracking.current)track(running)
  },[history.data])
  const start=useMutation({mutationFn:(request:FixedRouteRequest)=>startFixedRouteAcquisition(labId,request),
    onMutate:()=>{startPending.current=true;startFailureStatus.current=undefined;changeBusy(true);pendingRelease.current=beginWork('route-acquisition-start','通路采集开始状态尚未确认，不能切换实验室')},
    onSuccess:record=>track(record),onSettled:(_data,error)=>{
      startPending.current=false
      if(error){startFailureStatus.current=(error as {response?:{status?:number}}).response?.status;void recover()}
    }})
  const cancel=useMutation({mutationFn:()=>cancelFixedRouteAcquisition(labId,activeRunId!),
    onSuccess:record=>{cache.setQueryData(['fixed-route-acquisition',labId,record.run_id],record)}})
  const adopt=useMutation({mutationFn:(body:ConfirmRouteApplication)=>confirmRouteApplication(labId,body),
    onSuccess:()=>{void preview.refetch();void adoptedHistory.refetch()}})
  const shown=result?fixedRouteDisplay(result):null, frozen=runningRouteIdentity(result)
  const adoptionRoute=routeForAdoption(scope,result,route)
  const allowed=canAdoptRoute(scope,adoptionRoute,preview.data,runId??undefined)&&result?.status==='completed'&&
    batchChildReady(result)&&!preview.isFetching&&!preview.isError&&!preview.isPaused&&!progress.isError&&!busy
  const display=preview.data&&!preview.isFetching&&!preview.isError&&!preview.isPaused?routePreviewDisplay(preview.data):null
  return <Card withBorder radius={0} data-testid="route-calibration-panel" style={{height:'100%',overflowY:'auto'}}><Stack gap="sm">
    <Title order={4}>通路校准</Title>
    <SegmentedControl fullWidth aria-label="校准步骤" value={phase} onChange={value=>setPhase(value as typeof phase)} data={[
      {value:'prepare',label:'1 准备'},{value:'collect',label:'2 采集'},{value:'review',label:'3 审阅与采用'}]}/>
    {phase==='prepare'&&<Select label="采集方式" value={method} disabled={busy} allowDeselect={false}
      data={[{value:'fixed',label:'固定接线采集（不自动切换通路）'},...(mode==='mimo_ota'?[{value:'list',label:'按清单逐项采集（支持单项）'}]:[])]}
      onChange={value=>{if(value==='fixed'||value==='list'){setMethod(value);setValues(old=>({...old,fixed:false,safe:false}));setInputError('')}}}/>}
    {phase==='collect'&&!busy&&<Text size="sm">当前没有已确认活动的采集。可返回准备，或读取记录核对状态。</Text>}
    <Alert color="blue">单项入口保持固定接线；同图多项入口按服务器清单逐项切换／等待人工。采用整条实测损耗后只作用于适用的新执行；既有执行保持冻结。认证资格未知，不代表DUT功率。</Alert>
    {dirty&&<Alert color="yellow">拓扑草稿未保存：先保存，再选择服务器完整通路；不会采集旧图而高亮草稿。</Alert>}
    {mode==='calibration'&&<Alert color="blue">此模式用于编辑参考接线。请切回正常测试模式选择完整待测通路；历史记录身份不随模式改变。</Alert>}
    <div style={{display:phase==='prepare'&&method==='fixed'?'block':'none'}} data-testid="fixed-route-preparation">
    <Alert color="yellow">{field ? fieldRouteNotice : routeRehearsalNotice}</Alert>
    <Select label="完整校准通路" placeholder="选择已保存的CE→探头通路" searchable value={activeRunId?activeSnapshot?.chain_id??null:chainId}
      disabled={busy||dirty||saving||mode==='calibration'||paths.isFetching}
      data={(activeRunId?(activeSnapshot?[activeSnapshot]:[]):scopedRoutes)?.map(row=>({value:row.chain_id,label:`${row.ce_port} → 探头${row.probe_id} ${row.polarization} · ${row.chain_id}${activeSnapshot?'（本次冻结）':''}`}))??[]}
      onChange={value=>{setBatchRoute(null);setChainId(value);setRunId(null);adopt.reset();setInputError('')}}/>
    {paths.isError&&<Alert color="red">正式同时集合路径读取失败：{failure(paths.error)}；串行批候选单独读取，不放宽正式集合门。</Alert>}
    {route&&!dirty&&!saving&&mode!=='calibration'&&!routeMatchesSaved(scope,route)&&<Alert color="yellow">
      服务器候选通路与当前保存画布的节点、端口或参考接线不一致，未用新候选高亮旧图。请重新加载保存图复核；这不是要求重新校准。
      <Button variant="light" size="xs" disabled={busy} onClick={()=>window.location.reload()}>重新加载保存图</Button>
    </Alert>}
    {route&&(!activeSnapshot||activeSnapshot.route_digest===route.route_digest)&&routeMatchesSaved(scope,route)&&<Stack gap={2} data-testid="selected-calibration-path">
      <Text size="sm" fw={600}>正常通路：{route.node_ids.join(' → ')}</Text>
      <Text size="sm">端口：{route.ports.map(row=>`${row.source_pin} → ${row.target_pin}`).join(' / ')}</Text>
      <Text size="sm">参考测量段：{route.calibration_node_ids.join(' → ')||'尚未声明参考接线'}</Text>
      <Badge variant="light">{showGraphHighlight?'原图完整通路已高亮':'已选择完整通路'} · {route.polarization}极化</Badge>
    </Stack>}
    {!field&&<form onSubmit={event=>{event.preventDefault();try{
      if(!route)throw new Error('请先选择当前保存的完整路径')
      if(!Number.isInteger(Number(values.samples))||Number(values.samples)<2||Number(values.samples)>10)throw new Error('采样次数须为2–10的整数')
      const number=(v:string)=>{if(!v.trim()||!Number.isFinite(Number(v)))throw new Error('每个模拟功率须明确填写有限数值');return Number(v)}
      const mockInput:ExplicitMockInput|undefined=mockEnabled?{samples:Array.from({length:Number(values.samples)},(_,i)=>{
        const s=mockSamples[i]??{before:'',received:'',after:''};return {source_before_dbm:number(s.before),received_dbm:number(s.received),source_after_dbm:number(s.after)}
      }),expected_loss_db:expected.trim()?number(expected):null}:undefined
      const body=buildRouteAcquisitionRequest(scope,route,values,mockInput,modelMock);setInputError('');cancel.reset();adopt.reset();start.mutate(body)
    }catch(error){setInputError(failure(error))}}}>
      <fieldset disabled={busy||saving||dirty||history.isPending||history.isError||!routeMatchesSaved(scope,route)} style={{border:0,padding:0,margin:0,minWidth:0}}>
        <FixedRouteAcquisitionFields modelMock={modelMock} values={values} onChange={(key,value)=>{setValues(old=>({...old,[key]:value}));setRunId(null);setInputError('')}}/>
        <Checkbox mt="sm" label="按完整链路模型模拟（非实测）" checked={modelMock} onChange={e=>{setModelMock(e.currentTarget.checked);setMockEnabled(false);setRunId(null)}}/>
        {modelMock&&<Alert color="yellow">仅允许全模拟仪器。按保存的完整链路执行控制流程，先生成模拟接收线缆记录，再采样；所有量值均为合成，不可正式采用。</Alert>}
        <Checkbox mt="sm" label="模拟演练样本" checked={mockEnabled} onChange={e=>{setMockEnabled(e.currentTarget.checked);setModelMock(false);setMockSamples([]);setExpected('');setRunId(null)}}/>
        {mockEnabled&&<Stack gap="xs" mt="xs"><Alert color="yellow">操作员自备合成样本，非实测。expected仅计算差值；缺接收线损或来源时只留样本，不计算损耗。</Alert>
          {Array.from({length:Math.max(0,Math.min(10,Number(values.samples)||0))},(_,i)=><Card withBorder key={i} padding="xs"><Text size="sm">模拟样本{i+1}</Text>
            {(['before','received','after'] as const).map((key,j)=><TextInput key={key} label={`样本${i+1} ${['源前','接收','源后'][j]}功率（dBm）`} type="number" step="any" value={mockSamples[i]?.[key]??''} onChange={e=>{const value=e.currentTarget.value;setRunId(null);setMockSamples(old=>{const next=[...old];next[i]={...(next[i]??{before:'',received:'',after:''}),[key]:value};return next})}}/>)}</Card>)}
          <TextInput label="模拟expected损耗（dB，可空，无PASS判定）" type="number" step="any" value={expected} onChange={e=>{setExpected(e.currentTarget.value);setRunId(null)}}/>
        </Stack>}
        <Button mt="sm" type="submit" disabled={!routeMatchesSaved(scope,route)||!values.fixed||!values.safe||history.isPending||history.isError} loading={start.isPending}>开始自动采集</Button>
      </fieldset>
    </form>}
    </div>
    {busy&&(Boolean(activeRunId)||trackingBusy)&&<Alert color="yellow"><Text>采集状态未确认结束；图编辑、模式、设备及实验室切换已锁定。关闭页面不等于停止。</Text>
      {activeSnapshot&&!routeGraphMatchesSaved(graph,activeSnapshot)&&<Text size="sm">活动记录的冻结路径与当前保存画布不同，未拿任一端替另一端背书。请看本次记录原文核对，服务器取消仍可用。</Text>}
      {!activeRunId&&<Text size="sm">开始回执未知时，空历史不能证明未启动。请继续读取服务器状态；发现活动记录后可在此取消，必要时结合现场核验。</Text>}
      <Button color="red" mt="xs" disabled={!activeRunId} loading={cancel.isPending} onClick={()=>cancel.mutate()}>取消采集并停止本次单音</Button></Alert>}
    <Button variant="light" size="xs" onClick={()=>{void recover();if(!dirty&&!saving&&mode!=='calibration'){void paths.refetch();if(mode==='mimo_ota')void batchPaths.refetch()}}} loading={history.isFetching}>读取历史／恢复采集状态</Button>
    {inputError&&<Alert color="red">{inputError}</Alert>}
    {start.isError&&<Alert color="red">无法开始采集：{failure(start.error)}。结果和参数仍保留。</Alert>}
    {cancel.isError&&<Alert color="red">停止请求失败：{failure(cancel.error)}；仍保留采集锁，请重试。</Alert>}
    {progress.isError&&<Alert color="red">记录读取失败，不能据此认为停发：{failure(progress.error)}<Button variant="subtle" onClick={()=>void progress.refetch()}>重读本次记录</Button></Alert>}
    {batchPaths.isError&&<Alert color="red">逐项保存路径候选读取失败：{failure(batchPaths.error)}</Alert>}
    <RouteBatchPanel key={`${labId}:${topologyId}:${mode}`} scope={scope} fieldUnavailable={field} preparationVisible={phase==='prepare'&&method==='list'} reviewVisible={phase==='review'} onPhaseChange={setPhase} paths={!batchPaths.isError&&!batchPaths.isPaused?batchPaths.data?.filter(withinScope)??[]:[]} blocked={busy} onSelectRoute={setBatchRoute} onRunningRoute={onRunningRoute}
      onInspectChild={(id,selection)=>{setPhase('review');setRunId(id);if(selection){setChainId(selection.chain_id);setBatchRoute(selection)}adopt.reset();setInputError('')}}/>
    {shown&&result&&<Alert color={result.status==='simulated'?'yellow':result.status==='completed'?'blue':'red'} data-testid="route-acquisition-result">
      <Text fw={600}>{shown.label}</Text><Text size="sm">记录：{result.run_id}</Text>
      <Text size="sm">记录模式：{frozen?.operating_mode??result.result?.request.operating_mode??'历史未知'}；路径：{frozen?.node_ids.join(' → ')??'历史无完整路径快照'}</Text>
      <Table withTableBorder data-testid="calibration-result-summary"><Table.Tbody>
        {[
          ['路径／频点',`${frozen?.chain_id??result.result?.request.chain_id??'未知'} / ${result.result?.request.frequency_mhz??'未知'} MHz`],
          ['源端／接收读数',`${shown.source} / ${shown.received}`],
          ['整条净损耗',shown.loss],['重复性（样本标准差）',shown.repeatability],['本次单音清理',shown.cleanup],
          ['采用记录',adoptionHistoryLabel(result,!adoptedHistory.isError&&!adoptedHistory.isPaused&&!adoptedHistory.isFetching?adoptedHistory.data:undefined)],
        ].map(([label,value])=><Table.Tr key={label}><Table.Th>{label}</Table.Th><Table.Td>{value}</Table.Td></Table.Tr>)}
      </Table.Tbody></Table>
      <Text size="xs">样本标准差不是完整测量不确定度；采集完成或已有采用记录均不代表认证通过。</Text>
      {Boolean(result.batch_context||result.result?.states?.batch_job_id)&&<Text size="sm" c={!batchChildReady(result)?'yellow':undefined}>
        所属批：{result.batch_context?.job_id??String(result.result?.states?.batch_job_id??'未知')}；本项tone：{result.status==='simulated'?'模拟，未确认真实停发':result.result?.cleanup_confirmed===true?'清理已确认':'清理未知'}；
        {batchChildReady(result)?'服务器已确认父批终止、真实lease释放与父子最终提交；仍以原采用资格为准':'父批活动／最终化或外层释放未确认，不可采用'}。
      </Text>}
      {result.result?.error&&<Text>{result.result.error}</Text>}
      {result.result?.missing_items?.map((text,index)=><Text size="sm" key={index}>{text}</Text>)}
      <details><summary>本次冻结配置、原始回复与读数</summary><Code block style={{maxHeight:300,overflow:'auto',whiteSpace:'pre-wrap'}}>{JSON.stringify(result,null,2)}</Code></details>
    </Alert>}
    {result&&shown?.mock&&<MockCalibrationResult key={`${labId}:${result.run_id}`} records={[result]}/>}
    {preview.isError&&<Alert color="red">采用资格读取失败：{failure(preview.error)}</Alert>}
    {phase==='review'&&display&&preview.data&&batchChildReady(result)&&<Card withBorder><Stack gap="xs">
      <Text fw={600}>服务器采用预览（认证资格未知）</Text>
      <Text>原值：{display.old} · 新值：{display.next} · 差值：{display.delta}</Text>
      <Text size="xs">旧来源与新整条参考面不同的情形由服务器判定；不在页面相减或猜值。</Text>
      {preview.data.eligibility.blockers.map((text,index)=><Text c="red" size="sm" key={index}>{text==='component_replaced'?'测量后更换过部件，请复测。':text==='replacement_scope_unknown'?'换件影响范围待核对，请核对接线后复测。':text}</Text>)}
      {preview.data.eligibility.warnings.map((text,index)=><Text size="sm" key={index}>{text}</Text>)}
      {!allowed&&<Text size="sm" c="dimmed">仅当前保存路径上服务器核验为真实且适用的记录可确认；模拟、历史或不匹配记录不能采用。</Text>}
      <TextInput label="选用截止时间（本地时间，明确填写）" type="datetime-local" value={deadline} disabled={!allowed||adopt.isPending}
        onChange={e=>{setDeadline(e.currentTarget.value);adopt.reset()}}/>
      <Text size="xs">这是操作员选用期限，不是证书有效期；不默认180天。</Text>
      <Button disabled={!allowed||!deadline||Boolean(adopt.data)} loading={adopt.isPending} onClick={()=>{try{
        const signature=JSON.stringify([runId,preview.data?.expected_current_application_id,adoptionRoute?.route_digest,deadline])
        if(confirmAttempt.current?.signature!==signature)confirmAttempt.current={signature,key:crypto.randomUUID()}
        adopt.mutate(buildRouteConfirmation(scope,adoptionRoute!,preview.data!,deadline,confirmAttempt.current.key));setInputError('')
      }catch(error){setInputError(failure(error))}}}>确认采用此实测记录</Button>
    </Stack></Card>}
    {adopt.isPending&&<Alert color="blue">采用请求正在提交，请等待服务器回执；切换显示步骤不会取消请求。</Alert>}
    {(phase==='review'||adopt.isPending||adopt.isError||Boolean(adopt.data))&&<Button variant="subtle" disabled={busy||preview.isFetching||!runId} onClick={()=>{if(runId)void preview.refetch();if(chainId)void adoptedHistory.refetch()}}>重新读取采用预览与历史</Button>}
      {adopt.isError&&<Alert color="red">确认请求未获成功回执：{failure(adopt.error)}。原结果保留，未据此标为已采用；请重新读取预览及采用历史核对服务器是否保存。</Alert>}
      {adopt.data&&<Alert color="blue">已保存操作员确认采用记录：{adopt.data.id}。后续选源以服务器当前适用性及撤销状态为准；不是认证通过，也不改变旧执行。</Alert>}
    <Text size="xs">执行支持：MIMO-First ASC以waveform方式只补一次；native GCM、外部ASC、B2没有整条参考面消费者，显示不支持／未应用，严格模式在硬件前拒绝。</Text>
    {history.isError&&<Alert color="red">历史读取失败：{failure(history.error)}</Alert>}
    <details data-testid="acquisition-history"><summary>采集历史（只读查看）</summary>
    {history.data?.map(row=><Group key={row.run_id} justify="space-between" wrap="nowrap"><Text size="xs">{new Date(row.run_at).toLocaleString()} · {row.result?.request.operating_mode??'历史未知'} · {fixedRouteDisplay(row).label}
      {row.batch_context&&` · 所属批${row.batch_context.job_id??'未知'} · ${row.status==='simulated'?'模拟tone':row.result?.cleanup_confirmed===true?'本项tone已清理':'本项tone未知'} · ${batchChildReady(row)?'父批最终化已确认':'外层释放未确认，不可采用'}`}</Text>
      <Button size="xs" variant="subtle" disabled={Boolean(activeRunId)} onClick={()=>{setPhase('review');setRunId(row.run_id);const frozen=runningRouteIdentity(row);if(frozen)setChainId(frozen.chain_id);adopt.reset();setInputError('')}}>查看记录</Button></Group>)}
    {!history.data?.length&&!history.isError&&<Text size="sm">暂无采集记录。</Text>}
    </details>
    <Title order={5}>所选通路采用历史</Title>
    {adoptedHistory.isError&&<Alert color="red">采用历史读取失败：{failure(adoptedHistory.error)}</Alert>}
    {!adoptedHistory.isError&&!adoptedHistory.isPaused&&adoptedHistory.data?.map(row=><Card withBorder key={`${labId}:${row.id}`}>
      <Text size="sm">{new Date(row.confirmed_at).toLocaleString()} · {row.frequency_mhz} MHz · {row.net_loss_db.toFixed(2)} dB · 认证资格未知</Text>
      <details><summary>采用记录详情</summary><Text size="xs" style={{overflowWrap:'anywhere'}}>模式{row.selection_snapshot.operating_mode} · 截止{String(row.coverage_snapshot.adoption_valid_until??'未知')} · 采集{row.acquisition_run_id} · 采用{row.id}</Text></details>
      <RouteRevocationControl labId={labId} record={row} blocked={busy}/>
    </Card>)}
    {!adoptedHistory.data?.length&&<Text size="sm">当前通路暂无确认采用记录。</Text>}

  </Stack></Card>
}
