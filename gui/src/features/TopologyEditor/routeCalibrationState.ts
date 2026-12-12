import type { FixedRouteRequest, FixedRouteRecord, RouteSelection, RouteApplicationPreview, ConfirmRouteApplication,
  BatchPlanRequest, BatchPlan, BatchJobRecord, BatchContinueRequest, ExplicitMockInput, BatchMockInput } from '../../types/api'
import type { SwitchTopology } from '../../api/switchTopologyService'
import { getDraftModeConnectionIds } from './topologyDraft'
import { fixedRouteDisplay } from '../LabWorkspace/fixedRouteDisplay'

export type RouteScope = { labId:string; topologyId:string; mode:string; dirty:boolean; graph:SwitchTopology }
export type RouteFields = {frequency:string;power:string;antenna:string;cable:string;cableSource:string;samples:string;fixed:boolean;safe:boolean}

export function routeMatchesSaved(scope:RouteScope,route:RouteSelection|null|undefined) {
  return !scope.dirty && scope.mode!=='calibration' && Boolean(route && route.lab_profile_id===scope.labId &&
    route.topology_id===scope.topologyId && route.operating_mode===scope.mode && route.route_digest &&
    route.configuration_digest && route.node_ids.length>=2 && route.connection_ids.length && routeGraphMatchesSaved(scope.graph,route))
}

export function routeGraphMatchesSaved(graph:SwitchTopology,route:RouteSelection) {
  // 全params（含internal_paths）与已有服务器快照比较，仅排除原展示字段；不重算摘要/校准资格。
  const sorted=(value:any):any=>Array.isArray(value)?value.map(sorted):value&&typeof value==='object'?
    Object.fromEntries(Object.entries(value).filter(([,v])=>v!==undefined).sort(([a],[b])=>a.localeCompare(b)).map(([k,v])=>[k,sorted(v)])):value
  const equal=(a:unknown,b:unknown)=>JSON.stringify(sorted(a))===JSON.stringify(sorted(b))
  const params=(node:any)=>Object.fromEntries(Object.entries(node.params??{}).filter(([key])=>
    !['visible_modes','description','notes',...(node.id===route.node_ids[0]?['ce_port']:[])].includes(key)))
  const allNodes=[...route.nodes,...route.calibration_nodes]
  if(allNodes.some(node=>{const view=graph.nodes.find(item=>item.id===node.id);return !view||view.type!==node.type||!equal(params(view),params(node))}))return false
  const normal=new Set(getDraftModeConnectionIds(graph,route.operating_mode)),reference=new Set(getDraftModeConnectionIds(graph,'calibration'))
  const pairs=[...route.connections.map(edge=>({edge,active:normal})),...route.calibration_connections.map(edge=>({edge,active:reference}))]
  for(const {edge,active} of pairs){
    const view=graph.connections.find(item=>item.id===edge.id)
    if(!view||!active.has(view.id)||view.source!==edge.source||view.target!==edge.target||
      (view.source_pin??'out')!==(edge.source_pin??'out')||(view.target_pin??'in')!==(edge.target_pin??'in'))return false
  }
  const declared=route.connection_ids.map(id=>graph.connections.find(edge=>edge.id===id)?.ce_port).filter(value=>value!=null).map(value=>String(value).trim())
  const root=graph.nodes.find(node=>node.id===route.node_ids[0])!
  // CE标签仅在Task1规定的ce_port节点、且无显式端口声明时参与身份，不比较其他展示文案。
  return declared.length?declared.every(port=>port===route.ce_port):
    String(root.params?.ce_port??(root.type==='ce_port'?root.label:'' )).trim()===route.ce_port
}

export function buildRouteAcquisitionRequest(scope:RouteScope,route:RouteSelection,form:RouteFields,mockInput?:ExplicitMockInput,modelMock=false):FixedRouteRequest {
  if(modelMock&&mockInput)throw new Error('模型模拟与自备样本不能同时选择')
  const frequency=Number(form.frequency),power=Number(form.power),count=Number(form.samples)
  if (!routeMatchesSaved(scope,route) || !form.frequency.trim() || !form.power.trim() ||
    !Number.isFinite(frequency) || frequency<=0 || !Number.isFinite(power) || power< -100 || power>0 ||
    !Number.isInteger(count) || count<2 || count>10 || !form.antenna.trim() || !form.fixed || !form.safe ||
    (!modelMock && form.cable.trim() && !Number.isFinite(Number(form.cable)))) throw new Error('请先保存拓扑、选择当前完整路径，填写有效采集参数并确认固定接线和安全条件。')
  if(mockInput&&(mockInput.samples.length!==count||mockInput.samples.some(s=>[s.source_before_dbm,s.received_dbm,s.source_after_dbm].some(v=>typeof v!=='number'||!Number.isFinite(v)))||mockInput.expected_loss_db!=null&&!Number.isFinite(mockInput.expected_loss_db)))throw new Error('模拟样本须完整且数量匹配，每项为有限数值')
  return {...(modelMock?{mock_model:'full_route_v1' as const}:{}),...(mockInput?{mock_input:mockInput}:{}),chain_id:route.chain_id,topology_id:route.topology_id,operating_mode:route.operating_mode,
    route_digest:route.route_digest,configuration_digest:route.configuration_digest!,frequency_mhz:frequency,
    requested_power_dbm:power,sample_count:count,reference_antenna:form.antenna.trim(),
    receive_cable_loss_db:!modelMock&&form.cable.trim()?Number(form.cable):null,receive_cable_source:modelMock?null:form.cableSource.trim()||null,
    fixed_route_confirmed:true,safety_confirmed:true}
}

export function runningRouteIdentity(record:FixedRouteRecord|undefined) {
  return record?.result?.version===2 ? record.result.configuration?.route_selection as RouteSelection|undefined : undefined
}

export function canReleaseRouteStart(pending:boolean,status:number|undefined,history:FixedRouteRecord[]|undefined) {
  return !pending && typeof status==='number' && status>=400 && status<500 && Array.isArray(history) &&
    !history.some(row=>row.status==='running')
}

export function routePreviewDisplay(preview:RouteApplicationPreview) {
  const db=(value:number|null|undefined)=>typeof value==='number' && Number.isFinite(value)?`${value.toFixed(2)} dB`:'未知'
  return {old:db(preview.old_value_db),next:db(preview.new_net_loss_db),delta:db(preview.delta_db)}
}

export function canAdoptRoute(scope:RouteScope,route:RouteSelection|null|undefined,preview:RouteApplicationPreview|undefined,runId?:string) {
  return Boolean(routeMatchesSaved(scope,route) && preview && preview.selection &&
    (!runId || preview.acquisition_run_id===runId) && preview.selection.lab_profile_id===scope.labId &&
    preview.selection.topology_id===scope.topologyId && preview.selection.operating_mode===scope.mode &&
    preview.selection.chain_id===route?.chain_id && preview.selection.route_digest===route?.route_digest &&
    preview.eligibility.eligible_for_adoption && preview.eligibility.measurement_provenance==='real')
}

export function buildRouteConfirmation(scope:RouteScope,route:RouteSelection,preview:RouteApplicationPreview,deadline:string,key:string):ConfirmRouteApplication {
  const until=new Date(deadline)
  if (!canAdoptRoute(scope,route,preview) || !deadline.trim() || !Number.isFinite(until.getTime()) || until.getTime()<=Date.now())
    throw new Error('请选择仍适用的服务器真实记录，并明确填写未来的选用截止时间。')
  return {acquisition_run_id:preview.acquisition_run_id,route_digest:preview.selection!.route_digest,
    expected_current_application_id:preview.expected_current_application_id??null,idempotency_key:key,
    confirmed:true,adoption_valid_until:until.toISOString()}
}

export type BatchReferenceFields={chainId:string;frequency:number;antenna:string;cable:string;cableSource:string}
export function batchItemRoute(item:Pick<BatchPlan['items'][number],'route_selection'|'request'|'configuration_scope'>|undefined):RouteSelection|undefined {
  if(!item)return undefined
  // 批生产者将选路scope独立冻结，route.configuration_digest允许为空；只在显示适配中引用权威摘要。
  const {route_selection:route,request,configuration_scope:scope}=item,payload=scope.payload,topology=payload.topology
  if(!scope.configuration_complete||!/^[a-f0-9]{64}$/.test(scope.digest)||request.configuration_digest!==scope.digest||
    route.configuration_digest!=null&&route.configuration_digest!==scope.digest||request.route_digest!==route.route_digest||
    request.chain_id!==route.chain_id||request.topology_id!==route.topology_id||request.operating_mode!==route.operating_mode||
    payload.lab_profile_id!==route.lab_profile_id||payload.chamber_id!==route.chamber_id||payload.operating_mode!==route.operating_mode||
    topology.id!==route.topology_id||topology.scope_source!=='selected_route'||topology.selected_chain_id!==route.chain_id||
    topology.selected_route_digest!==route.route_digest)return undefined
  return {...route,configuration_digest:scope.digest}
}
export function routeForAdoption(scope:RouteScope,record:FixedRouteRecord|undefined,singleRoute:RouteSelection|undefined):RouteSelection|undefined {
  if(!record?.batch_context&&!record?.result?.states?.batch_job_id)return routeMatchesSaved(scope,singleRoute)?singleRoute:undefined
  if(!batchChildReady(record)||!record?.result)return undefined
  const raw=record.result.configuration.snapshot
  // 历史configuration是不透明JSON；缺损snapshot保持未知，不从当前配置补齐，也不让显示读取抛错。
  if(!raw||typeof raw!=='object'||Array.isArray(raw))return undefined
  if(!('configuration_complete' in raw)||raw.configuration_complete!==true||!('digest' in raw)||typeof raw.digest!=='string'||!('payload' in raw))return undefined
  const payload=raw.payload
  if(!payload||typeof payload!=='object'||Array.isArray(payload)||!('topology' in payload)||!payload.topology||typeof payload.topology!=='object'||Array.isArray(payload.topology))return undefined
  const frozen=runningRouteIdentity(record),snapshot=raw as BatchPlan['items'][number]['configuration_scope']
  const selected=frozen&&snapshot?batchItemRoute({route_selection:frozen,configuration_scope:snapshot,request:record.result.request}):undefined
  return routeMatchesSaved(scope,selected)?selected:undefined
}
export function buildBatchRequest(scope:RouteScope,paths:RouteSelection[],ids:string[],frequencies:number[],references:BatchReferenceFields[],fields:Pick<RouteFields,'power'|'samples'|'fixed'|'safe'>,mockInputs?:BatchMockInput[],modelMock=false):BatchPlanRequest {
  if(modelMock&&mockInputs)throw new Error('模型模拟与CSV样本不能同时选择')
  if(scope.mode!=='mimo_ota'||!ids.length||new Set(ids).size!==ids.length||!frequencies.length||
    new Set(frequencies).size!==frequencies.length||frequencies.some(f=>!Number.isFinite(f)||f<=0))throw new Error('请选择已保存的MIMO完整路径及不重复的正频点。')
  const rows=ids.flatMap(id=>frequencies.map(frequency=>{
    const route=paths.find(p=>p.chain_id===id),reference=references.find(r=>r.chainId===id&&r.frequency===frequency)
    if(!route||!reference||!modelMock&&!mockInputs&&(!reference.cable.trim()||!reference.cableSource.trim()))throw new Error('每条路径、每个频点均须填写参考位置、接收线损与来源。')
    const input=mockInputs?.find(r=>r.chain_id===id&&r.frequency_mhz===frequency)
    const single=buildRouteAcquisitionRequest(scope,route,{...fields,frequency:String(frequency),antenna:reference.antenna,cable:reference.cable,cableSource:reference.cableSource},input,modelMock)
    return {chain_id:id,frequency_mhz:frequency,reference_antenna:single.reference_antenna,
      receive_cable_loss_db:single.receive_cable_loss_db!,receive_cable_source:single.receive_cable_source!}
  }))
  if(mockInputs&&(mockInputs.length!==ids.length*frequencies.length||new Set(mockInputs.map(r=>JSON.stringify([r.chain_id,r.frequency_mhz]))).size!==mockInputs.length||mockInputs.some(r=>!ids.includes(r.chain_id)||!frequencies.includes(r.frequency_mhz))))throw new Error('显式模拟矩阵须完整唯一')
  return {auto_virtual_steps:false,...(modelMock?{mock_model:'full_route_v1' as const}:{}),...(mockInputs?{mock_inputs:mockInputs}:{}),topology_id:scope.topologyId,operating_mode:'mimo_ota',chain_ids:[...ids],frequencies_mhz:[...frequencies],references:rows,
    requested_power_dbm:Number(fields.power),sample_count:Number(fields.samples),fixed_route_confirmed:true,safety_confirmed:true}
}

export function batchStartRequest(scope:RouteScope,request:BatchPlanRequest,plan:BatchPlan):BatchPlanRequest {
  if(scope.dirty||scope.mode!=='mimo_ota'||plan.lab_profile_id!==scope.labId||plan.topology_id!==scope.topologyId||
    plan.operating_mode!==scope.mode||!plan.preview_digest)throw new Error('请保存当前图并重新预览。')
  const sent=request.switch_wiring_confirmation,echo=plan.switch_wiring_confirmation
  // JSON键序与服务器ISO补零不是声明差异；微秒非零仍保留，避免Date毫秒截断洗掉真实差异。
  const subMillisecond=(value:string)=>value.match(/\.(\d+)(?:Z|[+-]\d{2}:\d{2})$/)?.[1].slice(3).replace(/0+$/,'')??''
  const sameTime=Boolean(sent&&echo&&Number.isFinite(Date.parse(sent.confirmed_at))&&Date.parse(sent.confirmed_at)===Date.parse(echo.confirmed_at)&&
    subMillisecond(sent.confirmed_at)===subMillisecond(echo.confirmed_at))
  if(plan.switch_scope_digest&&(!sent||!echo||sent.switch_scope_digest!==plan.switch_scope_digest||echo.switch_scope_digest!==plan.switch_scope_digest||
    sent.operator!==echo.operator||sent.note!==echo.note||!sameTime))
    throw new Error('须先核对具体开关绑定及映射，提交接线声明后重新预览；旧摘要不能启动。')
  return {...request,preview_digest:plan.preview_digest}
}

export type BatchStartAttempt={request:BatchPlanRequest;key:string}
export function batchStartAttempt(previous:BatchStartAttempt|null,request:BatchPlanRequest,key:string):BatchStartAttempt {
  if(previous&&JSON.stringify(previous.request)!==JSON.stringify(request))throw new Error('先核对未知启动回执；不能改请求另起一次单音。')
  return previous??{request:structuredClone(request),key}
}
export function batchStartRejected(status:number|undefined,code?:unknown) {
  return status===400||status===422||(status===409&&code==='batch_not_started_busy')
}
export function batchRejectionCanRelease(status:number|undefined,history:BatchJobRecord[]|undefined,key:string,records:FixedRouteRecord[]=[],code?:unknown) {
  return batchStartRejected(status,code)&&Array.isArray(history)&&
    !history.some(row=>row.idempotency_key===key)&&!findUnsettledBatch(history,records)
}
export function changedChildIds(before:BatchJobRecord|undefined,after:BatchJobRecord):string[] {
  const unchanged=before&&before.lab_id===after.lab_id&&before.job_id===after.job_id&&
    before.lease_id===after.lease_id&&before.finalization_committed===after.finalization_committed&&
    before.finalization_id===after.finalization_id
  const prior=new Map((unchanged?before.items:[]).map(item=>[item.item_id,item]))
  return after.items.flatMap(item=>{
    const old=prior.get(item.item_id)
    return item.run_id&&(old?.run_id!==item.run_id||old.status!==item.status)?[item.run_id]:[]
  })
}

export function afterContinue(current:{item:string;id:string}|null,sent:Pick<BatchContinueRequest,'item_id'|'transition_id'>) {
  return current?.item===sent.item_id&&current.id===sent.transition_id?null:current
}

export function batchReviewTarget(chosen:string|null,jobId:string,follow:boolean) {
  return chosen??(follow?jobId:null)
}

export function batchCableDisplay(manual:BatchReferenceFields,simulated:boolean,preview:BatchPlanRequest|null) {
  if(!simulated)return {cable:manual.cable,cableSource:manual.cableSource}
  const row=preview?.references.find(r=>r.chain_id===manual.chainId&&r.frequency_mhz===manual.frequency)
  return {cable:String(row?.receive_cable_loss_db??''),cableSource:row?.receive_cable_source??''}
}

function simulationSourceMatches(item:BatchJobRecord['items'][number],record:FixedRouteRecord) {
  const result=record.result
  const binding=result?.configuration?.binding as {execution_mode?:unknown;runtime_driver?:{simulated?:unknown}}|undefined
  const analyzer=result?.configuration?.analyzer_binding as {driver_mode?:unknown}|undefined
  const source=item.request.mock_model?'model_synthetic':item.request.mock_input?'operator_supplied_synthetic':null
  return item.status==='simulated'&&result?.status==='simulated'&&record.status==='simulated'&&result.formal_eligible===false&&
    (result.simulation_input_source??null)===source&&result.cleanup_confirmed==null&&
    binding?.execution_mode==='simulated'&&binding.runtime_driver?.simulated===true&&
    (analyzer?.driver_mode==='mock'||analyzer?.driver_mode==='auto')&&result.states?.f64_control_released===null&&
    !result.error&&!item.error&&result.exchanges?.length&&result.exchanges.every(e=>e.simulated===true&&!e.error)&&
    // 进度不带最新回执，数量与开关身份由子项接口按冻结步骤核对；已知冲突也不能放行。
    (item.switch_receipts??[]).every(r=>r.simulated===true&&r.kind==='command_preview'&&r.command&&!r.error&&
      r.job_id===result.states?.batch_job_id&&r.item_id===item.item_id)
}

function simulationVerified(item:BatchJobRecord['items'][number],record:FixedRouteRecord) {
  const states=record.result?.states
  return simulationSourceMatches(item,record)&&states?.measurement_provenance==='simulated'&&states.simulated_cleanup_confirmed===true
}

export function batchTableDisplay(item:BatchJobRecord['items'][number],record:FixedRouteRecord,childrenVerified:boolean) {
  const shown=fixedRouteDisplay(record)
  if(!childrenVerified||!shown.mock||!simulationVerified(item,record))return shown
  const label=(value:number|null,missing:string)=>value===null?missing:`${value.toFixed(4)} dB · 模拟（非实测）`
  return {...shown,loss:label(shown.mock.netLoss,shown.loss),repeatability:label(shown.mock.std,shown.repeatability)}
}

export function batchChildrenVerified(job:BatchJobRecord,records:FixedRouteRecord[]) {
  const started=job.items.filter(item=>item.run_id)
  if(started.length!==records.length||new Set(started.map(i=>i.run_id)).size!==started.length||
    new Set(job.items.map(i=>i.item_id)).size!==job.items.length)return false
  return started.every(item=>{
    const child=records.find(r=>r.run_id===item.run_id),result=child?.result,states=result?.states
    return child?.lab_profile_id===job.lab_id&&result?.lab_profile_id===job.lab_id&&result.run_id===item.run_id&&!!result.request&&
      result.request.chain_id===item.request.chain_id&&result.request.frequency_mhz===item.request.frequency_mhz&&
      result.request.configuration_digest===item.request.configuration_digest&&result.request.route_digest===item.request.route_digest&&
      states?.batch_job_id===job.job_id&&states.batch_item_id===item.item_id&&job.lease_id&&states.lease_id===job.lease_id&&
      (!job.finalization_committed||Boolean(job.finalization_id&&states.batch_finalization_id===job.finalization_id))
  })
}

export function batchCanRelease(job:BatchJobRecord|undefined,records:FixedRouteRecord[]=[]) {
  if(!job||job.persistence_failed||job.cancel_requested&&job.status!=='cancelled')return false
  if(job.items.some(i=>i.status==='simulated'||i.request.mock_input||i.request.mock_model))return batchPureSimulationEnded(job,records)
  if(job.items.some(i=>['running','measuring','interrupted','incomplete','cleanup_unconfirmed'].includes(i.status)||i.status==='completed'&&!i.run_id))return false
  return Boolean(['completed','failed','cancelled'].includes(job.status)&&job.finalization_committed===true&&
    job.finalization_id&&job.f64_control_released===true&&job.all_started_cleanup_confirmed===true&&
    batchChildrenVerified(job,records)&&records.every(r=>r.status!=='simulated'&&r.status!=='running'&&
      r.result?.cleanup_confirmed===true&&r.batch_context?.finalized===true&&batchChildReady(r)))
}
export function batchPureSimulationEnded(job:BatchJobRecord|undefined,records:FixedRouteRecord[]=[]) {
  // 仅结束纯模拟软件锁；不补写真实控制释放，不授予采用资格。
  return allSimulatedItemsMatch(job,records,simulationVerified)
}
function allSimulatedItemsMatch(job:BatchJobRecord|undefined,records:FixedRouteRecord[],matches:typeof simulationVerified) {
  return Boolean(job&&job.status==='completed'&&!job.cancel_requested&&!job.persistence_failed&&
    job.f64_control_released===null&&job.finalization_committed===true&&job.finalization_id&&job.lease_id&&
    job.items.length>0&&batchChildrenVerified(job,records)&&job.items.every(item=>item.run_id&&
      records.some(record=>record.run_id===item.run_id&&matches(item,record))))
}
/** 只供历史恢复和说明；不用于运行中的继续、单音清理、数值展示或正式采用。 */
export function legacyPreviewEnded(job:BatchJobRecord,records:FixedRouteRecord[]) {
  return job.all_started_cleanup_confirmed===false&&allSimulatedItemsMatch(job,records,(item,record)=>{
    const context=record.batch_context,states=record.result?.states
    return context?.legacy_preview_only===true&&context.active===false&&context.finalized===false&&
      context.job_id===job.job_id&&context.lease_id===job.lease_id&&context.finalization_id===job.finalization_id&&
      !!item.request.mock_input&&!item.request.mock_model&&!!states&&
      !('measurement_provenance' in states)&&!('simulated_cleanup_confirmed' in states)&&simulationSourceMatches(item,record)
  })
}
export function damagedBatchSummary(row:BatchJobRecord|undefined) {
  return row?.status==='incomplete'&&!row.items.length&&!row.plan&&!row.preview_digest&&!row.idempotency_key
}
export function findUnsettledBatch(history:BatchJobRecord[]|undefined,records:FixedRouteRecord[]=[]) {
  // 仅在恢复历史时额外识别已结束的旧预览。它不能证明停发，也不允许继续执行。
  return history?.find(row=>{
    const children=records.filter(r=>r.result?.states?.batch_job_id===row.job_id)
    return !batchCanRelease(row,children)&&!legacyPreviewEnded(row,children)
  })
}
export function batchCounts(job:BatchJobRecord) {
  return {total:job.items.length,completed:job.items.filter(i=>i.status==='completed').length,
    simulated:job.items.filter(i=>i.status==='simulated').length,failed:job.items.filter(i=>i.status==='failed').length}
}
export function batchToneState(job:BatchJobRecord,records:FixedRouteRecord[]):'confirmed'|'simulated'|'unknown' {
  // failed/cancelled可发生在启动前；其余已执行状态缺身份不能按“从未启动”跳过。
  if(job.items.some(i=>['completed','simulated','measuring','running','cleanup_unconfirmed','interrupted','incomplete'].includes(i.status)&&!i.run_id))return 'unknown'
  const started=job.items.filter(i=>i.run_id)
  if(!started.length&&job.items.length&&job.items.every(i=>i.request.mock_input||i.request.mock_model))return 'simulated'
  if(started.some(i=>!records.some(r=>r.run_id===i.run_id)))return 'unknown'
  const children=started.map(i=>records.find(r=>r.run_id===i.run_id)!)
  if(started.some(i=>i.request.mock_model||i.request.mock_input||i.status==='simulated')||
    children.some(r=>r.status==='simulated'||r.result?.status==='simulated'||r.result?.states?.measurement_provenance==='simulated')){
    return batchChildrenVerified(job,records)&&started.every((item,i)=>simulationVerified(item,children[i]))?'simulated':'unknown'
  }
  if(children.some(r=>r.status==='running'||r.result?.status==='running'))return 'unknown'
  return children.every(r=>r.result?.cleanup_confirmed===true)?'confirmed':'unknown'
}
export function buildBatchContinue(job:BatchJobRecord,records:FixedRouteRecord[],itemId:string,transitionId:string,reference:string,confirmed:boolean):BatchContinueRequest {
  const item=job.items[job.current_index??-1]
  if(!['waiting_manual','paused_failure'].includes(job.status)||!item||item.item_id!==itemId||!transitionId||job.transition_id!==transitionId||
    reference.trim()!==item.request.reference_antenna||!confirmed||batchToneState(job,records)==='unknown')
    throw new Error('请重新读取当前人工步骤；仅确认当前项/transition，单音清理未知禁止换线或继续。')
  return {item_id:itemId,transition_id:transitionId,reference_antenna:reference.trim(),manual_confirmed:true,skip_failed:job.status==='paused_failure'}
}
export function batchChildReady(record:FixedRouteRecord|undefined) {
  if(!record)return false
  const context=record.batch_context,states=record.result?.states
  if(!context)return !states?.batch_job_id
  return context.active===false&&context.finalized===true&&Boolean(context.job_id&&context.lease_id&&context.finalization_id)
}
export function routeCanvasConnections(graph:SwitchTopology,mode:string,route:RouteSelection|null) {
  const normal=getDraftModeConnectionIds(graph,mode)
  return route&&route.operating_mode===mode&&routeGraphMatchesSaved(graph,route)?
    [...new Set([...normal,...route.calibration_connection_ids])]:normal
}
export function probePathDeclaration(graph:SwitchTopology,probeId:string,ids:string[],mappings:{node_id:string;path_name:string}[]) {
  const edges=ids.map(id=>graph.connections.find(e=>e.id===id))
  if(!ids.length||new Set(ids).size!==ids.length||edges.some(e=>!e||!e.source_pin?.trim()||!e.target_pin?.trim()))
    throw new Error('显式路径须选择不重复的有序连线，并保存每端实际端口。')
  const known=edges as SwitchTopology['connections']
  const nodes=[known[0].source,...known.map(e=>e.target)]
  const root=graph.nodes.find(n=>n.id===nodes[0])
  const switches=nodes.filter(id=>graph.nodes.some(n=>n.id===id&&n.type==='switch_slot'))
  if(!['ce_port','channel_emulator'].includes(root?.type??'')||nodes.at(-1)!==probeId||
    known.some((e,index)=>index>0&&e.source!==known[index-1].target)||new Set(nodes).size!==nodes.length||
    mappings.length!==switches.length||new Set(mappings.map(m=>m.node_id)).size!==switches.length||
    mappings.some(m=>!switches.includes(m.node_id)||!m.path_name.trim()))throw new Error('路径须按CE→探头连续顺序，逐开关填写已保存映射名；最终资格仍由服务器核验。')
  return {connection_ids:[...ids],switch_mappings:mappings.map(m=>({node_id:m.node_id,path_name:m.path_name.trim()}))}
}
