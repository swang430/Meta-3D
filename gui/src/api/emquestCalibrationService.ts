import api from './client'

export type EmquestImportRole =
  | 'output_v'
  | 'output_h'
  | 'output_mixed'
  | 'input_cal'
  | 'loopback_cable'
  | 'raw_attachment'
  | 'compiled_rsp'
  | 'reference_antenna_doc'

export type EmquestReviewStatus = 'pending_review' | 'approved' | 'rejected'
export type EmquestLoopbackStatus = 'verified_deducted' | 'not_applicable' | 'unknown'
export type EmquestReferencePlaneAlignment =
  | 'already_at_reference_antenna_output'
  | 'restored_with_antenna_gain'
  | 'unverified'
export type EmquestAntennaCorrectionSign = 'subtracted_in_emquest' | 'added_in_emquest'
export type EmquestCompensationLocation =
  | 'channel_engine_only'
  | 'f64_output_loss'
  | 'emquest_project'
  | 'multiple_or_duplicate'
  | 'unknown'

export interface EmquestImportSummary {
  id: string
  lab_id: string
  batch_key: string
  topology_id: string
  topology_revision: number
  operating_mode: string
  role: EmquestImportRole
  filename: string
  sha256: string
  polarization_hint?: string | null
  measured_at?: string | null
  duplicate_of_import_id?: string | null
  ports: number[]
  frequencies_mhz: number[]
  test_method?: string | null
  test_start_time_raw?: string | null
  test_end_time_raw?: string | null
  header_time_has_tz: boolean
  consistency_notes: string[]
  found_sections: string[]
  imported_at: string
  imported_by?: string | null
}

export interface EmquestImportDetail extends EmquestImportSummary {
  external_gain_values: Record<string, Record<string, number>>
  auxiliary_sections: Record<string, unknown>
  comments?: string | null
}

export interface EmquestBatchImportResponse {
  batch_key: string
  files: EmquestImportSummary[]
  duplicate_notices: string[]
}

export interface UpsertEmquestRouteReviewRequest {
  import_id: string
  topology_id: string
  operating_mode: string
  chain_id: string
  file_port: number
  frequency_mhz: number
  measured_at?: string | null
  measured_at_basis?: string | null
  link_endpoints_verified: boolean
  link_endpoints_note?: string | null
  pa_state_verified: boolean
  pa_state_note?: string | null
  reference_antenna_description?: string | null
  reference_antenna_position?: string | null
  loopback_correction_status: EmquestLoopbackStatus
  loopback_correction_note?: string | null
  validity_basis?: string | null
  reference_plane_alignment: EmquestReferencePlaneAlignment
  reference_plane_evidence?: string | null
  reference_antenna_gain_db?: number | null
  reference_antenna_correction_sign?: EmquestAntennaCorrectionSign | null
  reference_antenna_gain_source?: string | null
  compensation_location: EmquestCompensationLocation
  duplicate_compensation_checked: boolean
  compensation_location_evidence?: string | null
  related_import_ids?: string[]
  desired_status: EmquestReviewStatus
  reviewer_note?: string | null
}

export interface EmquestRouteReviewSummary {
  id: string
  lab_id: string
  import_id: string
  import_filename: string
  import_sha256: string
  batch_key: string
  topology_id: string
  operating_mode: string
  chain_id: string
  route_digest: string
  ce_port: string
  probe_id: number
  polarization: string
  file_port: number
  frequency_mhz: number
  external_gain_db: number
  net_loss_db?: number | null
  measured_at?: string | null
  status: EmquestReviewStatus
  missing_items: string[]
  replacement_blockers: string[]
  review_payload: Record<string, unknown>
  version: number
  reviewed_at?: string | null
  reviewed_by?: string | null
  imported_at?: string | null
  created_at: string
  updated_at: string
}

export interface EmquestAdoptionPreview {
  review: EmquestRouteReviewSummary
  expected_current_adoption_id?: string | null
  old_value_db?: number | null
  new_net_loss_db?: number | null
  delta_db?: number | null
  eligible_for_adoption: boolean
  blockers: string[]
  warnings: string[]
}

export interface EmquestAdoptionRecord {
  id: string
  predecessor_id?: string | null
  source_origin: 'emquest_output_import'
  review_id: string
  review_version: number
  import_id: string
  import_filename: string
  import_sha256: string
  file_port: number
  frequency_mhz: number
  external_gain_db: number
  net_loss_db: number
  measured_at: string
  imported_at: string
  reviewed_at: string
  confirmed_at: string
  confirmed_by?: string | null
}

export interface EmquestCoverageGapRow {
  chain_id: string
  ce_port: string
  probe_id: number
  polarization: string
  route_digest: string
  status:
    | 'adopted'
    | 'approved_not_adopted'
    | 'pending_review'
    | 'missing_port_mapping'
    | 'missing_frequency'
    | 'needs_retest_replaced'
    | 'rejected'
  file_port?: number | null
  import_filename?: string | null
  import_sha256?: string | null
  external_gain_db?: number | null
  net_loss_db?: number | null
  review_id?: string | null
  adoption_id?: string | null
  missing_items: string[]
  recommendation: string
}

export interface EmquestCoverageGapReport {
  lab_profile_id: string
  topology_id: string
  operating_mode: string
  target_frequency_mhz: number
  total_routes: number
  adopted_count: number
  approved_not_adopted_count: number
  pending_review_count: number
  missing_mapping_count: number
  missing_frequency_count: number
  needs_retest_count: number
  rows: EmquestCoverageGapRow[]
  retest_checklist: string[]
}

const base = (labId: string) => `/lab-profiles/${labId}/emquest-calibrations`

export async function uploadEmquestImports(
  labId: string,
  params: {
    topology_id: string
    operating_mode: string
    files: Array<{ file: File; role: EmquestImportRole }>
    tz_offset_minutes?: number
  },
): Promise<EmquestBatchImportResponse> {
  const form = new FormData()
  form.append('topology_id', params.topology_id)
  form.append('operating_mode', params.operating_mode)
  form.append('roles_json', JSON.stringify(params.files.map((f) => f.role)))
  if (params.tz_offset_minutes !== undefined) {
    form.append('tz_offset_minutes', String(params.tz_offset_minutes))
  }
  for (const item of params.files) {
    form.append('files', item.file)
  }
  return (await api.post<EmquestBatchImportResponse>(`${base(labId)}/imports`, form)).data
}

export async function fetchEmquestImports(
  labId: string,
  topologyId: string,
  operatingMode: string,
): Promise<EmquestImportSummary[]> {
  return (
    await api.get<EmquestImportSummary[]>(`${base(labId)}/imports`, {
      params: { topology_id: topologyId, operating_mode: operatingMode },
    })
  ).data
}

export async function fetchEmquestImportDetail(
  labId: string,
  importId: string,
): Promise<EmquestImportDetail> {
  return (await api.get<EmquestImportDetail>(`${base(labId)}/imports/${importId}`)).data
}

export async function upsertEmquestReview(
  labId: string,
  payload: UpsertEmquestRouteReviewRequest,
): Promise<EmquestRouteReviewSummary> {
  return (await api.post<EmquestRouteReviewSummary>(`${base(labId)}/reviews`, payload)).data
}

export async function fetchEmquestReviews(
  labId: string,
  topologyId: string,
  operatingMode: string,
): Promise<EmquestRouteReviewSummary[]> {
  return (
    await api.get<EmquestRouteReviewSummary[]>(`${base(labId)}/reviews`, {
      params: { topology_id: topologyId, operating_mode: operatingMode },
    })
  ).data
}

export async function fetchEmquestAdoptionPreview(
  labId: string,
  reviewId: string,
): Promise<EmquestAdoptionPreview> {
  return (
    await api.get<EmquestAdoptionPreview>(
      `${base(labId)}/reviews/${reviewId}/adoption-preview`,
    )
  ).data
}

export async function confirmEmquestAdoption(
  labId: string,
  payload: {
    review_id: string
    review_version: number
    route_digest: string
    expected_current_adoption_id?: string | null
    idempotency_key: string
    confirmed: true
    adoption_valid_until: string
  },
): Promise<EmquestAdoptionRecord> {
  return (await api.post<EmquestAdoptionRecord>(`${base(labId)}/adoptions`, payload)).data
}

export async function revokeEmquestAdoption(
  labId: string,
  adoptionId: string,
  reason: string,
): Promise<unknown> {
  return (
    await api.post(`${base(labId)}/adoptions/${adoptionId}/revocation`, {
      confirmed: true,
      reason,
    })
  ).data
}

export async function fetchEmquestCoverageGaps(
  labId: string,
  topologyId: string,
  operatingMode: string,
  targetFrequencyMhz: number,
): Promise<EmquestCoverageGapReport> {
  return (
    await api.get<EmquestCoverageGapReport>(`${base(labId)}/coverage-gaps`, {
      params: {
        topology_id: topologyId,
        operating_mode: operatingMode,
        target_frequency_mhz: targetFrequencyMhz,
      },
    })
  ).data
}
