/**
 * P2: LabProfile + RFChain resolution (read-only, calibration UI preview).
 *
 * Backed by GET /lab-profiles and GET /lab-profiles/{id}/rf-chains. The
 * resolved chain list is what the path-loss calibrator iterates over —
 * exposing the same shape here means the operator's "preview before Start"
 * matches what the backend will actually do.
 */
import apiClient from './client'
import type {
  BaseStationBindingPreviewResponse,
  ChannelEmulatorBindingPreviewResponse,
  InstrumentBindingSyncResponse,
  CalibrationScopeSnapshot,
  CalibrationScopeComparison,
  FixedRouteCalibrationDeclaration,
  FixedRouteCalibrationPreview,
  F64StateRequest,
  F64StateRecord,
  FixedRouteRequest,
  FixedRouteRecord,
  BatchPlanRequest, BatchPlan, BatchContinueRequest, BatchJobRecord, BatchProgress, BatchReceipt,
  RouteSelection, RouteSelectionScope, RouteApplicationPreview, ConfirmRouteApplication, RouteApplicationRecord,
  RouteCalibrationAvailability, RouteRevocationRecord, RevokeRouteCalibration,
} from '../types/api'

export async function fetchRouteCalibrationAvailability(labId:string,mode:string,frequency:number):Promise<RouteCalibrationAvailability> {
  const value=(await apiClient.get<RouteCalibrationAvailability>(`/lab-profiles/${labId}/route-calibration-availability`,
    {params:{operating_mode:mode,frequency_mhz:frequency}})).data
  if(value.lab_profile_id!==labId || value.operating_mode!==mode || value.frequency_mhz!==frequency)
    throw new Error('来源响应与当前实验室、模式或目标频率不一致')
  return value
}

function checkedRevocation(labId:string,runId:string,value:RouteRevocationRecord):RouteRevocationRecord {
  // 同次采集可有多个采用编号；独立撤销记录保留第一次撤销时的application_id。
  if(value.lab_profile_id!==labId || value.acquisition_run_id!==runId) throw new Error('撤销响应与实验室或采集记录不一致')
  return value
}
export async function fetchRouteRevocation(labId:string,applicationId:string,runId:string):Promise<RouteRevocationRecord|null> {
  const value=(await apiClient.get<RouteRevocationRecord|null>(`/lab-profiles/${labId}/route-calibration-applications/${applicationId}/revocation`)).data
  return value===null?null:checkedRevocation(labId,runId,value)
}
export async function revokeRouteApplication(labId:string,applicationId:string,runId:string,body:RevokeRouteCalibration):Promise<RouteRevocationRecord> {
  return checkedRevocation(labId,runId,(await apiClient.post<RouteRevocationRecord>(
    `/lab-profiles/${labId}/route-calibration-applications/${applicationId}/revocation`,body)).data)
}

function checkedBatch(labId:string,value:BatchJobRecord,jobId?:string):BatchJobRecord {
  if(value.lab_id!==labId || jobId && value.job_id!==jobId) throw new Error('批响应与当前实验室或作业不一致')
  return value
}

export async function previewRouteCalibrationBatch(labId:string,request:BatchPlanRequest):Promise<BatchPlan> {
  const value=(await apiClient.post<BatchPlan>(`/lab-profiles/${labId}/route-calibration-batches/preview`,request)).data
  if(value.lab_profile_id!==labId || value.topology_id!==request.topology_id || value.operating_mode!==(request.operating_mode ?? 'mimo_ota'))
    throw new Error('批预览与当前实验室、拓扑或模式不一致')
  return value
}

/** 网络响应丢失时须复用调用方保存的同一幂等键，不重新生成。 */
export async function startRouteCalibrationBatch(labId:string,request:BatchPlanRequest,idempotencyKey:string):Promise<BatchJobRecord> {
  const value=checkedBatch(labId,(await apiClient.post<BatchJobRecord>(`/lab-profiles/${labId}/route-calibration-batches`,request,
    {headers:{'Idempotency-Key':idempotencyKey}})).data)
  if(!value.job_id||value.idempotency_key!==idempotencyKey||value.preview_digest!==request.preview_digest||
    value.request?.topology_id!==request.topology_id)throw new Error('启动回执与原批次请求不一致')
  return value
}

export async function readBatchReceipt(labId:string,request:BatchPlanRequest,idempotencyKey:string) {
  const value=(await apiClient.post<BatchReceipt>(`/lab-profiles/${labId}/route-calibration-batches/receipt`,request,
    {headers:{'Idempotency-Key':idempotencyKey}})).data
  if(value.lab_id!==labId||value.idempotency_key!==idempotencyKey)throw new Error('受理状态不属于本次请求')
  return value
}

export async function readBatchProgress(row:BatchJobRecord):Promise<BatchJobRecord> {
  const value=(await apiClient.get<BatchProgress>(`/lab-profiles/${row.lab_id}/route-calibration-batches/${row.job_id}/progress`)).data
  if(value.lab_id!==row.lab_id||value.job_id!==row.job_id||value.idempotency_key!==row.idempotency_key||
    value.preview_digest!==row.preview_digest||value.items.length!==row.items.length||
    value.items.some((item,i)=>row.items[i].item_id!==item.item_id))throw new Error('批次进度与冻结清单不一致')
  return {...row,...value,items:value.items.map((item,i)=>({...row.items[i],...item}))}
}

export async function readBatchChildren(row:BatchJobRecord,ids:string[]) {
  const records:FixedRouteRecord[]=[]
  for(let offset=0;offset<ids.length;offset+=100){
    const group=ids.slice(offset,offset+100)
    const params=new URLSearchParams(group.map(id=>['run_ids',id]))
    const reply=(await apiClient.get<FixedRouteRecord[]>(`/lab-profiles/${row.lab_id}/route-calibration-batches/${row.job_id}/children`,{params})).data
    if(reply.length!==group.length||!group.every(id=>reply.some(child=>child.run_id===id&&child.lab_profile_id===row.lab_id)))
      throw new Error('批次子项缺失或归属不一致')
    records.push(...reply)
  }
  return records
}

export async function fetchRouteCalibrationBatches(labId:string):Promise<BatchJobRecord[]> {
  return (await apiClient.get<BatchJobRecord[]>(`/lab-profiles/${labId}/route-calibration-batches`,{params:{compact:true}})).data.map(row=>checkedBatch(labId,row))
}

export async function fetchRouteCalibrationBatch(labId:string,jobId:string):Promise<BatchJobRecord> {
  return checkedBatch(labId,(await apiClient.get<BatchJobRecord>(`/lab-profiles/${labId}/route-calibration-batches/${jobId}`)).data,jobId)
}

export async function continueRouteCalibrationBatch(labId:string,jobId:string,request:BatchContinueRequest):Promise<BatchJobRecord> {
  return checkedBatch(labId,(await apiClient.post<BatchJobRecord>(`/lab-profiles/${labId}/route-calibration-batches/${jobId}/continue`,request)).data,jobId)
}

/** 仅请求取消；是否已清理/释放必须重新读取服务器记录。 */
export async function cancelRouteCalibrationBatch(labId:string,jobId:string):Promise<BatchJobRecord> {
  return checkedBatch(labId,(await apiClient.post<BatchJobRecord>(`/lab-profiles/${labId}/route-calibration-batches/${jobId}/cancel`)).data,jobId)
}

export async function fetchRouteCalibrationPaths(labId:string,topologyId:string,mode:string,selectionScope:RouteSelectionScope='simultaneous'):Promise<RouteSelection[]> {
  const rows=(await apiClient.get<RouteSelection[]>(`/lab-profiles/${labId}/route-calibration-paths`,
    {params:{topology_id:topologyId,operating_mode:mode,...(selectionScope==='individual'?{selection_scope:'individual'}:{})}})).data
  if(rows.some(row=>row.lab_profile_id!==labId || row.topology_id!==topologyId || row.operating_mode!==mode)) throw new Error('路径响应与当前实验室、拓扑或模式不一致')
  return rows
}
export async function fetchRouteApplicationPreview(labId:string,runId:string):Promise<RouteApplicationPreview> {
  const value=(await apiClient.get<RouteApplicationPreview>(`/lab-profiles/${labId}/fixed-route-acquisitions/${runId}/application-preview`)).data
  if(value.acquisition_run_id!==runId || value.selection && value.selection.lab_profile_id!==labId) throw new Error('采用预览与所查看记录不一致')
  return value
}
export async function confirmRouteApplication(labId:string,body:ConfirmRouteApplication):Promise<RouteApplicationRecord> {
  const value=(await apiClient.post<RouteApplicationRecord>(`/lab-profiles/${labId}/route-calibration-applications`,body)).data
  if(value.selection_snapshot.lab_profile_id!==labId || value.acquisition_run_id!==body.acquisition_run_id ||
    value.selection_snapshot.route_digest!==body.route_digest) throw new Error('确认响应与本次记录不一致')
  return value
}
export async function fetchRouteApplicationHistory(labId:string,topologyId:string,chainId:string):Promise<RouteApplicationRecord[]> {
  const rows=(await apiClient.get<RouteApplicationRecord[]>(`/lab-profiles/${labId}/route-calibration-applications`,
    {params:{topology_id:topologyId,chain_id:chainId}})).data
  if(rows.some(row=>row.selection_snapshot.lab_profile_id!==labId || row.selection_snapshot.topology_id!==topologyId ||
    row.selection_snapshot.chain_id!==chainId)) throw new Error('采用历史与所选通路不一致')
  return rows
}

function checkedAcquisition(labId: string, value: FixedRouteRecord, runId?: string): FixedRouteRecord {
  if (value.lab_profile_id !== labId || (runId && value.run_id !== runId)) throw new Error('采集响应与所选实验室或记录不一致')
  return value
}

export async function startFixedRouteAcquisition(labId: string, request: FixedRouteRequest): Promise<FixedRouteRecord> {
  return checkedAcquisition(labId, (await apiClient.post<FixedRouteRecord>(`/lab-profiles/${labId}/fixed-route-acquisitions`, request)).data)
}

export async function fetchFixedRouteAcquisition(labId: string, runId: string): Promise<FixedRouteRecord> {
  return checkedAcquisition(labId, (await apiClient.get<FixedRouteRecord>(`/lab-profiles/${labId}/fixed-route-acquisitions/${runId}`)).data, runId)
}

export async function cancelFixedRouteAcquisition(labId: string, runId: string): Promise<FixedRouteRecord> {
  return checkedAcquisition(labId, (await apiClient.post<FixedRouteRecord>(`/lab-profiles/${labId}/fixed-route-acquisitions/${runId}/cancel`)).data, runId)
}

export async function fetchFixedRouteAcquisitions(labId: string): Promise<FixedRouteRecord[]> {
  return (await apiClient.get<FixedRouteRecord[]>(`/lab-profiles/${labId}/fixed-route-acquisitions`)).data.map(value => checkedAcquisition(labId, value))
}

export async function readF64CalibrationState(labId: string, request: F64StateRequest): Promise<F64StateRecord> {
  return (await apiClient.post<F64StateRecord>(`/lab-profiles/${labId}/f64-calibration-state`, request)).data
}

export async function fetchF64CalibrationHistory(labId: string): Promise<F64StateRecord[]> {
  return (await apiClient.get<F64StateRecord[]>(`/lab-profiles/${labId}/f64-calibration-state`)).data
}

export async function previewFixedRouteCalibration(request: FixedRouteCalibrationDeclaration): Promise<FixedRouteCalibrationPreview> {
  return (await apiClient.post<FixedRouteCalibrationPreview>('/calibration/path-loss/fixed-route/preview', request)).data
}

export async function fetchCalibrationScope(labId: string): Promise<CalibrationScopeSnapshot> {
  return (await apiClient.get<CalibrationScopeSnapshot>(`/lab-profiles/${labId}/calibration-scope`)).data
}

/** POST 只读比较，不保存、不加载、不授予校准复用资格。 */
export async function compareCalibrationScope(labId: string, baseline: CalibrationScopeSnapshot): Promise<CalibrationScopeComparison> {
  return (await apiClient.post<CalibrationScopeComparison>(`/lab-profiles/${labId}/calibration-scope/compare`, { baseline })).data
}

export interface LabProfileSummary {
  id: string
  name: string
  description?: string | null
  organization?: string | null
  location?: string | null
  chamber_config_id?: string | null
  chamber_name?: string | null
  is_active: boolean
}

export interface RFChainEntry {
  /** SwitchTopology connection id — stable lookup key. */
  chain_id: string
  /** Source-side label, e.g. "B1.1" for the channel emulator port. */
  ce_port: string
  probe_id: number
  polarization: string
  cable_loss_db: number | null
}

export interface RFChainResolutionResponse {
  lab_profile_id: string
  lab_name: string
  chamber_id?: string | null
  chamber_name?: string | null
  topology_id?: string | null
  topology_name?: string | null
  operating_mode: string
  chains: RFChainEntry[]
  warnings: string[]
  success: boolean
}

export async function fetchLabProfiles(activeOnly = true): Promise<LabProfileSummary[]> {
  const res = await apiClient.get<LabProfileSummary[]>('/lab-profiles', {
    params: { is_active: activeOnly },
  })
  return res.data
}

/** 编辑器既要列可选的 active 行，也要展示历史已绑定但停用的行。 */
export async function fetchAllLabProfiles(): Promise<LabProfileSummary[]> {
  const [active, inactive] = await Promise.all([
    fetchLabProfiles(true),
    fetchLabProfiles(false),
  ])
  return [...active, ...inactive].sort((a, b) => a.name.localeCompare(b.name))
}

/**
 * P0-2: payload the first-run wizard sends to create a LabProfile.
 * Mirrors `LabProfileCreateRequest` on the backend; keep both sides in
 * lock-step when adding fields.
 */
export interface InstrumentBindingPayload {
  category_id: string
  /** Optional — wizard may save IP without a model selection. */
  instrument_model_id?: string | null
  connection_endpoint: string
  driver_mode?: 'auto' | 'mock' | 'real'
  role?: string | null
}

export interface CreateLabProfileRequest {
  name: string
  chamber_config_id: string
  instrument_bindings: InstrumentBindingPayload[]
  description?: string | null
  organization?: string | null
  location?: string | null
  is_active?: boolean
  created_by?: string | null
}

export async function createLabProfile(
  payload: CreateLabProfileRequest,
): Promise<LabProfileSummary> {
  const res = await apiClient.post<LabProfileSummary>('/lab-profiles', payload)
  return res.data
}

export async function syncCurrentInstrumentBinding(
  labProfileId: string,
  categoryKey: string,
  expectedSavedConfigurationDigest: string,
  testCaseId?: string,
): Promise<InstrumentBindingSyncResponse> {
  const res = await apiClient.put<InstrumentBindingSyncResponse>(
    `/lab-profiles/${labProfileId}/instrument-bindings/${categoryKey}/sync-current`,
    { expected_saved_configuration_digest: expectedSavedConfigurationDigest },
    { params: testCaseId ? { test_case_id: testCaseId } : undefined },
  )
  return res.data
}

export async function fetchBaseStationBindingPreview(
  labProfileId: string,
  testCaseId?: string,
): Promise<BaseStationBindingPreviewResponse> {
  const res = await apiClient.get<BaseStationBindingPreviewResponse>(
    `/lab-profiles/${labProfileId}/instrument-bindings/baseStation/preview`,
    { params: testCaseId ? { test_case_id: testCaseId } : undefined },
  )
  return res.data
}

/** P2-58 ①：channelEmulator binding 只读预览（零仪器 I/O），与 BaseStation 版同形；契约第 3 步。 */
export async function fetchChannelEmulatorBindingPreview(
  labProfileId: string,
  testCaseId?: string,
): Promise<ChannelEmulatorBindingPreviewResponse> {
  const res = await apiClient.get<ChannelEmulatorBindingPreviewResponse>(
    `/lab-profiles/${labProfileId}/instrument-bindings/channelEmulator/preview`,
    { params: testCaseId ? { test_case_id: testCaseId } : undefined },
  )
  return res.data
}

export async function fetchRFChains(
  labProfileId: string,
  operatingMode = 'mimo_ota',
): Promise<RFChainResolutionResponse> {
  const res = await apiClient.get<RFChainResolutionResponse>(
    `/lab-profiles/${labProfileId}/rf-chains`,
    { params: { operating_mode: operatingMode } },
  )
  return res.data
}

/** P0: kicks off path-loss calibration for the resolved chain list. */
export interface StartPathLossForLabRequest {
  lab_profile_id: string
  operating_mode: string
  frequency_mhz: number
  sgh_model: string
  sgh_gain_dbi: number
  sgh_serial?: string
  vna_id?: string
  calibrated_by: string
  use_mock?: boolean
}

export interface CalibrationJobResponse {
  calibration_job_id: string
  status: string
  message?: string
  estimated_duration_minutes?: number
  /** 校准 warnings (含 acquire 清理失败, 如 tone 停不掉 / CE 留直通) */
  warnings?: string[]
}

export async function startPathLossCalibrationForLab(
  payload: StartPathLossForLabRequest,
): Promise<CalibrationJobResponse> {
  const res = await apiClient.post<CalibrationJobResponse>(
    '/calibration/path-loss/start-for-lab',
    payload,
  )
  return res.data
}
