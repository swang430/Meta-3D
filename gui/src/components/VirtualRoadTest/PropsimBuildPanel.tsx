import { useState } from 'react'
import { Alert, Button, FileInput, Group, NumberInput, Select, Stack, Text } from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import client from '../../api/client'
import type { Choice } from "./TestChannelPicker"
import type { Scene } from './ProjectPreparation'
import { useTestChannelLibrary } from './useTestChannelLibrary'

type Option = {id:string; name:string}
type Plan = { target:{pending?:string;model_id?:string;connection_id?:string};handoff_sha256:string; routes:{file:string;input:string|number;output:string|number;rx_reference_plane:string}[]
  calibration_notes:string[]; configuration:{id:string;name:string}; compensation:string }
async function issue(error:unknown) {
  if (isAxiosError(error)) {
    const data = error.response?.data
    if (data instanceof Blob) {
      try { return JSON.parse(await data.text()).detail ?? '资料下载失败。' } catch { return '资料下载失败。' }
    }
    if (typeof data?.detail==='string') return data.detail
  }
  return error instanceof Error ? error.message : '无法完成操作，请重试。'
}

export function PropsimBuildPanel({scene,lab,onReturned,onPrepare}: {scene:Scene;lab:string;onReturned?:()=>void;onPrepare?:(choice:Choice)=>void}) {
  const [topology,setTopology] = useState<string|null>(null)
  const [bandwidth,setBandwidth] = useState<string|number>('')
  const [assetId,setAsset] = useState<string|null>(null)
  const [receipt,setReceipt] = useState<File|null>(null)
  const [error,setError] = useState('')
  const [downloaded,setDownloaded] = useState(false)
  const cache=useQueryClient()
  const library=useTestChannelLibrary(null)
  const conducted=scene.mode==='conducted'
  const options=useQuery({queryKey:['project-build-wirings',lab],enabled:conducted,
    queryFn:async()=>(await client.get<{topologies:Option[]}>('/road-test/conducted/options')).data})
  const scope={source_sha256:scene.source_sha256,version:scene.version,lab_id:lab,topology_id:conducted?topology:null,bandwidth_mhz:bandwidth}
  const base='/road-test/propsim-build'
  const plan=useMutation({mutationFn:async()=>(await client.post<Plan>(base+'/preview',scope)).data,
    onMutate:()=>setError(''),onError:async(e)=>setError(await issue(e))})
  const download=useMutation({mutationFn:async()=>{
    const response=await client.post<Blob>(base+'/download',{...scope,handoff_sha256:plan.data?.handoff_sha256},{responseType:'blob'})
    const url=URL.createObjectURL(response.data)
    const a=document.createElement('a'); a.href=url; a.download='PROPSIM-'+scene.mode+'-'+scene.version.slice(0,12)+'.zip'
    document.body.appendChild(a);a.click();a.remove();window.setTimeout(()=>URL.revokeObjectURL(url),10000)
  },onSuccess:()=>setDownloaded(true),onMutate:()=>setError(''),onError:async(e)=>setError(await issue(e))})
  const back=useMutation({mutationFn:async()=>{
    if (!receipt || !assetId || receipt.size>1024*1024) throw Error('请选择构建结果清单及已扫描的设备文件。')
    const result=JSON.parse(await receipt.text())
    if(result?.status==='failed'){
      if(result.handoff_sha256!==plan.data?.handoff_sha256)throw Error('失败记录属于其他构建资料，请核对回执。')
      const reason=String(result.reason??'').trim()
      if(!reason)throw Error('厂商标记构建失败，但缺少原因。请查看原始构建日志。')
      sessionStorage.setItem('propsim-failure:'+result.handoff_sha256,reason)
      throw Error('PROPSIM 构建失败：'+reason+'。请修正后重新提交构建结果。')
    }
    return (await client.post(base+'/return',{scope,handoff_sha256:plan.data?.handoff_sha256,asset_id:assetId,result})).data
  },onSuccess:async()=>{await cache.invalidateQueries({queryKey:['vrt-test-channels']});onReturned?.()},
    onMutate:()=>setError(''),onError:async(e)=>setError(await issue(e))})
  const busy=plan.isPending || download.isPending || back.isPending
  const reset=()=>{plan.reset();download.reset();back.reset();setDownloaded(false);setError('')}
  return <details><summary>为所选实验室准备 PROPSIM 构建资料</summary><Stack gap="xs" mt="xs">
    {conducted && <Select label="构建使用的传导接线" disabled={busy} value={topology}
      data={(options.data?.topologies ?? []).map(t=>({value:t.id,label:t.name}))} onChange={v=>{reset();setTopology(v)}}/>}
    <NumberInput label="本次构建带宽（MHz）" value={bandwidth} disabled={busy}
      onChange={v=>{reset();setBandwidth(v)}} min={0.001}/>
    <Button loading={plan.isPending} disabled={busy || (conducted&&!topology) || !(Number(bandwidth)>0)}
      onClick={()=>plan.mutate()}>核对波形、实验室接线和校准范围</Button>
    {options.isError && <Alert color="orange">读取传导接线失败。<Button variant="subtle" onClick={()=>options.refetch()}>重试</Button></Alert>}
    {error && <Alert color="red">{error}</Alert>}
    {plan.data && <>
      <Text>{plan.data.configuration.name} · {plan.data.routes.length} 路波形 · 待 PROPSIM 构建</Text>
      {plan.data.target.pending && <Alert color="orange">目标 F64 待核对：{plan.data.target.pending}。可以下载构建资料，登记设备文件前须确认仪器绑定。</Alert>}
      {sessionStorage.getItem('propsim-failure:'+plan.data.handoff_sha256) && !back.isSuccess && <Text>本次会话保留的构建失败原因：{sessionStorage.getItem('propsim-failure:'+plan.data.handoff_sha256)}</Text>}
      <Text>{plan.data.compensation}</Text>
      {plan.data.calibration_notes.map(x=><Text key={x}>{x}</Text>)}
      <details><summary>查看逐路连接器对照</summary>{plan.data.routes.map(r=><Text size="sm" key={r.file}>{r.file} · 输入口 {r.input} → 输出口 {r.output} · {r.rx_reference_plane}</Text>)}</details>
      <Button disabled={busy} onClick={()=>download.mutate()}>下载 PROPSIM 构建资料</Button>
      {downloaded && <Text>已提供构建资料。请在 PROPSIM 中完成构建，再登记实际生成的设备工程。</Text>}
      <details><summary>登记已有构建结果并返回测试准备</summary><Stack>
        <Select label="已扫描的设备文件" value={assetId} onChange={setAsset}
          data={(library.data?.channels ?? []).filter(x=>x.kind==='smu'&&x.sha256).map(x=>({value:x.id,label:x.name+' · '+x.sha256?.slice(0,12)}))}/>
        <FileInput label="PROPSIM 构建结果与配套文件清单" accept=".json" value={receipt} onChange={setReceipt}/>
        <Group><Button disabled={busy || !receipt || !assetId} onClick={()=>back.mutate()}>核对并登记构建结果</Button></Group>
        {back.isSuccess && <><Text>已登记设备文件与配套文件，当前工程可返回准备测试。</Text>
          {onPrepare && <Button onClick={()=>onPrepare({id:'smu:'+back.data.asset_id+':'+back.data.asset_sha256,mode:scene.mode,scenarioId:null,configurationKey:back.data.configuration_key,sourceVersion:scene.version})}>用刚登记的设备工程准备测试</Button>}</>}
      </Stack></details>
    </>}
  </Stack></details>
}
