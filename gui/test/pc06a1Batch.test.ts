import test from 'node:test'
import assert from 'node:assert/strict'
import * as state from '../src/features/TopologyEditor/routeCalibrationState.ts'
import MockAdapter from 'axios-mock-adapter'
import client from '../src/api/client.ts'
import { updateInstrumentCategory } from '../src/api/service.ts'
import { withoutSynthesizedConnectionParams } from '../src/features/Equipment/invalidStoredFields.ts'
import { fetchRouteCalibrationPaths } from '../src/api/labProfileService.ts'

const route=(id:string)=>({lab_profile_id:'lab',topology_id:'topo',operating_mode:'mimo_ota',chain_id:id,
  ce_port:'B1.1',probe_id:0,polarization:'V',route_digest:'a'.repeat(64),configuration_digest:'b'.repeat(64),
  node_ids:['ce',id],connection_ids:[id],nodes:[{id:'ce',type:'ce_port',label:'B1.1',params:{}},{id,type:'probe',params:{}}],
  connections:[{id,source:'ce',target:id,source_pin:'out',target_pin:'in'}],calibration_nodes:[],calibration_node_ids:[],calibration_connections:[],calibration_connection_ids:[]})
const paths=[route('p1'),route('p2')]
const scope={labId:'lab',topologyId:'topo',mode:'mimo_ota',dirty:false,graph:{nodes:[paths[0].nodes[0],paths[0].nodes[1],paths[1].nodes[1]],
  connections:paths.flatMap(p=>p.connections),operating_modes:[{id:'mimo_ota',active_connections:['p1','p2']}]}}
const fields={power:'-30',samples:'3',fixed:true,safe:true}
const references=['p1','p2'].flatMap(chainId=>[100,200].map(frequency=>({chainId,frequency,antenna:`中心-${chainId}`,cable:'2',cableSource:'接收线记录'})))
const request=()=>state.buildBatchRequest(scope as never,paths as never,['p1','p2'],[100,200],references,fields)
const item={item_id:'i1',status:'completed',run_id:'r1',request:{reference_antenna:'中心-p1'}}
const job=(patch={})=>({job_id:'job',lab_id:'lab',status:'waiting_manual',current_index:0,transition_id:'t1',
  lease_id:'lease',finalization_committed:false,f64_control_released:null,items:[item],...patch}) as never
const child=(patch={})=>({run_id:'r1',status:'completed',result:{status:'completed',cleanup_confirmed:true,states:{batch_job_id:'job'}},
  batch_context:{job_id:'job',active:true,finalized:false},...patch}) as never
const verified=(batch:string,simulation=false)=>child({lab_profile_id:'lab',status:simulation?'simulated':'completed',
  batch_context:{active:false,finalized:!simulation,job_id:batch,lease_id:'lease',finalization_id:'final'},
  result:{run_id:'r1',lab_profile_id:'lab',status:simulation?'simulated':'completed',request:item.request,
    formal_eligible:false,cleanup_confirmed:simulation?null:true,exchanges:[{simulated:simulation}],
    configuration:{analyzer_binding:{driver_mode:simulation?'auto':'real'},binding:{execution_mode:simulation?'simulated':'real',runtime_driver:{simulated:simulation}}},
    states:{batch_job_id:batch,batch_item_id:'i1',lease_id:'lease',batch_finalization_id:'final',
      f64_control_released:simulation?null:true,
      measurement_provenance:simulation?'simulated':'real',simulated_cleanup_confirmed:simulation}}})

test('同一批只补读变化项，最终提交后重读全部已启动项，不能沿用其它批的结果',()=>{
  const before=job(),after=job({items:[item,{...item,item_id:'i2',run_id:'only-new',status:'measuring'}]})
  assert.deepEqual(state.changedChildIds(before,after),['only-new'])
  assert.deepEqual(state.changedChildIds(after,after),[])
  assert.deepEqual(state.changedChildIds(after,job({job_id:'another'})),['r1'])
  assert.deepEqual(state.changedChildIds(before,job({finalization_committed:true,finalization_id:'final'})),['r1'])
  const incomplete=job({status:'completed',finalization_committed:true,finalization_id:'final',items:[{...item,status:'simulated'}]})
  assert.equal(state.batchPureSimulationEnded(incomplete,[]),false)
})
test('明确演练的损坏来源、未清理或重复子项不能解锁',()=>{
  const simulated={...item,status:'simulated',request:{mock_input:{},reference_antenna:'中心-p1'}}
  const final={status:'completed',finalization_committed:true,finalization_id:'final',persistence_failed:false,items:[simulated]}
  const states={batch_job_id:'job',batch_item_id:'i1',lease_id:'lease',batch_finalization_id:'final',
    measurement_provenance:'simulated',simulated_cleanup_confirmed:true,f64_control_released:null}
  const result={run_id:'r1',lab_profile_id:'lab',status:'simulated',states,simulation_input_source:'operator_supplied_synthetic',
    formal_eligible:false,request:simulated.request,exchanges:[{simulated:true}],configuration:{
      analyzer_binding:{driver_mode:'mock'},binding:{execution_mode:'simulated',runtime_driver:{simulated:true}}}}
  const record={lab_profile_id:'lab',run_id:'r1',status:'simulated',result}
  assert.equal(state.batchPureSimulationEnded(job(final),[record] as never),true)
  const display=(patch:object,checked=true)=>state.batchTableDisplay(simulated as never,
    {...record,result:{...result,net_loss_db:21,sample_std_db:0.0790569,...patch}} as never,checked)
  assert.equal(display({}).loss,'21.0000 dB · 模拟（非实测）')
  assert.equal(display({}).repeatability,'0.0791 dB · 模拟（非实测）')
  assert.equal(display({net_loss_db:null}).loss,'未计算')
  assert.equal(display({sample_std_db:null}).repeatability,'未知')
  assert.equal(display({},false).loss,'未计算')
  const waiting=job({...final,status:'waiting_manual',finalization_committed:false,finalization_id:null})
  assert.equal(state.batchToneState(waiting,[record] as never),'simulated')
  for(const patch of [{states:{...states,simulated_cleanup_confirmed:false}},{states:{...states,measurement_provenance:'unknown'}},
    {states:{...states,f64_control_released:false}},{states:{...states,f64_control_released:true}},
    {configuration:{...result.configuration,analyzer_binding:{driver_mode:'real'}}},
    {configuration:{...result.configuration,analyzer_binding:undefined}},
    {simulation_input_source:null},{formal_eligible:true},{configuration:{binding:{execution_mode:'real',runtime_driver:{simulated:true}}}},
    {exchanges:[{simulated:true},{simulated:false}]},{exchanges:[]},{cleanup_confirmed:true}]){
    assert.equal(state.batchPureSimulationEnded(job(final),[{...record,result:{...result,...patch}}] as never),false)
    assert.equal(state.batchToneState(waiting,[{...record,result:{...result,...patch}}] as never),'unknown')
    assert.equal(display(patch).loss,'未计算')
  }
  assert.equal(state.batchPureSimulationEnded(job({...final,items:[simulated,simulated]}),[record] as never),false)
})
test('出现实物写入、错项或出错的开关回执，不能解锁、继续或显示模拟数值',()=>{
  const childRecord=verified('job',true) as {result:{net_loss_db:number}}
  childRecord.result.net_loss_db=21
  const receipt={simulated:true,kind:'command_preview',command:'preview',job_id:'job',item_id:'i1'}
  for(const fault of [{simulated:false},{kind:'write'},{error:'失败'},{item_id:'other'},{job_id:'other'}]){
    const row={...item,status:'simulated',switch_receipts:[{...receipt,...fault}]}
    const final=job({items:[row],status:'completed',finalization_committed:true,finalization_id:'final'})
    const children=[childRecord] as never
    assert.equal(state.batchCanRelease(final,children),false)
    assert.equal(state.batchToneState(job({items:[row]}),children),'unknown')
    assert.equal(state.batchTableDisplay(row as never,childRecord as never,true).loss,'未计算')
  }
})
test('慢回执不撤销下一步；恢复已结束历史不跳页也不覆盖用户选中批号',()=>{
  const next={item:'n+1',id:'second'}
  assert.deepEqual(state.afterContinue(next,{item_id:'n',transition_id:'first'}),next)
  assert.equal(state.afterContinue(next,{item_id:'n+1',transition_id:'second'}),null)
  assert.equal(state.batchReviewTarget(null,'old',false),null)
  assert.equal(state.batchReviewTarget('chosen','old',false),'chosen')
  assert.equal(state.batchReviewTarget('chosen','active',true),'chosen')
  assert.equal(state.batchReviewTarget(null,'active',true),'active')
})
test('切换模拟时只读线损按本次预览频率取值，手工输入不回写',()=>{
  const manual={...references[0],cable:'5',cableSource:'手工'}
  const preview=request()
  assert.deepEqual(state.batchCableDisplay(manual,true,preview),{cable:'2',cableSource:'接收线记录'})
  assert.deepEqual(state.batchCableDisplay(manual,true,null),{cable:'',cableSource:''})
  assert.deepEqual(state.batchCableDisplay(manual,false,preview),{cable:'5',cableSource:'手工'})
})
test('模板沿用导入列，所有选中通路和频点各有完整编号，不填写模拟功率或线损',async()=>{
  const {mockCalibrationTemplate,parseMockCalibrationCsv}=await import('../src/features/TopologyEditor/mockCalibrationCsv.ts')
  const csv=mockCalibrationTemplate(['p1','p2'],[100,200],2)
  const lines=csv.split('\r\n')
  assert.equal(lines.length,9)
  assert.equal(lines[8],'p2,200,2,,,,,,')
  assert.throws(()=>parseMockCalibrationCsv(csv,{chainIds:['p1','p2'],frequenciesMhz:[100,200],sampleCount:2,referenceAntennas:{p1:'中心',p2:'中心'}}),/不能为空/)
})
test('多选保存路径及逐频点参考位置生成完整请求，不补造缺少的参考量',()=>{
  const body=request()
  assert.deepEqual(body.chain_ids,['p1','p2']);assert.deepEqual(body.frequencies_mhz,[100,200])
  assert.equal(body.references.length,4)
  assert.deepEqual(body.references[3],{chain_id:'p2',frequency_mhz:200,reference_antenna:'中心-p2',receive_cable_loss_db:2,receive_cable_source:'接收线记录'})
  assert.throws(()=>state.buildBatchRequest(scope as never,paths as never,['p1','p2'],[100,200],references.slice(1),fields))
  assert.throws(()=>state.buildBatchRequest({...scope,dirty:true} as never,paths as never,['p1'],[100],references,fields))
})
test('同请求未知回执重试保持UUID；变更请求不能复用未知尝试',()=>{
  const attempt=state.batchStartAttempt(null,request(),'uuid-one')
  assert.equal(state.batchStartAttempt(attempt,request(),'uuid-two').key,'uuid-one')
  assert.throws(()=>state.batchStartAttempt(attempt,{...request(),requested_power_dbm:-20},'uuid-two'))
})
test('开始只接受含接线声明重预览后的同一摘要，不拿旧摘要启动',()=>{
  const body=request(),plan={lab_profile_id:'lab',topology_id:'topo',operating_mode:'mimo_ota',preview_digest:'preview',switch_scope_digest:'switch',items:[]}
  assert.throws(()=>state.batchStartRequest(scope as never,body,plan as never))
  const confirmation={operator:'操作员自述',confirmed_at:'2026-10-25T01:00:00+08:00',note:'已核对',switch_scope_digest:'switch'}
  assert.throws(()=>state.batchStartRequest(scope as never,{...body,switch_wiring_confirmation:confirmation},plan as never))
  assert.equal(state.batchStartRequest(scope as never,{...body,switch_wiring_confirmation:confirmation},{...plan,switch_wiring_confirmation:confirmation} as never).preview_digest,'preview')
  assert.throws(()=>state.batchStartRequest({...scope,dirty:true} as never,body,{...plan,switch_scope_digest:null} as never))
})
test('活动批不会因空历史、单项完成、网络空值或未落盘提前解锁',()=>{
  for(const value of [undefined,job(),job({status:'completed'}),job({status:'completed',f64_control_released:true,finalization_committed:false})])
    assert.equal(state.batchCanRelease(value),false)
  const real=job({status:'completed',f64_control_released:true,finalization_committed:true,finalization_id:'final',all_started_cleanup_confirmed:true})
  assert.equal(state.batchCanRelease(real),false)
  assert.equal(state.batchCanRelease(real,[verified('job')]),true)
  assert.equal(state.batchCanRelease(job({status:'completed',f64_control_released:null,finalization_committed:true,finalization_id:'final',all_started_cleanup_confirmed:true})),false)
  assert.equal(state.batchCanRelease(job({status:'completed',f64_control_released:true,finalization_committed:true,finalization_id:'final',all_started_cleanup_confirmed:true,
    items:[{...item,run_id:null}]})),false)
  assert.equal(state.batchCanRelease(job({status:'completed',f64_control_released:true,finalization_committed:true,finalization_id:'final',
    all_started_cleanup_confirmed:false,items:[{...item,status:'simulated'}]})),false)
  const mixed=job({status:'completed',f64_control_released:true,finalization_committed:true,finalization_id:'final',all_started_cleanup_confirmed:false,
    items:[{...item,status:'simulated'},{...item,item_id:'i2',run_id:'r2'}]})
  assert.equal(state.batchCanRelease(mixed),false)
  assert.equal(state.batchCanRelease(mixed,[child({run_id:'r2'})]),false)
  assert.equal(state.batchCanRelease(mixed,[child({run_id:'r2',result:{cleanup_confirmed:null}})]),false)
})
test('人工继续必须匹配当前transition/项，cleanup未知不允许换线',()=>{
  const current=job({items:[{...item,status:'waiting_manual',run_id:null}]})
  assert.equal(state.buildBatchContinue(current,[],'i1','t1','中心-p1',true).transition_id,'t1')
  assert.throws(()=>state.buildBatchContinue(current,[],'i1','old-transition','中心-p1',true))
  assert.throws(()=>state.buildBatchContinue(job(),[child({result:{status:'completed',cleanup_confirmed:null}})],'i1','t1','中心-p1',true))
  assert.throws(()=>state.buildBatchContinue(current,[],'i1','t1','其他位置',true))
})
test('模拟等待能继续但绝不显示实物换线安全；未读到所有child也未知',()=>{
  assert.equal(state.batchToneState(job(),[]),'unknown')
  assert.equal(state.batchToneState(job(),[child()]),'confirmed')
  assert.equal(state.batchToneState(job(),[child({status:'simulated',result:{status:'simulated',cleanup_confirmed:false}})]),'unknown')
  assert.equal(state.batchToneState(job({items:[{...item,status:'simulated'}]}),[verified('job',true)]),'simulated')
})
test('批子项采用入口沿服务器资格且等待父终止、释放与最终提交，unknown不能洗白',()=>{
  assert.equal(state.batchChildReady(child()),false)
  assert.equal(state.batchChildReady(child({batch_context:{active:false,finalized:true,job_id:'job',lease_id:'lease',finalization_id:'final'}})),true)
  assert.equal(state.batchChildReady(child({batch_context:{active:false,finalized:false,job_id:'job'}})),false)
  assert.equal(state.batchChildReady(child({batch_context:undefined})),false)
  assert.equal(state.batchChildReady({run_id:'standalone',status:'completed',result:{configuration:{}}} as never),true)
})
test('清单进度逐项对应，不把首项完成显示整套成功',()=>{
  assert.deepEqual(state.batchCounts(job({items:[item,{...item,item_id:'i2',status:'waiting_manual',run_id:null}]})),{total:2,completed:1,simulated:0,failed:0})
})
test('原图正常模式同时显示所选参考段，其他模式不注入该参考段',()=>{
  const selected={...paths[0],calibration_node_ids:['air'],calibration_nodes:[{id:'air',type:'air_path',params:{}}],calibration_connection_ids:['ref'],
    calibration_connections:[{id:'ref',source:'p1',target:'air',source_pin:'out',target_pin:'in'}]}
  const graph={...scope.graph,nodes:[...scope.graph.nodes,...selected.calibration_nodes],connections:[...scope.graph.connections,...selected.calibration_connections],
    operating_modes:[...scope.graph.operating_modes,{id:'calibration',active_connections:['ref']}]}
  assert.deepEqual(state.routeCanvasConnections(graph as never,'mimo_ota',selected as never),['p1','p2','ref'])
  assert.deepEqual(state.routeCanvasConnections(graph as never,'other',selected as never),[])
})
test('显式路径按操作员选取顺序保存，精确映射节点名，不由标签推算端口',()=>{
  const graph={nodes:[{id:'ce',type:'ce_port'},{id:'sw',type:'switch_slot'},{id:'pv',type:'probe'}],connections:[
    {id:'a',source:'ce',target:'sw',source_pin:'out',target_pin:'actual-in'},
    {id:'b',source:'sw',target:'pv',source_pin:'actual-out',target_pin:'in'}]}
  assert.deepEqual(state.probePathDeclaration(graph as never,'pv',['a','b'],[{node_id:'sw',path_name:'现场映射'}]),
    {connection_ids:['a','b'],switch_mappings:[{node_id:'sw',path_name:'现场映射'}]})
  assert.throws(()=>state.probePathDeclaration(graph as never,'pv',['b','a'],[{node_id:'sw',path_name:'现场映射'}]))
  assert.throws(()=>state.probePathDeclaration(graph as never,'pv',['a','b'],[]))
})
test('确定的请求校验拒绝可修正输入，空历史本身及网络未知不可释放开始锁',()=>{
  assert.equal(state.batchRejectionCanRelease(409,[],'key',[],'batch_not_started_busy'),true)
  assert.equal(state.batchRejectionCanRelease(409,[],'key'),false)
  assert.equal(state.batchRejectionCanRelease(409,[],'key',[],'checking'),false)
  assert.equal(state.batchRejectionCanRelease(500,[],'key',[],'batch_not_started_busy'),false)
  assert.equal(state.batchRejectionCanRelease(409,[job()],'key',[],'batch_not_started_busy'),false)
  assert.equal(state.batchRejectionCanRelease(422,[],'key'),true)
  assert.equal(state.batchRejectionCanRelease(undefined,[],'key'),false)
  assert.equal(state.batchRejectionCanRelease(500,[],'key'),false)
  assert.equal(state.batchRejectionCanRelease(422,undefined,'key'),false)
  assert.equal(state.batchRejectionCanRelease(422,[job()],'key'),false)
  assert.equal(state.batchRejectionCanRelease(422,[job({status:'completed',idempotency_key:'key'})],'key'),false)
})
test('既有仪器JSON保存链序列化保留操作员端口配对，不删掉映射扩展字段（既有行为刻画）',async()=>{
  const adapter=new MockAdapter(client)
  try{
    const parsed=JSON.parse('{"port_maps":{"route-v":{"switch_id":"1:INT_RELAY_A","relay_type":"sp6t","input_port":0,"output_port":2,"topology_input_pin":"physical-in","topology_output_pin":"physical-out","note":"现场声明"}}}')
    const connection=withoutSynthesizedConnectionParams({connection_params:parsed},{},'operator')
    let wire:unknown
    adapter.onPut('/instruments/rfSwitch').reply(config=>{wire=JSON.parse(config.data);return [200,{key:'rfSwitch'}]})
    await updateInstrumentCategory('rfSwitch',{connection})
    assert.deepEqual(wire,{connection:{connection_params:{port_maps:{'route-v':{switch_id:'1:INT_RELAY_A',relay_type:'sp6t',input_port:0,output_port:2,
      topology_input_pin:'physical-in',topology_output_pin:'physical-out',note:'现场声明'}}}}})
  }finally{adapter.restore()}
})
test('无身份的损坏摘要不能降级到完整记录自动解锁；保留有身份的活动批恢复',()=>{
  const damaged=job({status:'incomplete',items:[],finalization_committed:false})
  assert.equal(state.damagedBatchSummary(damaged),true)
  assert.equal(state.batchCanRelease(damaged),false)
  assert.equal(state.damagedBatchSummary(job({status:'incomplete',preview_digest:'digest',idempotency_key:'key'})),false)
  assert.equal(state.damagedBatchSummary(job({status:'running',items:[]})),false)
  assert.equal(state.damagedBatchSummary(undefined),false)
})
test('新页面恢复服务器未安全结束批，不只恢复运行三态，也不锁已安全真实或模拟历史',()=>{
  const safe=job({job_id:'safe',status:'completed',f64_control_released:true,finalization_committed:true,finalization_id:'final',all_started_cleanup_confirmed:true})
  const simulated=job({job_id:'safe-simulated',status:'completed',f64_control_released:null,finalization_committed:true,finalization_id:'final',
    all_started_cleanup_confirmed:false,items:[{...item,status:'simulated'}]})
  const verifiedChildren=[verified('safe'),verified('safe-simulated',true)]
  assert.equal(state.findUnsettledBatch([]),undefined)
  assert.equal(state.findUnsettledBatch([safe,simulated],verifiedChildren),undefined)
  for(const status of ['running','waiting_manual','paused_failure','interrupted','cleanup_unconfirmed','incomplete','completed','failed','cancelled']){
    const unsafe=job({job_id:`unsafe-${status}`,status,finalization_committed:false,f64_control_released:null})
    assert.equal(state.findUnsettledBatch([safe,simulated,unsafe],verifiedChildren)?.job_id,`unsafe-${status}`)
    assert.equal(state.batchRejectionCanRelease(422,[safe,unsafe],'new-key'),false)
  }
  assert.equal(state.findUnsettledBatch([job({status:'completed',finalization_committed:true,finalization_id:'final',f64_control_released:null})])?.job_id,'job')
  const mixed=job({status:'completed',f64_control_released:true,finalization_committed:true,finalization_id:'final',all_started_cleanup_confirmed:false,
    items:[{...item,status:'simulated'},{...item,item_id:'i2',run_id:'r2'}]})
  assert.equal(state.findUnsettledBatch([mixed])?.job_id,'job')
  assert.equal(state.findUnsettledBatch([mixed],[child({run_id:'r2'})])?.job_id,'job')
})
test('人工等待不得把completed等缺run身份的已启动项过滤成空；合法首次人工步骤仍可确认',()=>{
  const waiting={...item,item_id:'next',status:'waiting_manual',run_id:null}
  const first=job({items:[waiting]})
  assert.equal(state.batchToneState(first,[]),'confirmed')
  assert.equal(state.buildBatchContinue(first,[],'next','t1','中心-p1',true).item_id,'next')
  for(const status of ['completed','simulated','measuring','running','cleanup_unconfirmed','interrupted','incomplete']){
    const corrupt=job({current_index:1,items:[{...item,status,run_id:null},waiting]})
    assert.equal(state.batchToneState(corrupt,[]),'unknown',status)
    assert.throws(()=>state.buildBatchContinue(corrupt,[],'next','t1','中心-p1',true),status)
  }
})
test('服务器声明字段排序及等价时区/尾零不拒绝开始，实际内容/摘要/时刻差异仍拒绝',()=>{
  const confirmation={operator:'现场操作员',confirmed_at:'2026-10-25T01:00:00.490Z',note:'已核对具体接线',switch_scope_digest:'scope'}
  const body={...request(),switch_wiring_confirmation:confirmation}
  const echoed={switch_scope_digest:'scope',note:'已核对具体接线',confirmed_at:'2026-10-25T09:00:00.490000+08:00',operator:'现场操作员'}
  const plan={lab_profile_id:'lab',topology_id:'topo',operating_mode:'mimo_ota',preview_digest:'new-preview',switch_scope_digest:'scope',switch_wiring_confirmation:echoed}
  assert.equal(state.batchStartRequest(scope as never,body,plan as never).preview_digest,'new-preview')
  for(const changed of [{operator:'其他人'},{note:'不同接线说明'},{switch_scope_digest:'other'},
    {confirmed_at:'2026-10-25T01:00:00.491Z'},{confirmed_at:'2026-10-25T01:00:00.490001Z'},{confirmed_at:'invalid'}]){
    assert.throws(()=>state.batchStartRequest(scope as never,body,{...plan,switch_wiring_confirmation:{...echoed,...changed}} as never))
  }
})
test('仅整批已核实的旧版预览可退出历史核对，不代表清理、采用或允许继续',()=>{
  const req={...item.request,mock_input:{samples:[]}}
  const oldItem={...item,status:'simulated',request:req}
  const old=job({status:'completed',finalization_committed:true,finalization_id:'final',all_started_cleanup_confirmed:false,items:[oldItem]})
  const row:any=verified('job',true)
  row.batch_context.legacy_preview_only=true
  row.result.request=req
  row.result.simulation_input_source='operator_supplied_synthetic'
  delete row.result.states.measurement_provenance
  delete row.result.states.simulated_cleanup_confirmed
  assert.equal(state.findUnsettledBatch([old],[row]),undefined)
  assert.equal(state.batchCanRelease(old,[row]),false)
  assert.equal(state.batchToneState(old,[row]),'unknown')
  assert.equal(state.batchChildReady(row),false)
  for(const patch of [{legacy_preview_only:false},{active:true},{job_id:'other'}]){
    assert.equal(state.findUnsettledBatch([old],[{...row,batch_context:{...row.batch_context,...patch}}]),old)
  }
  assert.equal(state.findUnsettledBatch([job({...old,status:'interrupted'})],[row])?.job_id,'job')
  const second:any=verified('job',true)
  second.run_id=second.result.run_id='r2'
  second.result.states.batch_item_id='i2'
  const mixed=job({...old,items:[oldItem,{...item,item_id:'i2',run_id:'r2',status:'simulated'}]})
  assert.equal(state.findUnsettledBatch([mixed],[row,second]),mixed)
})
test('真实lease的null不伪造释放：仅完整服务器纯模拟来源与父子最终身份可结束软件锁',()=>{
  const simulated=job({status:'completed',f64_control_released:null,finalization_committed:true,finalization_id:'final',all_started_cleanup_confirmed:false,
    items:[{...item,status:'simulated'}]})
  const recorded=verified('job',true)
  assert.equal(state.batchCanRelease(simulated,[recorded]),true)
  assert.equal(state.batchPureSimulationEnded(simulated,[recorded]),true)
  assert.equal((simulated as any).f64_control_released,null)
  assert.equal(state.batchChildReady(recorded),false)
  assert.equal(state.batchCanRelease(simulated,[]),false)
  assert.equal(state.batchCanRelease(job({...simulated,f64_control_released:false}),[recorded]),false)
  assert.equal(state.batchCanRelease(job({...simulated,f64_control_released:undefined}),[recorded]),false)
  for(const patch of [{status:'completed'},{result:{...recorded.result,configuration:{binding:{execution_mode:'real',runtime_driver:{simulated:false}}}}},
    {result:{...recorded.result,states:{...recorded.result!.states,batch_finalization_id:'old'}}},
    {result:{...recorded.result,configuration:{}}}])assert.equal(state.batchCanRelease(simulated,[{...recorded,...patch}] as never),false)
  assert.equal(state.batchCanRelease(job({...simulated,finalization_committed:false}),[recorded]),false)
  assert.equal(state.batchCanRelease(job({...simulated,items:[]}),[]),false)
  assert.equal(state.batchCanRelease(job({...simulated,items:[{...item,status:'simulated'}, {...item,item_id:'i2',run_id:'real',status:'completed'}]}),[recorded]),false)
})
test('批清单按item权威scope显示路径：route配置摘要可为null，但端口或scope/请求身份分叉仍拒绝',()=>{
  const selected={...paths[0],chamber_id:'chamber',configuration_digest:null}
  const batchItem={route_selection:selected,request:{chain_id:'p1',topology_id:'topo',operating_mode:'mimo_ota',route_digest:'a'.repeat(64),configuration_digest:'c'.repeat(64)},
    configuration_scope:{digest:'c'.repeat(64),configuration_complete:true,payload:{lab_profile_id:'lab',chamber_id:'chamber',operating_mode:'mimo_ota',
      topology:{id:'topo',scope_source:'selected_route',selected_chain_id:'p1',selected_route_digest:'a'.repeat(64)}}}}
  const route=state.batchItemRoute(batchItem as never)
  assert.equal(route?.configuration_digest,'c'.repeat(64))
  assert.equal(state.routeMatchesSaved(scope as never,route),true)
  assert.equal(selected.configuration_digest,null)
  assert.equal(state.routeMatchesSaved({...scope,dirty:true} as never,route),false)
  const changedGraph=structuredClone(scope.graph);changedGraph.connections[0].target_pin='changed-port'
  assert.equal(state.routeMatchesSaved({...scope,graph:changedGraph} as never,route),false)
  for(const requestPatch of [{configuration_digest:'d'.repeat(64)},{route_digest:'d'.repeat(64)},{chain_id:'p2'},{operating_mode:'other'},{topology_id:'other'}])
    assert.equal(state.batchItemRoute({...batchItem,request:{...batchItem.request,...requestPatch}} as never),undefined)
  assert.equal(state.batchItemRoute({...batchItem,route_selection:{...selected,configuration_digest:'d'.repeat(64)}} as never),undefined)
  assert.equal(state.batchItemRoute({...batchItem,configuration_scope:{...batchItem.configuration_scope,configuration_complete:false}} as never),undefined)
  assert.equal(state.batchItemRoute({...batchItem,configuration_scope:{...batchItem.configuration_scope,payload:{...batchItem.configuration_scope.payload,lab_profile_id:'other'}}} as never),undefined)
  assert.equal(state.batchItemRoute({...batchItem,configuration_scope:{...batchItem.configuration_scope,payload:{...batchItem.configuration_scope.payload,
    topology:{...batchItem.configuration_scope.payload.topology,selected_route_digest:'d'.repeat(64)}}}} as never),undefined)
})
test('批候选显式取服务器逐项来源，正式集合请求仍不带放宽参数',async()=>{
  const adapter=new MockAdapter(client),seen:unknown[]=[]
  try{
    adapter.onGet('/lab-profiles/lab/route-calibration-paths').reply(config=>{
      seen.push(config.params);return [200,paths]
    })
    await fetchRouteCalibrationPaths('lab','topo','mimo_ota','individual')
    await fetchRouteCalibrationPaths('lab','topo','mimo_ota')
    assert.deepEqual(seen,[{topology_id:'topo',operating_mode:'mimo_ota',selection_scope:'individual'},{topology_id:'topo',operating_mode:'mimo_ota'}])
  }finally{adapter.restore()}
})
test('正式集合无候选时批child仍以冻结保存路径进入原采用门，未释放/模拟/dirty/身份不符仍拒绝',()=>{
  const route={...paths[0],chamber_id:'chamber',configuration_digest:null}
  const snapshot={digest:'c'.repeat(64),configuration_complete:true,payload:{lab_profile_id:'lab',chamber_id:'chamber',operating_mode:'mimo_ota',
    topology:{id:'topo',scope_source:'selected_route',selected_chain_id:'p1',selected_route_digest:'a'.repeat(64)}}}
  const record=child({result:{version:2,request:{chain_id:'p1',topology_id:'topo',operating_mode:'mimo_ota',route_digest:'a'.repeat(64),configuration_digest:'c'.repeat(64)},
    configuration:{route_selection:route,snapshot}},batch_context:{job_id:'job',active:false,finalized:true,lease_id:'lease',finalization_id:'final'}})
  const preview={selection:route,acquisition_run_id:'r1',expected_current_application_id:null,eligibility:{eligible_for_adoption:true,measurement_provenance:'real'}} as never
  const frozen=state.routeForAdoption(scope as never,record,undefined)
  assert.equal(frozen?.chain_id,'p1');assert.equal(state.canAdoptRoute(scope as never,frozen,preview,'r1'),true)
  assert.equal(state.buildRouteConfirmation(scope as never,frozen!,preview,'2099-01-01T00:00:00Z','key').acquisition_run_id,'r1')
  assert.equal(state.routeForAdoption({...scope,dirty:true} as never,record,undefined),undefined)
  assert.equal(state.routeForAdoption(scope as never,{...record,batch_context:{active:true,finalized:false}} as never,undefined),undefined)
  assert.equal(state.canAdoptRoute(scope as never,frozen,{...preview,eligibility:{eligible_for_adoption:false,measurement_provenance:'simulated'}} as never),false)
  assert.equal(state.canAdoptRoute(scope as never,frozen,preview,'other-run'),false)
  for(const snapshot of [{},{digest:'c'.repeat(64),configuration_complete:true},{digest:'c'.repeat(64),configuration_complete:true,payload:{}},
    {digest:'c'.repeat(64),configuration_complete:true,payload:{lab_profile_id:'lab',chamber_id:'chamber',operating_mode:'mimo_ota'}},
    null,[],{payload:[]},{payload:{topology:null}},{payload:{topology:[]}}]){
    const historical={...record,result:{...record.result,configuration:{...record.result!.configuration,snapshot}}}
    assert.equal(state.routeForAdoption(scope as never,historical as never,undefined),undefined)
  }
})
