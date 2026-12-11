import { useState, type FormEvent } from 'react'
import { Alert, Button, Group, NumberInput, Select, Stack, Text, TextInput } from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import api from '../../api/client'
import type { OtaPreparation } from '../../types/roadTest'

function errorMessage(error:Error) {
  const detail = isAxiosError(error) && error.response?.data?.detail
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return detail.map(x => x.loc?.slice(1).join('.')+' '+x.msg).join('，')
  return error.message
}

export function CdlChamberSetup({snapshot, selectCalibration}:{
  snapshot:OtaPreparation; selectCalibration:(id:string|null)=>void
}) {
  const cache = useQueryClient()
  const [probeId,setProbeId] = useState<string|null>(null)
  const [edit,setEdit] = useState(false)
  const chamberId = snapshot.chamber_id
  const fetchedProbes = useQuery({
    queryKey: ['ota-chamber-probes', chamberId],
    queryFn: async () => {
      const res = await api.get<{ probes?: NonNullable<OtaPreparation['chamber_probes']> }>('/probes', {
        params: { chamber_id: chamberId },
      })
      return res.data.probes ?? []
    },
    enabled: edit && !!chamberId && !snapshot.chamber_probes?.length,
  })
  const probes = snapshot.chamber_probes?.length ? snapshot.chamber_probes : (fetchedProbes.data ?? [])
  const probe = probes.find(p=>p.id===probeId)
  const saveWire = useMutation({
    mutationFn:async(data:FormData)=>{
      const payload = {polarization:String(data.get('pol')), ring:Number(data.get('ring')), channel_port:Number(data.get('port')),
        position:{azimuth:Number(data.get('azimuth')),elevation:Number(data.get('elevation')),radius:Number(data.get('radius'))},is_active:true}
      if (probeId && probeId !== 'new') {
        if (!probe) throw new Error('请重新选择本暗室探头。')
        await api.put('/probes/'+probe.id,payload)
      } else await api.post('/probes',{...payload,probe_number:Number(data.get('number')),chamber_config_id:chamberId})
    },
    onSuccess:async()=>{
      await Promise.all([
        cache.invalidateQueries({queryKey:['vrt-ota-prepare']}),
        cache.invalidateQueries({queryKey:['ota-chamber-probes', chamberId]}),
      ])
    }
  })
  const register = useMutation({
    mutationFn:async(data:FormData)=> (await api.post<{id:string}>('/road-test/ota/cdl-calibrations',{
      road_project:snapshot.road_project, name:data.get('name'),lab_profile_id:snapshot.lab_profile_id,chamber_id:chamberId,wiring_sha256:snapshot.wiring_sha256,
      frequency_min_mhz:Number(data.get('min')),frequency_max_mhz:Number(data.get('max')),
      bandwidth_mhz:Number(data.get('bw')),quiet_zone_diameter_m:Number(data.get('diameter')),
      valid_until:new Date(String(data.get('until'))).toISOString()
    })).data,
    onSuccess:async result=>{
      selectCalibration(result.id)
      await cache.invalidateQueries({queryKey:['vrt-ota-prepare']})
    }
  })
  function values(e:FormEvent<HTMLFormElement>) {
    e.preventDefault()
    return new FormData(e.currentTarget)
  }
  const records = snapshot.calibration_options ?? []
  return <Stack gap="xs">
    {records.length>0 && <Select label="本次使用的暗室校准" clearable
      value={snapshot.calibration_id ?? null}
      data={records.map(r=>({value:r.id,label:r.id==='system_route_calibration'?r.name:r.name+' · '+r.id.slice(0,8),disabled:r.reasons.length>0}))}
      onChange={selectCalibration} />}
    {records.filter(r=>r.reasons.length>0).map(r=><Text size="sm" key={r.id}>{r.name} · {r.reasons.join(' ')}</Text>)}
    <details open={edit} onToggle={e=>setEdit(e.currentTarget.open)}><summary>核对或修改暗室探头接线</summary>
      {edit && <Stack gap="xs">
        <Select label="修改所选暗室的探头" value={probeId} onChange={setProbeId}
          data={[...probes.map(p=>({value:p.id,label:'#'+p.probe_number+' · '+p.polarization+' · 输出口 '+(p.channel_port??'未填')+(p.is_active?'':'（停用）')})),
            {value:'new',label:'补登一个探头极化端'}]}/>
        {(probe || probeId==='new') && <form key={probeId} onSubmit={e=>saveWire.mutate(values(e))}>
          <Group>{!probe && <NumberInput label="暗室内探头编号" name="number" min={1} max={128} allowDecimal={false} required/>}
            <NumberInput label="输出端口" name="port" defaultValue={probe?.channel_port??''} min={1} allowDecimal={false} required/>
            <Select label="极化" name="pol" defaultValue={probe?.polarization} data={['V','H']} required/>
            <NumberInput label="环编号" name="ring" defaultValue={probe?.ring} min={1} max={5} allowDecimal={false} required/>
            <NumberInput label="方位角（度）" name="azimuth" defaultValue={probe?.position?.azimuth} min={0} max={359.999999} required/>
            <NumberInput label="仰角（度）" name="elevation" defaultValue={probe?.position?.elevation} min={-90} max={90} required/>
            <NumberInput label="半径（米）" name="radius" defaultValue={probe?.position?.radius} min={0.000001} required/>
            <Button type="submit" loading={saveWire.isPending}>保存并启用此暗室接线</Button></Group>
        </form>}
        {fetchedProbes.error && <Alert color="red">{errorMessage(fetchedProbes.error as Error)}</Alert>}
        {saveWire.error && <Alert color="red">{errorMessage(saveWire.error)}</Alert>}
        {saveWire.isSuccess && <Text>接线已保存。</Text>}
      </Stack>}
    </details>
    {snapshot.wiring_sha256 && <details><summary>登记这套接线的模拟校准范围</summary>
      <form onSubmit={e=>register.mutate(values(e))}><Stack gap="xs">
        <TextInput label="模拟校准名称" name="name" required maxLength={100}/>
        <Group>{([['min','最低频率（MHz）'],['max','最高频率（MHz）'],['bw','支持带宽（MHz）'],['diameter','测试区直径（米）']] as const)
          .map(([name,label])=><NumberInput key={name} name={name} label={label} min={0.000001} required/>)}
          <TextInput type="datetime-local" label="模拟校准有效至（本地时间）" name="until" required/></Group>
        <Button type="submit" loading={register.isPending}>保存模拟校准</Button>
        {register.error && <Alert color="red">{errorMessage(register.error)}</Alert>}
        {register.isSuccess && <Text>模拟校准已保存。</Text>}
      </Stack></form>
    </details>}
  </Stack>
}
