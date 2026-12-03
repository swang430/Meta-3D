import { useQuery } from '@tanstack/react-query'
import client from '../../api/client'
import type { Project, Scene } from './ProjectPreparation'

export type Mode = 'conducted' | 'ota'
export type Kind = 'cdl' | 'smu' | 'mpdb' | 'manifest' | 'standard_cdl_conducted'
export type Channel = { kind: Kind; id: string; name: string; modes: Mode[]; path?: string; sha256?:string; reason?: string; mimo?:string; network_notes?:string[]; center_mhz?:number; bandwidth_mhz?:number; project?: Project | Scene }
export type DeviceConfiguration = {
  configuration_key:string; mode:Mode; configuration_id:string|null; configuration_name:string|null
  lab_id:string; lab_name:string; asset_id:string; asset_name:string; asset_sha256:string
  instrument_connection_id:string|null; network_notes?:string[]; center_mhz:number|null; bandwidth_mhz:number|null
  source_sha256:string|null; version:string|null; project_name:string|null; source_available:boolean
  checked_at:string|null; evidence:string|null
}
type Library = {device_configurations:DeviceConfiguration[]; channels:Channel[]; database:string; directory:string; read_errors:string[]}

export function useTestChannelLibrary(scenarioId:string|null) {
  return useQuery({queryKey:['vrt-test-channels',scenarioId], queryFn:async () =>
    (await client.get<Library>('/road-test/test-channel-library',{params:{scenario_id:scenarioId || undefined}})).data})
}
