import { useEffect, useMemo, useRef, useState } from 'react'
import { skipToken, useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Badge, Button, Card, Checkbox, Code, Group, MultiSelect, Stack, Table, Text, Textarea, TextInput, Title } from '@mantine/core'
import type { BatchJobRecord, BatchPlan, BatchPlanRequest, BatchStartConflict, FixedRouteRecord, RouteSelection } from '../../types/api'
import { previewRouteCalibrationBatch, startRouteCalibrationBatch, fetchRouteCalibrationBatches, fetchRouteCalibrationBatch,
  continueRouteCalibrationBatch, cancelRouteCalibrationBatch, readBatchChildren, readBatchProgress, readBatchReceipt } from '../../api/labProfileService'
import { useOperationalLab } from '../OperationalLab'
import {parseMockCalibrationCsv,mockCalibrationTemplate} from './mockCalibrationCsv'
import {fieldRouteNotice,routeRehearsalNotice} from './calibrationChainView'
import {MockCalibrationResult} from './MockCalibrationResult'
import {batchResultRecord} from './calibrationResultView'
import {withSimulationMarker} from '../LabWorkspace/fixedRouteDisplay'
import { batchCanRelease, batchItemRoute, batchPureSimulationEnded, legacyPreviewEnded, batchCounts, batchStartAttempt, batchStartRequest, batchToneState, batchRejectionCanRelease, findUnsettledBatch, buildBatchContinue,
  afterContinue, batchReviewTarget, batchCableDisplay, batchTableDisplay, buildBatchRequest, changedChildIds, batchChildrenVerified, damagedBatchSummary, batchStartRejected,
  routeMatchesSaved, routeGraphMatchesSaved, type BatchStartAttempt, type BatchReferenceFields, type RouteScope } from './routeCalibrationState'

// 未知启动身份与全局工作锁一起跨卸载保存；只读空历史不能删除它。
type Session={attempt:BatchStartAttempt|null;jobId?:string;release:()=>void;polling?:boolean}
type Observation={row?:BatchJobRecord;records:FixedRouteRecord[];settled?:boolean;error?:string;checkingHistory?:boolean}
const sessions=new Map<string,Session>()
const statusLabels:Record<string,string>={running:'运行中',waiting_manual:'等待人工',paused_failure:'失败暂停',completed:'批处理结束（逐项核对）',
  failed:'批失败（保留其余结果）',cancelled:'已请求结束/取消',cleanup_unconfirmed:'清理未确认',interrupted:'中断，需核验',incomplete:'未完成',
  measuring:'测量中',pending:'待执行',simulated:'模拟，不可采用'}
const message=(error:unknown)=>{
  const detail=(error as {response?:{data?:{detail?:unknown}}})?.response?.data?.detail
  return typeof detail==='string'?detail:error instanceof Error?error.message:'请求失败，服务器状态未知'
}

export function RouteBatchPanel({scope,paths,blocked,fieldUnavailable,onSelectRoute,onInspectChild,onRunningRoute,preparationVisible=true,reviewVisible=true,onPhaseChange}:{scope:RouteScope;paths:RouteSelection[];blocked:boolean;fieldUnavailable:boolean;
  preparationVisible?:boolean;reviewVisible?:boolean;onPhaseChange?:(phase:'prepare'|'collect'|'review')=>void;
  onSelectRoute:(route:RouteSelection|null)=>void;onInspectChild:(runId:string,route:RouteSelection|undefined)=>void;onRunningRoute:(route:RouteSelection)=>void}) {
  const {beginWork}=useOperationalLab(),cache=useQueryClient(),key=`${scope.labId}:${scope.topologyId}`
  const [activeId,setActiveId]=useState<string|null>(sessions.get(key)?.jobId??null),[viewId,setViewId]=useState<string|null>(null)
  const [ids,setIds]=useState<string[]>([]),[frequencies,setFrequencies]=useState(''),[power,setPower]=useState(''),[samples,setSamples]=useState('5')
  const [fixed,setFixed]=useState(false),[safe,setSafe]=useState(false),[references,setReferences]=useState<BatchReferenceFields[]>([])
  const [plan,setPlan]=useState<BatchPlan|null>(null),[request,setRequest]=useState<BatchPlanRequest|null>(null)
  const [mockEnabled,setMockEnabled]=useState(false),[csv,setCsv]=useState('')
  const [modelMock,setModelMock]=useState(false)
  const [automatic,setAutomatic]=useState(false),[sharedPosition,setSharedPosition]=useState('')
  const [detail,setDetail]=useState<string|null>(null)
  const previewRequest=useRef<BatchPlanRequest|null>(null)
  const inputVersion=useRef(0)
  const [operator,setOperator]=useState(''),[note,setNote]=useState(''),[error,setError]=useState('')
  const [manual,setManual]=useState(false),[position,setPosition]=useState(''),[transition,setTransition]=useState<{item:string;id:string}|null>(null)
  const [unknown,setUnknown]=useState(Boolean(sessions.get(key)?.attempt&&!sessions.get(key)?.jobId))
  const mounted=useRef(true)
  const chosenHistory=useRef<string|null>(null)
  const verified=useRef(new Map<string,FixedRouteRecord[]>())
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false}},[])
  const history=useQuery({queryKey:['route-batches',scope.labId],queryFn:()=>fetchRouteCalibrationBatches(scope.labId),retry:false,
    refetchOnWindowFocus:false,enabled:!activeId&&!unknown,staleTime:Infinity,refetchOnMount:'always'})
  const active=useQuery<Observation>({queryKey:['batch-observation',scope.labId,activeId],queryFn:skipToken})
  const checkingHistory=active.data?.checkingHistory===true
  const current=activeId?active.data?.row:undefined
  const childRecords=active.data?.records??[]
  const viewed=useQuery({queryKey:['route-batch',scope.labId,viewId],queryFn:()=>fetchRouteCalibrationBatch(scope.labId,viewId!),
    enabled:Boolean(viewId)&&reviewVisible,retry:false,staleTime:Infinity})
  const viewedChildren=useQuery({queryKey:['route-batch-view-children',scope.labId,viewId,viewed.data?.finalization_id],
    queryFn:()=>readBatchChildren(viewed.data!,changedChildIds(undefined,viewed.data!)),enabled:Boolean(viewed.data&&viewId)&&reviewVisible,retry:false,staleTime:Infinity})
  const frozen=useMemo(()=>batchItemRoute(current?.plan?.items[current.current_index??-1]),[current?.plan,current?.current_index])
  useEffect(()=>{
    if(frozen&&routeMatchesSaved(scope,frozen))onSelectRoute(frozen)
    else if(frozen&&frozen.lab_profile_id===scope.labId&&frozen.topology_id===scope.topologyId&&routeGraphMatchesSaved(scope.graph,frozen))onRunningRoute(frozen)
    else if(activeId&&!checkingHistory)onSelectRoute(null)
  },[frozen,activeId,checkingHistory,scope.dirty,scope.graph,scope.mode,onSelectRoute,onRunningRoute])
  useEffect(()=>{
    const item=current?.items[current.current_index??-1]
    setManual(false);setPosition('');setTransition(item&&current?.transition_id?{item:item.item_id,id:current.transition_id}:null)
  },[current?.transition_id,current?.job_id])
  useEffect(()=>{
    inputVersion.current++;previewRequest.current=null;setPlan(null);setRequest(null);setOperator('');setNote('')
  },[scope.graph,scope.mode,scope.dirty])
  useEffect(()=>{setMockEnabled(false);setCsv('');setReferences([]);setIds([]);setViewId(null)},[scope.labId,scope.topologyId,scope.mode])
  useEffect(()=>{
    if(active.data?.settled&&current){
      verified.current.set(current.job_id,active.data.records)
      const target=batchReviewTarget(chosenHistory.current,current.job_id,!checkingHistory&&current.request?.topology_id===scope.topologyId)
      if(!chosenHistory.current&&target){chosenHistory.current=target;onPhaseChange?.('review');setViewId(target)}
      setActiveId(null);setUnknown(false)
      if(!checkingHistory)onSelectRoute(null)
    }
  },[active.data?.settled,current,onSelectRoute])
  const track=(row:BatchJobRecord,checkingHistory=false)=>{
    let session=sessions.get(key)
    if(session?.jobId&&session.jobId!==row.job_id)return
    if(session?.attempt&&(row.idempotency_key!==session.attempt.key||row.preview_digest!==session.attempt.request.preview_digest||
      row.request?.topology_id!==session.attempt.request.topology_id))return
    if(!session){session={attempt:null,release:beginWork('route-batch','正在核对批次状态、清理和最终提交')};sessions.set(key,session)}
    session.jobId=row.job_id
    if(mounted.current){
      if(!checkingHistory&&!chosenHistory.current&&row.request?.topology_id===scope.topologyId){setViewId(null);onPhaseChange?.('collect')}
      setActiveId(row.job_id);setUnknown(false);setError('')
    }
    if(session.polling)return
    const observation=['batch-observation',scope.labId,row.job_id]
    if(checkingHistory&&damagedBatchSummary(row)){
      // 不以只读详情替代被拒绝的摘要；保留占用，等操作员重新读取历史核对同一批。
      cache.setQueryData<Observation>(observation,{row,records:[],checkingHistory})
      return
    }
    session.polling=true
    const owner=session
    cache.setQueryData<Observation>(observation,{records:[],checkingHistory})
    void(async()=>{
      let previous:BatchJobRecord|undefined
      let records:FixedRouteRecord[]=[]
      let frozen=row
      for(;;){
        try{
          // 已最终提交的历史摘要保留全部子项身份，只需核对所属子记录，详情由操作员选中后再读。
          if(!checkingHistory&&!frozen.plan){
            frozen=await fetchRouteCalibrationBatch(scope.labId,row.job_id)
            if(!frozen.plan||frozen.preview_digest!==row.preview_digest||frozen.idempotency_key!==row.idempotency_key)
              throw new Error('批次清单不完整或身份不一致')
          }
          let latest=checkingHistory?row:await readBatchProgress(frozen)
          if(!checkingHistory&&latest.finalization_committed&&!previous?.finalization_committed){
            // 最终提交后再次读取整份冻结记录，包括开关回执；不复用执行时读数。
            const final=frozen.finalization_committed?frozen:await fetchRouteCalibrationBatch(scope.labId,row.job_id)
            if(final.finalization_id!==latest.finalization_id||final.idempotency_key!==row.idempotency_key||
              final.preview_digest!==row.preview_digest||!final.plan||final.plan.items.length!==latest.items.length||
              final.items.length!==latest.items.length||final.items.some((item,index)=>item.item_id!==latest.items[index].item_id||
                item.run_id!==latest.items[index].run_id||item.item_id!==final.plan!.items[index].item_id))
              throw new Error('最终提交与当前批次不一致')
            latest=frozen=final
          }
          const ids=changedChildIds(previous,latest)
          const updates=await readBatchChildren(latest,ids)
          const combined=new Map([...records,...updates].map(r=>[r.run_id,r]))
          const checked=latest.items.flatMap(item=>item.run_id&&combined.has(item.run_id)?[combined.get(item.run_id)!]:[])
          if(!batchChildrenVerified(latest,checked))throw new Error('子项与本批次或最终提交不一致')
          previous=latest;records=checked
          for(const record of updates)cache.setQueryData(['fixed-route-acquisition',scope.labId,record.run_id],record)
          if(batchCanRelease(latest,records)||(checkingHistory&&legacyPreviewEnded(latest,records))){
            if(!checkingHistory){
              cache.setQueryData(['route-batch',scope.labId,row.job_id],latest)
              cache.setQueryData<BatchJobRecord[]>(['route-batches',scope.labId],old=>old?.some(r=>r.job_id===row.job_id)?
                old.map(r=>r.job_id===row.job_id?{...latest,plan:null}:r):[{...latest,plan:null},...(old??[])])
              void cache.invalidateQueries({queryKey:['fixed-route-acquisitions',scope.labId]})
            }
            cache.setQueryData(['route-batch-view-children',scope.labId,row.job_id,latest.finalization_id],records)
            owner.release();if(sessions.get(key)===owner)sessions.delete(key)
            cache.setQueryData<Observation>(observation,{row:latest,records,settled:true,checkingHistory})
            return
          }
          cache.setQueryData<Observation>(observation,{row:latest,records,checkingHistory})
        }catch(cause){
          cache.setQueryData<Observation>(observation,{records:[],error:message(cause),checkingHistory})
        }
        await new Promise(resolve=>setTimeout(resolve,previous?.finalization_committed?5000:700))
      }
    })()
  }
  const attempt=sessions.get(key)?.attempt
  const receipt=useQuery({queryKey:['batch-receipt',scope.labId,attempt?.key],enabled:unknown&&!!attempt&&!activeId,
    retry:false,refetchInterval:1500,queryFn:async()=>{
      const status=await readBatchReceipt(scope.labId,attempt!.request,attempt!.key)
      const row=status.state==='committed'&&status.job_id?await fetchRouteCalibrationBatch(scope.labId,status.job_id):null
      return {status,row}
    }})
  useEffect(()=>{
    const row=receipt.data?.row
    if(unknown&&row&&attempt&&sessions.get(key)?.attempt===attempt&&!activeId)track(row)
  },[unknown,receipt.data,attempt,activeId])
  useEffect(()=>{
    const session=sessions.get(key)
    if(session?.jobId&&!activeId){setActiveId(session.jobId);setUnknown(false);return}
    if(session?.jobId===activeId&&session&&!session.polling&&!history.isFetching&&!history.isError&&history.isFetchedAfterMount){
      const fresh=history.data?.find(row=>row.job_id===activeId)
      if(fresh)track(fresh,fresh.finalization_committed||damagedBatchSummary(fresh))
    }
    if(activeId||session?.attempt||history.isFetching||history.isError||!history.isFetchedAfterMount)return
    const knownChildren=[...verified.current.values()].flat()
    const running=history.data?.find(row=>['running','waiting_manual','paused_failure'].includes(row.status))??
      findUnsettledBatch(history.data,knownChildren)
    if(running)track(running,running.finalization_committed||damagedBatchSummary(running))
  },[history.data,history.isFetching,history.isError,history.isFetchedAfterMount,activeId])
  const clearPreview=()=>{inputVersion.current++;previewRequest.current=null;setPlan(null);setRequest(null);setOperator('');setNote('');setError('')}
  const preview=useMutation({mutationFn:(body:BatchPlanRequest)=>previewRouteCalibrationBatch(scope.labId,body),
    onMutate:body=>{previewRequest.current=body},
    onSuccess:(value,body)=>{if(previewRequest.current===body&&value.lab_profile_id===scope.labId&&value.topology_id===scope.topologyId){setPlan(value);setRequest(body);setError('')}},onError:cause=>setError(message(cause))})
  const start=useMutation({mutationFn:(attempt:BatchStartAttempt)=>startRouteCalibrationBatch(scope.labId,attempt.request,attempt.key),
    onSuccess:(row,attempt)=>{if(sessions.get(key)?.attempt===attempt)track(row)},onError:async(cause,attempt)=>{
      if(sessions.get(key)?.attempt!==attempt||sessions.get(key)?.jobId)return
      setUnknown(true);setError(`开始回执未确认：${message(cause)}。请等待核实，不要另起测量。`)
      const {status,data}=(cause as {response?:{status?:number;data?:BatchStartConflict}})?.response??{}
      if(!batchStartRejected(status,data?.code))return
      const response=await history.refetch()
      if(sessions.get(key)?.attempt!==attempt||sessions.get(key)?.jobId)return
      if(response.isSuccess&&!response.isPaused&&batchRejectionCanRelease(status,response.data,attempt.key,[...verified.current.values()].flat(),data?.code)){
        sessions.get(key)?.release();sessions.delete(key)
        if(mounted.current){setUnknown(false);setPlan(null);setRequest(null);setError(`服务器未受理本次请求，已核对无活动批：${message(cause)}。${status===409?'请等待其他工作结束后':'修正输入后'}重新预览。`)}
      }
    }})
  const resume=useMutation({mutationFn:(body:ReturnType<typeof buildBatchContinue>)=>continueRouteCalibrationBatch(scope.labId,activeId!,body),
    onSuccess:(_,sent)=>setTransition(current=>afterContinue(current,sent)),onError:cause=>setError(message(cause))})
  const cancel=useMutation({mutationFn:()=>cancelRouteCalibrationBatch(scope.labId,activeId!),
    onSuccess:()=>setTransition(null),onError:cause=>setError(`取消回执未知：${message(cause)}；未认为已停发或释放。`)})
  const begin=()=>{try{
    if(!request||!plan)throw new Error('请先预览完整清单')
    const body=batchStartRequest(scope,request,plan),old=sessions.get(key)
    if(old||blocked)throw new Error('其他工作尚未结束')
    const attempt=batchStartAttempt(null,body,crypto.randomUUID())
    sessions.set(key,{attempt,release:beginWork('route-batch','正在核实批次是否已受理，暂不能切换实验室')})
    chosenHistory.current=null;setUnknown(true);onPhaseChange?.('collect');start.mutate(attempt)
  }catch(cause){setError(message(cause))}}
  const frequencyList=frequencies.split(/[,，\s]+/).filter(Boolean).map(Number)
  const formBlocked=blocked||unknown||Boolean(activeId)||scope.dirty||scope.mode!=='mimo_ota'||history.isPending||history.isError
  const tone=current?batchToneState(current,childRecords):'unknown'
  const waiting=Boolean(!checkingHistory&&current&&['waiting_manual','paused_failure'].includes(current.status))
  const renderJob=(row:BatchJobRecord,readonly:boolean)=>{
    const count=batchCounts(row)
    const displayedRecords=readonly?(!viewedChildren.isError&&!viewedChildren.isPaused&&!viewedChildren.isFetching?viewedChildren.data??[]:[]):childRecords
    const simulationEnded=batchPureSimulationEnded(row,displayedRecords)
    const childrenVerified=batchChildrenVerified(row,displayedRecords)
    return <Card withBorder data-testid={readonly?'batch-history-detail':'batch-active-detail'}><Stack gap="xs">
      <Text fw={600}>{readonly?'只读批历史':'活动批'}：{row.job_id}</Text>
      <Badge color={row.items.some(i=>i.status==='simulated')?'yellow':'blue'}>{statusLabels[row.status]??'未知'}</Badge>
      <Text>共{count.total}项 · 实测完成{count.completed} · 模拟{count.simulated} · 失败{count.failed}；单项完成不等于整套成功。</Text>
      <Text>外层控制释放：{row.f64_control_released===true?'服务器确认': '未确认'}；父子最终提交：{row.finalization_committed===true&&row.finalization_id?'服务器确认':'未确认'}</Text>
      {simulationEnded&&<Alert color="yellow">纯模拟软件任务已结束；未取得真实控制，未证明实物停发或真实控制释放。模拟结果不可采用。</Alert>}
      {readonly&&legacyPreviewEnded(row,displayedRecords)&&<Alert color="yellow">旧版模拟命令预览已结束。未记录清理凭据，不代表实物已停发，不能用于正式校准。</Alert>}
      {row.error&&<Alert color="red">{row.error}</Alert>}
      {row.request?.auto_virtual_steps&&<Text>自动继续虚拟步骤：已执行 {row.items.filter(i=>i.virtual_step).length} 项，未确认任何现场接线。</Text>}
      <Table.ScrollContainer minWidth={700}><Table withTableBorder striped data-testid="batch-result-table">
        <Table.Thead><Table.Tr>{['路径／频点','采集状态','净损耗','重复性','单音清理','审阅'].map(label=><Table.Th key={label}>{label}</Table.Th>)}</Table.Tr></Table.Thead>
        <Table.Tbody>{row.items.map((item,index)=>{
          const record=batchResultRecord(row,item,displayedRecords),shown=record?batchTableDisplay(item,record,childrenVerified):null
          return <Table.Tr key={item.item_id}>
            <Table.Td>{item.request.chain_id}<br/>{item.request.frequency_mhz} MHz<br/>{item.request.reference_antenna}</Table.Td>
            <Table.Td><Text size="sm">{shown?.label??withSimulationMarker(statusLabels[item.status]??'未知',Boolean(item.request.mock_input||item.request.mock_model)||item.status==='simulated')}{index===row.current_index?'（当前项）':''}</Text>
              {item.error&&<Text size="xs" c="red">{item.error}</Text>}{record?.result?.error&&<Text size="xs" c="red">{record.result.error}</Text>}
              {record?.result?.missing_items?.map((value,i)=><Text size="xs" c="orange" key={i}>{value}</Text>)}
            </Table.Td>
            <Table.Td>{shown?.loss??'未读取对应记录'}</Table.Td><Table.Td>{shown?.repeatability??'未知'}</Table.Td>
            <Table.Td>{shown?.cleanup??'未确认'}</Table.Td>
            <Table.Td>{item.run_id?<Button size="xs" variant="light" onClick={()=>onInspectChild(item.run_id!,activeId?undefined:batchItemRoute(row.plan?.items.find(i=>i.item_id===item.item_id)))}>查看读数与采用资格</Button>:<Text size="xs">尚无采集记录</Text>}</Table.Td>
          </Table.Tr>
        })}</Table.Tbody>
      </Table></Table.ScrollContainer>
      <Text size="xs">重复性为样本标准差，不是完整不确定度。本项停发不等于父批控制已释放；采用资格须逐项向服务器核对。</Text>
      <details onToggle={e=>setDetail(e.currentTarget.open?row.job_id:null)}><summary>冻结清单、接线声明与逐开关回执</summary>
        {detail===row.job_id&&<Code block style={{maxHeight:240,overflow:'auto',whiteSpace:'pre-wrap'}}>{JSON.stringify(row,null,2)}</Code>}</details>
    </Stack></Card>
  }
  return <Stack gap="sm" data-testid="route-batch-panel">
    <div style={{display:preparationVisible?'block':'none'}} data-testid="batch-route-preparation">
    <Title order={5}>采集清单</Title>
    {fieldUnavailable?<Alert color="yellow">{fieldRouteNotice}</Alert>:<>
    <Alert color="yellow">{routeRehearsalNotice}</Alert>
    <Text size="sm">一条路径、一个频点也是一项清单；可能切换开关，须先核对服务器预览。</Text>
    <Alert color="blue">使用本图保存路径，先完整预览再明确开始。自动切换仅限服务器核验支持的SP6T目标槽；SPDT／未知拒绝。固定直连零开关I/O、无需开关接线声明；换线或移动参考天线等待人工。声明不是RF认证。</Alert>
    <fieldset disabled={formBlocked||preview.isPending} style={{border:0,padding:0,minWidth:0}}><Stack gap="xs">
      <MultiSelect label="批量保存路径" value={ids} data={paths.map(p=>({value:p.chain_id,label:`${p.ce_port} → 探头${p.probe_id}${p.polarization} · ${p.chain_id}`}))}
        onChange={value=>{clearPreview();setIds(value)}}/>
      <Button variant="light" disabled={!paths.length} onClick={()=>{clearPreview();setIds(paths.map(p=>p.chain_id))}}>全选已保存路径</Button>
      <TextInput label="批量频点（MHz，逗号分隔）" value={frequencies} onChange={e=>{clearPreview();setFrequencies(e.currentTarget.value)}}/>
      <TextInput label="批量请求功率（dBm，不作实测值）" value={power} onChange={e=>{clearPreview();setPower(e.currentTarget.value)}}/>
      <TextInput label="每项采样数（2–10）" value={samples} onChange={e=>{clearPreview();setSamples(e.currentTarget.value)}}/>
      <Text fw={600}>模拟演练：请选择数据来源</Text>
      <Checkbox label="按完整链路模型模拟（非实测）" checked={modelMock} onChange={e=>{clearPreview();setModelMock(e.currentTarget.checked);setMockEnabled(false);setAutomatic(false)}}/>
      {modelMock&&<Alert color="yellow">仅允许全模拟仪器。接收线缆先生成带来源的模拟校准记录，完整通路引用并去嵌一次；无需输入样本或线损，不能正式采用。</Alert>}
      <Checkbox label="批量模拟演练样本（CSV）" checked={mockEnabled} onChange={e=>{clearPreview();setMockEnabled(e.currentTarget.checked);setModelMock(false);setAutomatic(false)}}/>
      {(modelMock||mockEnabled)&&<>
        <Checkbox label="自动继续虚拟步骤" checked={automatic} onChange={e=>{clearPreview();setAutomatic(e.currentTarget.checked)}}/>
        <Text size="sm">仅限全模拟、固定直连、同一虚拟参考位置。不会操作开关或代替现场确认。</Text>
        <TextInput label="统一虚拟参考位置" description="只用于尚未填写的位置；已逐项填写的值优先。" value={sharedPosition}
          onChange={e=>{clearPreview();setSharedPosition(e.currentTarget.value)}}/>
        <Button variant="light" onClick={()=>{try{
          const text=mockCalibrationTemplate(ids,frequencyList,Number(samples))
          const link=document.createElement('a');link.href=URL.createObjectURL(new Blob(['\uFEFF',text],{type:'text/csv;charset=utf-8'}))
          link.download='模拟样本模板.csv';link.click();setTimeout(()=>URL.revokeObjectURL(link.href),1000)
        }catch(cause){setError(message(cause))}}}>下载模拟样本模板</Button>
      </>}
      <details open={!modelMock&&!mockEnabled}><summary>逐项填写或查看参考位置和接收线损</summary>
      {ids.flatMap(chainId=>frequencyList.filter(f=>Number.isFinite(f)&&f>0).map(frequency=>{
        const ref=references.find(r=>r.chainId===chainId&&r.frequency===frequency)??{chainId,frequency,antenna:'',cable:'',cableSource:''}
        const shown=batchCableDisplay(ref,mockEnabled||modelMock,request)
        const change=(field:'antenna'|'cable'|'cableSource',value:string)=>{clearPreview();setReferences(old=>[...old.filter(r=>r.chainId!==chainId||r.frequency!==frequency),{...ref,[field]:value}])}
        return <Card withBorder key={`${chainId}:${frequency}`} padding="xs"><Stack gap="xs"><Text size="sm">{chainId} · {frequency} MHz</Text>
          <TextInput label={`参考天线／位置 ${chainId} @${frequency}`} placeholder={modelMock||mockEnabled?sharedPosition:''} value={ref.antenna} onChange={e=>change('antenna',e.currentTarget.value)}/>
          <TextInput label={`接收线损（dB） ${chainId} @${frequency}`} value={shown.cable} readOnly={mockEnabled||modelMock} onChange={e=>change('cable',e.currentTarget.value)}/>
          <TextInput label={`接收线依据 ${chainId} @${frequency}`} value={shown.cableSource} readOnly={mockEnabled||modelMock} onChange={e=>change('cableSource',e.currentTarget.value)}/>
          {modelMock&&<Text size="xs">手填线损不参与模型模拟，以服务器关联线缆记录为准。</Text>}
          {mockEnabled&&<Text size="xs" c="dimmed">接收线损与依据由CSV提供，为只读；修改CSV后重新预览。</Text>}
        </Stack></Card>
      }))}
      </details>
      {mockEnabled&&<Stack gap="xs"><Alert color="yellow">仅导入所选路径×频点，样本编号须完整1..N；参考天线／位置须先明确填写。CSV线损与来源为空时只留样本，不计算损耗。expected仅显示差值，非PASS。</Alert>
        <Text size="xs">列：chain_id,frequency_mhz,sample_index,source_before_dbm,received_dbm,source_after_dbm,receive_cable_loss_db,receive_cable_source,expected_loss_db</Text>
        <TextInput label="选择模拟样本 CSV 文件" type="file" accept=".csv,text/csv" onChange={e=>{const file=e.currentTarget.files?.[0];clearPreview();setCsv('');const version=inputVersion.current;if(file)void file.text().then(text=>{if(inputVersion.current===version&&mounted.current)setCsv(text)}).catch(cause=>{if(inputVersion.current===version&&mounted.current)setError(message(cause))})}}/>
        <Textarea label="模拟样本 CSV 内容" minRows={5} value={csv} onChange={e=>{clearPreview();setCsv(e.currentTarget.value)}}/>
      </Stack>}
      <Checkbox label="已核对清单的固定接线条件" checked={fixed} onChange={e=>{clearPreview();setFixed(e.currentTarget.checked)}}/>
      <Checkbox label="已确认请求功率及现场安全条件" checked={safe} onChange={e=>{clearPreview();setSafe(e.currentTarget.checked)}}/>
      <Button loading={preview.isPending} onClick={()=>{clearPreview();try{
        let refs=ids.flatMap(chainId=>frequencyList.map(frequency=>{
          const row=references.find(r=>r.chainId===chainId&&r.frequency===frequency)
          return {chainId,frequency,antenna:row?.antenna.trim()||((modelMock||mockEnabled)?sharedPosition.trim():''),
            cable:row?.cable??'',cableSource:row?.cableSource??''}
        })),matrix:BatchPlanRequest['mock_inputs']|undefined
        if(mockEnabled){
          const antennas:Record<string,string>={}
          for(const id of ids){const values=refs.filter(r=>r.chainId===id).map(r=>r.antenna);if(!values[0]||values.some(v=>v!==values[0]))throw new Error(`${id}：CSV导入须先填写一致的已核对参考天线／位置`);antennas[id]=values[0]}
          const imported=parseMockCalibrationCsv(csv,{chainIds:ids,frequenciesMhz:frequencyList,sampleCount:Number(samples),referenceAntennas:antennas})
          matrix=imported.mockInputs;refs=imported.references.map(r=>({chainId:r.chain_id,frequency:r.frequency_mhz,antenna:r.reference_antenna,cable:r.receive_cable_loss_db==null?'':String(r.receive_cable_loss_db),cableSource:r.receive_cable_source??''}))
        }
        const body=buildBatchRequest(scope,paths,ids,frequencyList,refs,{power,samples,fixed,safe},matrix??undefined,modelMock)
        body.auto_virtual_steps=(mockEnabled||modelMock)&&automatic
        preview.mutate(body)
      }catch(cause){setError(message(cause))}}}>预览完整批清单</Button>
    </Stack></fieldset>
    {scope.dirty&&<Alert color="yellow">未保存草稿，批预览与开始均禁用。</Alert>}
    {plan&&request&&<Card withBorder data-testid="batch-plan"><Stack gap="xs"><Text fw={600}>服务器完整清单：{plan.items.length}项</Text>
      {[...new Set(plan.items.flatMap(i=>i.configuration_scope.warnings))].map(warning=><Alert color="yellow" key={warning}>{warning}</Alert>)}
      {plan.items.map((item,index)=>{const selected=batchItemRoute(item);return <Card key={item.item_id} padding="xs"><Text size="sm">{index+1}. {item.request.chain_id} · {item.request.frequency_mhz} MHz · {item.request.reference_antenna}</Text>
        {item.request.mock_input&&<Text size="sm" c="yellow">模拟演练（非实测）· {item.request.mock_input.samples.length}样本 · {item.request.receive_cable_loss_db==null||!item.request.receive_cable_source?'只留样本，不计算损耗':'只计算演练损耗，formal=false'}</Text>}
        <Text size="xs">正常段{item.route_selection.node_ids.join(' → ')}；参考段{item.route_selection.calibration_node_ids.join(' → ')}；{item.transition_reasons.join('；')}</Text>
        <Button size="xs" variant="subtle" disabled={Boolean(activeId)||!routeMatchesSaved(scope,selected)} onClick={()=>onSelectRoute(selected??null)}>原图高亮此项正常及参考段</Button></Card>})}
      {plan.switch_scope_digest&&<Stack gap="xs"><Text size="xs" style={{overflowWrap:'anywhere'}}>开关范围摘要：{plan.switch_scope_digest}</Text>
        <Code block style={{maxHeight:220,overflow:'auto',whiteSpace:'pre-wrap'}}>{JSON.stringify(plan.items.flatMap(i=>i.switch_steps),null,2)}</Code>
        <TextInput label="接线声明操作员（自述，非认证身份）" value={operator} disabled={formBlocked} onChange={e=>{setOperator(e.currentTarget.value);setRequest(old=>old?{...old,switch_wiring_confirmation:null}:null)}}/>
        <TextInput label="接线核对说明" value={note} disabled={formBlocked} onChange={e=>{setNote(e.currentTarget.value);setRequest(old=>old?{...old,switch_wiring_confirmation:null}:null)}}/>
        <Button disabled={formBlocked||!operator.trim()||!note.trim()} loading={preview.isPending} onClick={()=>{
          preview.mutate({...request,preview_digest:null,switch_wiring_confirmation:{operator:operator.trim(),note:note.trim(),confirmed_at:new Date().toISOString(),switch_scope_digest:plan.switch_scope_digest!}})
        }}>确认本范围接线声明并重新预览</Button>
        <Text size="xs">声明带时区时间并进入新摘要。路径、频点或参考输入改变后须重新核对。</Text>
      </Stack>}
      <Text size="xs" style={{overflowWrap:'anywhere'}}>预览摘要：{plan.preview_digest}</Text>
      <Button disabled={formBlocked||preview.isPending||Boolean(plan.switch_scope_digest&&(!plan.switch_wiring_confirmation||!request.switch_wiring_confirmation))} loading={start.isPending} onClick={begin}>明确开始此批校准</Button>
    </Stack></Card>}
    </>}
    </div>
    {unknown&&!activeId&&<Alert color="yellow"><Text>正在提交，正在核实是否已受理。{receipt.data?.status.state==='checking'?'服务器正在核验配置，尚未启动采集。':'未取得批号前保留占用，不会重复启动。'}</Text>
      <Button loading={receipt.isFetching} disabled={!attempt} onClick={()=>void receipt.refetch()}>只读核对本次受理状态</Button></Alert>}
    <Button variant="light" loading={history.isFetching} onClick={()=>{void history.refetch();if(viewId)void viewed.refetch()}}>读取批历史／恢复活动批</Button>
    {error&&<Alert color="red" style={{whiteSpace:'pre-wrap'}}>{error}</Alert>}
    {activeId&&checkingHistory&&<Alert color="yellow">{damagedBatchSummary(current)?
      '历史批次清单缺损，暂不能启动。核实后请重新读取批历史。':'正在核对历史批次的子项与清理凭据，核实前暂不能启动。'}{activeId} · {active.data?.error??current?.error}</Alert>}
    {activeId&&!checkingHistory&&(!current||active.isError)&&<Alert color="yellow">活动批状态未知，保留锁与取消入口，不认为停发、释放或最终提交。</Alert>}
    {current&&!checkingHistory&&renderJob(current,false)}
    {current&&!checkingHistory&&<MockCalibrationResult key={`${scope.labId}:${current.job_id}`} records={childRecords.filter(r=>r.lab_profile_id===scope.labId&&current.items.some(i=>i.run_id===r.run_id))}/>}
    {waiting&&current&&<Alert color={tone==='simulated'?'yellow':'blue'} data-testid="batch-manual"><Stack gap="xs">
      <Text>{current.status==='paused_failure'?'失败暂停：确认后只跳过失败项，不重测':'等待当前参考位置与接线确认'}</Text>
      <Text>{tone==='simulated'?'模拟人工步骤；未确认实物停发或换线安全':tone==='confirmed'?'已读取所有已启动项的真实单音清理确认；仅可核对此步骤接线／位置':'单音清理未知，禁止换线或移动参考天线，也不允许继续。'}</Text>
      <Text>当前参考位置：{current.items[current.current_index??-1]?.request.reference_antenna??'未知'}</Text>
      <TextInput label="重新输入当前参考位置" value={position} onChange={e=>setPosition(e.currentTarget.value)}/>
      <Checkbox label="确认仅对应当前项和当前人工步骤" checked={manual} onChange={e=>setManual(e.currentTarget.checked)}/>
      <Button disabled={tone==='unknown'||!manual||!transition} loading={resume.isPending} onClick={()=>{try{
        const body=buildBatchContinue(current,childRecords,transition!.item,transition!.id,position,manual);resume.mutate(body)
      }catch(cause){setError(message(cause))}}}>{current.status==='paused_failure'?'跳过失败项并继续':'确认当前步骤并继续'}</Button>
    </Stack></Alert>}
    {activeId&&!checkingHistory&&<Button color="red" loading={cancel.isPending} onClick={()=>cancel.mutate()}>取消批校准并等待真实停发／释放</Button>}
    {history.isError&&<Alert color="red">批历史读取失败：{message(history.error)}；没有据此解锁。</Alert>}
    <div style={{display:reviewVisible?'block':'none'}} data-testid="batch-route-review">
    <details data-testid="batch-history"><summary>批历史（只读查看，不覆盖活动身份）</summary>
    {history.data?.map(row=><Group key={row.job_id} justify="space-between"><Text size="xs">{row.job_id} · {statusLabels[row.status]}{row.items.some(i=>i.request.mock_input||i.request.mock_model||i.status==='simulated')?' · 模拟演练（非实测）':''}</Text><Button size="xs" variant="subtle" onClick={()=>{chosenHistory.current=row.job_id;onPhaseChange?.('review');setViewId(row.job_id)}}>只读查看</Button></Group>)}
    {!history.data?.length&&!history.isError&&<Text size="sm">暂无批历史；不是停发或未启动的证明。</Text>}
    </details>
    {viewed.isError&&<Alert color="red">只读历史读取失败：{message(viewed.error)}</Alert>}
    {viewId&&(viewed.isFetching||viewedChildren.isFetching)&&<Alert color="blue">正在读取所选批次 {viewId} 的清单和子项明细，请稍候。</Alert>}
    {viewedChildren.isError&&<Alert color="red">子项读取失败：{message(viewedChildren.error)}</Alert>}
    {viewed.data&&!viewed.isError&&renderJob(viewed.data,true)}
    {viewed.data&&!viewed.isError&&!viewed.isPaused&&!viewedChildren.isError&&!viewedChildren.isPaused&&<MockCalibrationResult key={`${scope.labId}:${viewId}`} records={(viewedChildren.data??[]).filter(r=>r.lab_profile_id===scope.labId&&viewed.data!.items.some(i=>i.run_id===r.run_id))}/>}
    </div>
  </Stack>
}
