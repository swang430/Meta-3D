/**
 * Virtual Road Test API Service
 *
 * API client for road test scenarios, topologies, and executions
 */

import apiClient from './client'
import type {
  OtaSelection,
  OtaPreparation,
  ConductedSelection,
  ConductedRehearsalPreview,
  ConductedRehearsalRecord,
  ConductedCalibrationRecord,
  ConductedPreparation,
  VrtDutProfileSnapshot,
  VrtSimProfileSnapshot,
  CmwLteNetworkSource,
  CmwLteTestCaseTemplate,
  RunnerObservation,
  TwinInput,
  TwinTimeline,
  RoadTestScenario,
  ScenarioSummary,
  TestExecution,
  ExecutionSummary,
  TestStatus,
  ScenarioCategory,
  TestMode,
  ExecutionStatus,
} from '../types/roadTest'

const BASE_URL = '/road-test'

// ===== Scenario APIs =====

export interface ListScenariosParams {
  category?: ScenarioCategory
  tags?: string
  source?: 'standard' | 'custom'
}

export async function fetchScenarios(params?: ListScenariosParams): Promise<ScenarioSummary[]> {
  const response = await apiClient.get<ScenarioSummary[]>(`${BASE_URL}/scenarios`, { params })
  return response.data
}

export async function fetchScenarioDetail(scenarioId: string): Promise<RoadTestScenario> {
  const response = await apiClient.get<RoadTestScenario>(`${BASE_URL}/scenarios/${scenarioId}`)
  return response.data
}

export async function fetchScenarioForEdit(scenarioId: string) {
  const response = await apiClient.get<RoadTestScenario>(`${BASE_URL}/scenarios/${scenarioId}`)
  const revision = response.headers.etag
  if (!revision) throw new Error('未取得场景版本，请刷新。')
  return {scene: response.data, revision: String(revision)}
}

export async function createScenario(scenario: Partial<RoadTestScenario>): Promise<RoadTestScenario> {
  const response = await apiClient.post<RoadTestScenario>(`${BASE_URL}/scenarios`, scenario)
  return response.data
}

export async function updateScenario(
  scenarioId: string,
  updates: Partial<RoadTestScenario>,
  revision?: string
): Promise<RoadTestScenario> {
  const response = await apiClient.put<RoadTestScenario>(`${BASE_URL}/scenarios/${scenarioId}`, updates, {headers: revision ? {'If-Match': revision} : {}})
  return response.data
}

export async function deleteScenario(scenarioId: string): Promise<void> {
  await apiClient.delete(`${BASE_URL}/scenarios/${scenarioId}`)
}

// ===== Execution APIs =====

export interface ListExecutionsParams {
  scenario_id?: string
  mode?: TestMode
  status?: ExecutionStatus
}

export async function fetchExecutions(params?: ListExecutionsParams): Promise<ExecutionSummary[]> {
  const response = await apiClient.get<ExecutionSummary[]>(`${BASE_URL}/executions`, { params })
  return response.data
}

export async function fetchExecutionDetail(executionId: string): Promise<TestExecution> {
  const response = await apiClient.get<TestExecution>(`${BASE_URL}/executions/${executionId}`)
  return response.data
}

export async function prepareTwin(id:string, config:Record<string,unknown>) {
  return (await apiClient.post<TwinInput>(`${BASE_URL}/scenarios/${encodeURIComponent(id)}/digital-twin/prepare`,config)).data
}

export async function createExecution(data: {
  mode: TestMode
  scenario_id: string
  topology_id?: string
  config?: Record<string, any>
  notes?: string
}): Promise<TestExecution> {
  const response = await apiClient.post<TestExecution>(`${BASE_URL}/executions`, data)
  return response.data
}

export async function controlExecution(
  executionId: string,
  action: 'start' | 'pause' | 'resume' | 'stop' | 'complete',
  parameters?: Record<string, any>
): Promise<{ status: string }> {
  const response = await apiClient.post(`${BASE_URL}/executions/${executionId}/control`, {
    action,
    parameters,
  })
  return response.data
}

export async function fetchExecutionStatus(executionId: string): Promise<TestStatus> {
  const response = await apiClient.get<TestStatus>(`${BASE_URL}/executions/${executionId}/status`)
  return response.data
}

// ===== Report APIs =====

import type { ExecutionReport, PhaseResult, KPISummary } from '../types/roadTest'

export async function fetchExecutionReport(executionId: string): Promise<ExecutionReport> {
  const response = await apiClient.get<ExecutionReport>(`${BASE_URL}/executions/${executionId}/report`)
  return response.data
}

export async function archiveExecutionReport(
  executionId: string
): Promise<{ id: string; title: string; status: string }> {
  const response = await apiClient.post<{ id: string; title: string; status: string }>(
    `${BASE_URL}/executions/${executionId}/archive-report`
  )
  return response.data
}

// ===== Metrics APIs =====

export interface TimeSeriesPoint {
  time_s: number
  position?: { lat: number; lon: number; alt?: number }
  rsrp_dbm?: number
  rsrq_db?: number
  sinr_db?: number
  dl_throughput_mbps?: number
  ul_throughput_mbps?: number
  latency_ms?: number
  event?: string
}

export interface ExecutionMetricsSubmit {
  execution_id: string
  time_series: TimeSeriesPoint[]
  phases: PhaseResult[]
  events: Array<{ time: string; type: string; description: string }>
  kpi_summary: KPISummary[]
}

export async function submitExecutionMetrics(
  executionId: string,
  metrics: Omit<ExecutionMetricsSubmit, 'execution_id'>
): Promise<{ status: string; points_received: number; phases_received: number }> {
  const response = await apiClient.post(`${BASE_URL}/executions/${executionId}/metrics`, {
    execution_id: executionId,
    ...metrics,
  })
  return response.data
}

// ===== System APIs =====

export interface SystemCapabilities {
  digital_twin: {
    available: boolean
    max_bandwidth_mhz: number
    max_mimo_order: string
    acceleration_factor: number
  }
  conducted: {
    available: boolean
    simulated_available: boolean
    real_available: boolean
    requires_preparation: boolean
    max_bandwidth_mhz: number | null
    max_mimo_order: string
    requires_topology: boolean
  }
  ota: {
    simulated_available: boolean
    real_available: boolean
    requires_preparation: boolean
    available: boolean
    max_bandwidth_mhz: number
    max_mimo_order: string
    requires_mpac: boolean
  }
}

export async function fetchCapabilities(): Promise<SystemCapabilities> {
  const response = await apiClient.get<SystemCapabilities>(`${BASE_URL}/capabilities`)
  return response.data
}

type ResourceOption = { current_topology_id?: string | null; id: string; name: string; mock_only?: boolean }

export async function fetchConductedOptions() {
  return (await apiClient.get<{
    labs: ResourceOption[]
    topologies: ResourceOption[]
    assets: ResourceOption[]
    dut_profiles?: VrtDutProfileSnapshot[]
    sim_profiles?: VrtSimProfileSnapshot[]
  }>(`${BASE_URL}/conducted/options`)).data
}

export async function fetchConductedCalibrations() {
  return (await apiClient.get<ConductedCalibrationRecord[]>(`${BASE_URL}/conducted/calibrations`)).data
}

export async function fetchCmwLteTestCases() {
  return (await apiClient.get<CmwLteTestCaseTemplate[]>(`${BASE_URL}/cmw-lte-test-cases`)).data
}

export async function fetchCmwLteNetworkSources() {
  return (await apiClient.get<CmwLteNetworkSource[]>(`${BASE_URL}/cmw-lte-network-sources`)).data
}

export async function fetchConductedCalibration(id: string) {
  return (await apiClient.get<ConductedCalibrationRecord & { evidence_b64: string; readings_b64: string }>(
    `${BASE_URL}/conducted/calibrations/${encodeURIComponent(id)}`)).data
}

export async function registerConductedCalibration(evidence: { report_file: string }) {
  return (await apiClient.post<ConductedCalibrationRecord>(`${BASE_URL}/conducted/calibrations`, evidence)).data
}

export async function revokeConductedCalibration(id: string, reason: string) {
  return (await apiClient.post<ConductedCalibrationRecord>(
    `${BASE_URL}/conducted/calibrations/${encodeURIComponent(id)}/revoke`,
    { reason },
  )).data
}

export async function prepareConducted(selection: ConductedSelection) {
  return (await apiClient.post<ConductedPreparation>(`${BASE_URL}/conducted/prepare`, selection)).data
}

type RehearsalRequest = { selection: ConductedSelection; losses_db: Record<string, number> }

export async function previewConductedRehearsal(request: RehearsalRequest) {
  return (await apiClient.post<ConductedRehearsalPreview>(`${BASE_URL}/conducted/rehearsals/preview`, request)).data
}

export async function saveConductedRehearsal(request: RehearsalRequest & { preview_sha256: string; idempotency_key: string }) {
  return (await apiClient.post<ConductedRehearsalRecord>(`${BASE_URL}/conducted/rehearsals`, request)).data
}

export async function saveConducted(selection: ConductedSelection) {
  return (await apiClient.post<TestExecution>(`${BASE_URL}/conducted/executions`, selection)).data
}

export async function configureIdleConductedCell(selection: ConductedSelection) {
  return (await apiClient.post<{center_frequency_hz:number;bandwidth_mhz:number;lte_rs_epre_dbm:number;cell_off:true}>(
    `${BASE_URL}/conducted/configure-idle-cell`, selection)).data
}

export async function fetchExecutionObservations(id: string) {
  const response = await apiClient.get<{ observations?: RunnerObservation[] }>(
    `${BASE_URL}/executions/${id}/metrics`)
  return response.data.observations || []
}

interface TwinComparison {
  comparable: boolean
  reason: string
  formal_kpi: boolean
  differences: { source_frame_time_s: number; delta_dl_throughput_mbps: number }[]
}

export async function fetchTwinTimeline(id: string) {
  return (await apiClient.get<TwinTimeline>(`${BASE_URL}/executions/${id}/timeline`)).data
}

export async function fetchTwinComparison(id: string, conductedId: string) {
  return (await apiClient.get<TwinComparison>(`${BASE_URL}/executions/${id}/comparison`, {
    params: { conducted_execution_id: conductedId },
  })).data
}


export async function fetchOtaOptions() {
  return (await apiClient.get<{
    labs: (ResourceOption & { chamber_id?: string | null })[]
    chambers: ResourceOption[]
    assets: ResourceOption[]
    dut_profiles?: VrtDutProfileSnapshot[]
    sim_profiles?: VrtSimProfileSnapshot[]
  }>(`${BASE_URL}/ota/options`)).data
}

export async function prepareOta(selection: OtaSelection) {
  return (await apiClient.post<OtaPreparation>(`${BASE_URL}/ota/prepare`, selection)).data
}

export async function saveOta(selection: OtaSelection) {
  return (await apiClient.post<TestExecution>(`${BASE_URL}/ota/executions`, selection)).data
}

export async function previewConductedNoise(windows: unknown) {
  return (await apiClient.post<{windows:{scope:{receiver:string; frame:number}; total_disturbance_dbm:number|null;
    additional_dbm:number|null;reason:string|null}[]}>(`${BASE_URL}/conducted/sinr-preview`,windows)).data
}

export async function buildConductedNoise(input: unknown) {
  return (await apiClient.post(`${BASE_URL}/conducted/sinr-waveforms`,input)).data
}
