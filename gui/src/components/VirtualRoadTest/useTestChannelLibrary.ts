import { useQuery } from '@tanstack/react-query'
import client from '../../api/client'
import type { Project, Scene } from './ProjectPreparation'

export type Mode = 'conducted' | 'ota'
export type Kind = 'cdl' | 'smu' | 'mpdb' | 'manifest' | 'standard_cdl_conducted'
export type Channel = { kind: Kind; id: string; name: string; modes: Mode[]; path?: string; sha256?:string; reason?: string; mimo?:string; network_notes?:string[]; center_mhz?:number; bandwidth_mhz?:number; project?: Project | Scene }
type Library = {channels:Channel[]; database:string; directory:string; read_errors:string[]}

export function useTestChannelLibrary(scenarioId:string|null) {
  return useQuery({queryKey:['vrt-test-channels',scenarioId], queryFn:async () =>
    (await client.get<Library>('/road-test/test-channel-library',{params:{scenario_id:scenarioId || undefined}})).data})
}
