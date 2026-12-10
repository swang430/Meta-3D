import type { RouteSelection } from '../../types/api'

export interface CalibrationDraft {
  kind: 'initial' | 'maintenance'
  topology: string
  revision: number
  mode: string
  part: string
}

export interface CalibrationEntry { labId:string; chamberId:string; draft:CalibrationDraft }

type SavedPaths = Pick<RouteSelection, 'node_ids'|'connection_ids'|'calibration_node_ids'|'calibration_connection_ids'>
export function pathsThroughPart<T extends SavedPaths>(paths:T[], part:string): T[] {
  if (!part) return []
  const id=part.slice(5)
  if (part.startsWith('edge:')) return paths.filter(row=>row.connection_ids.includes(id)||row.calibration_connection_ids.includes(id))
  if (part.startsWith('node:')) return paths.filter(row=>row.node_ids.includes(id)||row.calibration_node_ids.includes(id))
  return []
}

type DraftStorage = Pick<Storage, 'getItem'|'setItem'>
const draftKey=(lab:string,chamber:string)=>'meta3d.calibration.draft.'+JSON.stringify([lab,chamber])
export function loadDraft(storage:DraftStorage,lab:string,chamber:string):CalibrationDraft|null {
  const raw=storage.getItem(draftKey(lab,chamber))
  if (!raw) return null
  try {
    const draft=JSON.parse(raw)
    if (!draft || !['initial','maintenance'].includes(draft.kind) || !Number.isInteger(draft.revision) ||
        !['topology','mode','part'].every(k=>typeof draft[k]==='string')) return null
    return draft
  } catch { return null }
}
export type CalibrationWorkspaceMode = 'ota' | 'conducted'

export function resolveCalibrationWorkspaceMode(
  chamberId: string | null | undefined,
  requested: CalibrationWorkspaceMode,
): CalibrationWorkspaceMode {
  return chamberId ? requested : 'conducted'
}

export function storeDraft(storage:DraftStorage,lab:string,chamber:string,draft:CalibrationDraft) {
  storage.setItem(draftKey(lab,chamber),JSON.stringify(draft))
}
