import type { Choice } from './TestChannelPicker'
import { useState } from 'react'
import { Alert, Button, FileInput, Group, Select, Stack, Text } from '@mantine/core'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import client from '../../api/client'
import { useTestChannelLibrary, type DeviceConfiguration, type Mode } from './useTestChannelLibrary'
import type { Scene } from './ProjectPreparation'

type Props = {
  assetId?:string
  source?:string
  version?:string
  mode?:Mode
  onPrepare?:(choice:Choice)=>void
  onChoose?:(row:DeviceConfiguration)=>void
}

export function DeviceProjectLinks({assetId, source, version, mode, onChoose,onPrepare}: Props) {
  const library = useTestChannelLibrary(null)
  const cache = useQueryClient()
  const [configKey, selectConfig] = useState<string|null>(null)
  const [sceneKey, selectScene] = useState<string|null>(null)
  const [receipt, setReceipt] = useState<File|null>(null)
  const configs = library.data?.device_configurations ?? []
  const shown = configs.filter(row=>assetId ? row.asset_id === assetId : row.source_sha256 === source)
  const unlinked = configs.filter(row=>!row.version && (!assetId || row.asset_id === assetId) && (!mode || row.mode === mode))
  const config = unlinked.find(row=>row.configuration_key === configKey)
  const scenes: Scene[] = []
  for (const channel of library.data?.channels ?? []) {
    const p = channel.project
    if (channel.kind === 'mpdb' && p && 'version' in p && p.available && p.package_sha256 &&
        (!source || p.source_sha256 === source) && (!version || p.version === version) && (!config || p.mode === config.mode)) scenes.push(p)
  }
  const scene = scenes.find(p=>p.version === sceneKey)
  const save = useMutation({mutationFn:async () => {
    if (!config || !scene || !receipt) throw Error('请选择设备接线、波形版本以及实际构建记录。')
    if (receipt.size > 64 * 1024) throw Error('构建记录超过 64 KiB，请选择构建结果清单。')
    let record
    try { record = JSON.parse(await receipt.text()) } catch { throw Error('构建记录无法读取，请选择 JSON 格式的构建结果清单。') }
    if (!record || record.source_sha256 !== scene.source_sha256 || record.version !== scene.version ||
        record.package_sha256 !== scene.package_sha256 || record.asset_sha256 !== config.asset_sha256 ||
        record.mode !== config.mode || record.configuration_key !== config.configuration_key ||
        record.lab_id !== config.lab_id || record.asset_id !== config.asset_id || typeof record.evidence !== 'string' || !record.evidence.trim())
      throw Error('构建记录中的波形版本、设备文件、实验室配置或记录编号与本次选择不符，请核对原始记录。')
    return client.post('/road-test/device-project-origins', record)
  },onSuccess:async()=>{selectConfig(null); selectScene(null); setReceipt(null); await cache.invalidateQueries({queryKey:['vrt-test-channels']})}})
  if (library.isPending) return <Text>正在查找设备工程及接线登记…</Text>
  if (library.isError) return <Alert color="orange">设备工程目录读取失败。 <Button variant="subtle" onClick={()=>library.refetch()}>重新读取</Button></Alert>
  return <Stack gap="xs">
    <Text fw={600}>{assetId ? '此设备工程的实验室配置与来源' : '这份 MPDB 已关联的设备工程'}</Text>
    {library.data.read_errors.length > 0 && <Alert color="orange">{library.data.read_errors.join('；')} <Button variant="subtle" onClick={()=>library.refetch()}>重新读取目录</Button></Alert>}
    {!shown.length && <Text size="sm">{assetId ? '尚无可核对的实验室配置或 MPDB 来源。独立设备文件可按原有流程核对测试条件。' : '当前目录中尚未找到这份 MPDB 的设备工程登记。'}</Text>}
    {shown.map(row=><Stack gap={2} key={row.configuration_key + row.version}>
      <Text>{row.asset_name} · {row.mode === 'conducted' ? '传导' : 'OTA'} · {row.lab_name} · {row.configuration_name || '接线配置待核对'}</Text>
      <Text size="sm">{row.center_mhz ?? '待核对'} MHz · 带宽 {row.bandwidth_mhz ?? '待核对'} MHz · 设备文件 {row.asset_sha256.slice(0,12)} · 仪器连接 {row.instrument_connection_id || '待核对'}</Text>
      <Text size="sm">配置版本 {row.configuration_key.slice(0,12)} · {row.checked_at ? '补登记核对时间 '+new Date(row.checked_at).toLocaleString() : '最近核对时间未记录'}。{row.version && !row.source_available ? '来源波形当前不可读取。' : ''}本次接线和校准在准备测试时核对。</Text>
      <Text size="sm">{row.source_sha256 ? ((row.project_name || '历史来源') + ' · 波形版本 ' + row.version?.slice(0,12) + (version && row.version !== version ? '（同源的其他版本）' : '')) : '来源待核对'}{row.evidence && ' · 构建记录 ' + row.evidence}</Text>
      {onPrepare && row.configuration_id && (!source || row.source_available && (!version || row.version===version) && (!mode || mode===row.mode)) &&
        <Button onClick={()=>onPrepare({id:'smu:'+row.asset_id+':'+row.asset_sha256,mode:row.mode,scenarioId:null,configurationKey:row.configuration_key,sourceVersion:row.source_available ? row.version??undefined : undefined})}>用此实验室配置准备测试</Button>}
      {onChoose && row.source_available && (!version || version === row.version) && (!mode || mode === row.mode) &&
        <Button variant="light" onClick={()=>onChoose(row)}>{assetId ? '查看来源工程' : '查看此设备文件'}</Button>}
    </Stack>)}
    {onPrepare && source && scenes.filter(p=>(!mode || mode===p.mode) && !version).map(p=>
      <Button key={p.version} variant="subtle" onClick={()=>onPrepare({mode:p.mode,scenarioId:null,id:'mpdb:'+p.source_sha256+'/'+p.version})}>
        为所选实验室准备构建 · {p.name} · {p.version.slice(0,12)}
      </Button>)}
    {onPrepare && assetId && !onChoose && !shown.length && library.data.channels.filter(c=>c.kind==='smu'&&c.id===assetId).map(c=>
      <Button key={c.id} variant="light" onClick={()=>onPrepare({mode:c.modes[0]??'conducted',scenarioId:null,id:'smu:'+c.id+':'+(c.sha256??'')})}>查看独立设备工程的测试条件</Button>)}
    {!!unlinked.length && <details><summary>关联已有设备工程</summary><Stack mt="xs">
      <Select label="已扫描的设备文件与实验室配置" value={configKey} onChange={value=>{selectConfig(value);selectScene(null);save.reset()}}
        data={unlinked.map(row=>({value:row.configuration_key,label:[row.asset_name,row.lab_name,row.configuration_name ?? '配置待核对',row.configuration_key.slice(0,8)].join(' · ')}))}/>
      <Select label="构建时采用的波形版本" value={sceneKey} onChange={selectScene}
        data={scenes.map(p=>({value:p.version,label:p.name+' · '+p.version.slice(0,12)}))}/>
      <FileInput label="对应这次构建的结果清单" description="选择记录设备文件、波形版本、实验室接线和构建记录编号的 JSON 文件。" accept=".json" clearable value={receipt} onChange={setReceipt} />
      <Group><Button disabled={!scene || !config || !receipt} loading={save.isPending} onClick={()=>save.mutate()}>核对文件并保存来源</Button></Group>
      {save.error && <Alert color="red">{isAxiosError(save.error) && typeof save.error.response?.data?.detail === 'string' ? save.error.response.data.detail : save.error.message}</Alert>}
    </Stack></details>}
    {save.isSuccess && <Text>已保存来源登记。</Text>}
  </Stack>
}
