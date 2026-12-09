import api from './client'

export type ExternalSourceStage =
  | 'setup'
  | 'reference_running'
  | 'reference_done'
  | 'rewire_ready'
  | 'route_running'
  | 'completed'
  | 'cancelled'
  | 'failed'
  | 'cleanup_unconfirmed'

export type SimulatedFaultMode = 'none' | 'busy' | 'cancel' | 'stop_unconfirmed'

export interface ExternalSourceWiringGuide {
  reference_setup: string
  route_setup: string
  outputs_to_stop_before_rewire: string[]
  coverage_boundary: string
}

export interface ExternalSourceCleanupState {
  output_stop_confirmed: boolean
  control_released: boolean
  safe_to_rewire: boolean
  last_stop_error?: string | null
  stop_checked_at?: string | null
}

export interface ExternalSourceReferencePoint {
  frequency_mhz: number
  requested_source_power_dbm: number
  measured_receiver_dbm: number
  reference_cable_loss_db: number
  injected_power_dbm: number
  raw_samples_dbm: number[]
  measured_at: string
  provenance: 'simulated' | 'real'
}

export interface ExternalSourceRoutePoint {
  frequency_mhz: number
  injected_power_dbm: number
  received_dbm: number
  receive_cable_loss_db?: number | null
  receive_cable_source?: string | null
  net_loss_db?: number | null
  sample_std_db?: number | null
  raw_samples_dbm: number[]
  measured_at: string
  provenance: 'simulated' | 'real'
}

export interface ExternalSourceSessionSummary {
  id: string
  lab_id: string
  topology_id: string
  topology_revision: number
  operating_mode: string
  chain_id: string
  route_digest: string
  ce_port: string
  probe_id: number
  polarization: string
  stage: ExternalSourceStage
  measurement_provenance: 'simulated' | 'real'
  formal_adoption_eligible: false
  frequencies_mhz: number[]
  wiring_guide: ExternalSourceWiringGuide
  cleanup_state: ExternalSourceCleanupState
  reference_readings: Record<string, ExternalSourceReferencePoint>
  route_readings: Record<string, ExternalSourceRoutePoint>
  missing_items: string[]
  warnings: string[]
  error?: string | null
  external_source_label: string
  receiver_label: string
  injection_connector: string
  reference_antenna_description: string
  reference_antenna_position: string
  receive_cable_loss_db?: number | null
  receive_cable_source?: string | null
  created_at: string
  updated_at: string
}

const base = (labId: string) => `/lab-profiles/${labId}/external-source-calibrations`

export async function createExternalSourceSession(
  labId: string,
  payload: {
    topology_id: string
    operating_mode: string
    chain_id: string
    frequencies_mhz: number[]
    requested_source_power_dbm: number
    sample_count?: number
    external_source_label: string
    receiver_label: string
    injection_connector: string
    reference_antenna_description: string
    reference_antenna_position: string
    receive_cable_loss_db?: number | null
    receive_cable_source?: string | null
    reference_cable_loss_db?: number
    reference_cable_source?: string | null
    use_mock?: boolean
  },
): Promise<ExternalSourceSessionSummary> {
  return (await api.post<ExternalSourceSessionSummary>(`${base(labId)}/sessions`, payload)).data
}

export async function fetchExternalSourceSessions(
  labId: string,
  topologyId: string,
  operatingMode: string,
): Promise<ExternalSourceSessionSummary[]> {
  return (
    await api.get<ExternalSourceSessionSummary[]>(`${base(labId)}/sessions`, {
      params: { topology_id: topologyId, operating_mode: operatingMode },
    })
  ).data
}

export async function runExternalSourceReference(
  labId: string,
  sessionId: string,
  payload: { simulated_fault?: SimulatedFaultMode; simulated_path_loss_db?: number },
): Promise<ExternalSourceSessionSummary> {
  return (
    await api.post<ExternalSourceSessionSummary>(
      `${base(labId)}/sessions/${sessionId}/reference`,
      payload,
    )
  ).data
}

export async function runExternalSourceRoute(
  labId: string,
  sessionId: string,
  payload: {
    rewire_confirmed: boolean
    simulated_fault?: SimulatedFaultMode
    simulated_path_loss_db?: number
  },
): Promise<ExternalSourceSessionSummary> {
  return (
    await api.post<ExternalSourceSessionSummary>(
      `${base(labId)}/sessions/${sessionId}/route`,
      payload,
    )
  ).data
}
