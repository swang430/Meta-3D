import { useRef, useState } from 'react'
import { Alert, Button, Checkbox, Stack, Table, Text, TextInput, Title } from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import api from '../../api/client'
import type { components } from '../../types/api.generated'

type Preview = components['schemas']['ReplacementPreview']
type Record = components['schemas']['ReplacementRecord']
type Request = components['schemas']['ReplacementRequest']
const statusNames = { affected: '需复校', unknown: '范围待核对', unaffected: '可沿用原记录' }

function errorText(error: Error) {
  const detail = isAxiosError(error) ? error.response?.data?.detail : null
  return typeof detail === 'string' ? detail : error.message
}

export function useReplacementImpact(labId:string, topologyId:string, revision:number, part:string, enabled:boolean) {
  const url = '/lab-profiles/'+labId+'/calibration-replacements'
  const params = {topology_id:topologyId,revision,part}
  const key = ['replacement',labId,topologyId,part]
  return useQuery({queryKey:[...key,revision,'preview'],enabled,queryFn:async()=>
    (await api.get<Preview>(url+'/preview',{params})).data,retry:false})
}

export function ReplacementPanel({labId, topologyId, revision, part, busy, impact}:{
  labId: string; topologyId: string; revision: number; part: string; busy: boolean; impact: ReturnType<typeof useReplacementImpact>
}) {
  const url = '/lab-profiles/'+labId+'/calibration-replacements'
  const params = {topology_id:topologyId, revision, part}
  const key = ['replacement',labId,topologyId,part]
  const cache = useQueryClient()
  const history = useQuery({queryKey:[...key,'history'],queryFn:async()=>
    (await api.get<Record[]>(url,{params:{topology_id:topologyId,part}})).data,retry:false})
  const [previous,setPrevious] = useState('')
  const [next,setNext] = useState('')
  const [when,setWhen] = useState('')
  const [confirmedDigest,setConfirmedDigest] = useState('')
  const attempt = useRef({signature:'',id:''})
  const submit = useMutation({mutationFn:async(body:Request)=>(await api.post<Record>(url,body)).data,
    onSuccess:()=>{setConfirmedDigest('');setPrevious('');setNext('');setWhen('')
      void cache.invalidateQueries({queryKey:key})
      void cache.invalidateQueries({queryKey:['route-availability',labId]})
      void cache.invalidateQueries({queryKey:['route-application-preview',labId]})}})
  const current = impact.isSuccess && !impact.isFetching && !impact.isPaused && !busy
  function register() {
    if (!current || confirmedDigest!==impact.data.digest) return
    const entry = {...params,previous_part:previous.trim(),new_part:next.trim(),effective_at:new Date(when).toISOString(),
      confirmed:true,preview_digest:confirmedDigest}
    const signature = JSON.stringify(entry)
    if (attempt.current.signature!==signature) attempt.current={signature,id:crypto.randomUUID()}
    submit.mutate({...entry,request_id:attempt.current.id})
  }
  return <Stack data-testid="replacement-impact">
    <Title order={5}>本次换件影响哪些通路</Title>
    {impact.isError && <Alert color="yellow">{errorText(impact.error)}</Alert>}
    {impact.data && <><Table><Table.Thead><Table.Tr><Table.Th>模式和通路</Table.Th><Table.Th>探头</Table.Th><Table.Th>换件影响</Table.Th></Table.Tr></Table.Thead>
      <Table.Tbody>{impact.data.routes.map(r=><Table.Tr key={r.mode+'/'+r.chain_id}><Table.Td>{r.mode} · {r.chain_id}</Table.Td>
        <Table.Td>{r.ce_port} → {r.probe_id} {r.polarization}</Table.Td><Table.Td>{statusNames[r.status]} · {r.reason}
          {r.sources.map(source=><Text size="xs" key={source.application_id}>{source.frequency_mhz??'频点待核对'} MHz · 采用记录 {source.application_id} ·
            接收参考线 {source.reference??'待核对'} · 原记录扣除 {source.deducted_db==null?'待核对':source.deducted_db+' dB'}</Text>)}</Table.Td></Table.Tr>)}</Table.Tbody></Table>
      {impact.data.warnings.map(w=><Alert color="yellow" key={w}>{w}</Alert>)}
      <TextInput label="拆下部件的标识" value={previous} onChange={e=>setPrevious(e.currentTarget.value)}/>
      <TextInput label="装入部件的标识" value={next} onChange={e=>setNext(e.currentTarget.value)}/>
      <TextInput type="datetime-local" label="换件生效时间（本地时间）" value={when} onChange={e=>setWhen(e.currentTarget.value)}/>
      <Checkbox label="我已完成换件并核对上表，受影响及范围待核对的通路须重新核对校准"
        checked={confirmedDigest===impact.data.digest} onChange={e=>setConfirmedDigest(e.currentTarget.checked?impact.data.digest:'')}/>
      <Button disabled={!current || confirmedDigest!==impact.data.digest || !previous.trim() || !next.trim() || !when}
        loading={submit.isPending} onClick={register}>登记本次换件</Button></>}
    {submit.isError && <Alert color="red">{errorText(submit.error)}</Alert>}
    {submit.isSuccess && <Text>已登记换件。原执行记录保留本次换件前采用的校准。</Text>}
    {history.isError && <Alert color="yellow">{errorText(history.error)}</Alert>}
    {!!history.data?.length && <details><summary>查看该部件的换件记录（{history.data.length}）</summary>
      {history.data.map(r=><Text key={r.id}>{new Date(r.request.effective_at).toLocaleString()} · {r.request.previous_part} → {r.request.new_part}</Text>)}</details>}
  </Stack>
}
