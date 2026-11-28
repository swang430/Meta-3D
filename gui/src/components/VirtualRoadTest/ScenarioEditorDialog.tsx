import { useEffect, useState } from 'react'
import { Alert, Button, Group, Modal, NumberInput, Select, Stack, Text, Textarea, TextInput } from '@mantine/core'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import { createScenario, fetchScenarioForEdit, updateScenario } from '../../api/roadTestService'
import { ScenarioCategory, type RoadTestScenario, type ScenarioSummary } from '../../types/roadTest'

const categories = [
  ['standard', '标准'], ['functional', '功能'], ['performance', '性能'],
  ['environment', '环境'], ['extreme', '极端'], ['custom', '自定义'],
].map(([value, label]) => ({ value, label }))

function Editor({ initial, onClose }: { initial?: {scene: RoadTestScenario; revision: string}; onClose: () => void }) {
  const [original] = useState(initial)
  const scene = original?.scene
  const cache = useQueryClient()
  const route = scene?.route
  const snapshots = scene?.environment?.channel_snapshots ?? []
  const singleModel = snapshots.length === 1 && snapshots[0].channel_type === '3GPP'
    && snapshots[0].timestamp_s === 0 && snapshots[0].duration_s === route?.duration_s
  const simple = !scene || (route?.type === 'generated' && !route.waypoints.length
    && !scene.events?.length && (!snapshots.length || singleModel))
  const initialSpeed = route && route.duration_s > 0 ? route.total_distance_m * 3.6 / route.duration_s : 50
  const [name, setName] = useState(scene?.name ?? '')
  const [description, setDescription] = useState(scene?.description ?? '')
  const [category, setCategory] = useState<ScenarioCategory>(scene?.category ?? 'custom')
  const [speed, setSpeed] = useState<number | string>(initialSpeed)
  const [duration, setDuration] = useState<number | string>(route?.duration_s ?? 60)
  const distance = typeof speed === 'number' && speed >= 0 && typeof duration === 'number' && duration > 0
    ? speed * duration / 3.6 : null
  const save = useMutation({
    mutationFn: async () => {
      const patch: Partial<RoadTestScenario> = {}
      if (!scene || scene.name !== name.trim()) patch.name = name.trim()
      if (!scene || (scene.description ?? '') !== description) patch.description = description
      if (!scene || scene.category !== category) patch.category = category
      if (simple) {
        if (distance === null || typeof duration !== 'number') throw Error('请填写有效的车速和时长。')
        if (!scene || duration !== route?.duration_s || speed !== initialSpeed)
          patch.route = { ...route, type: 'generated', waypoints: [], duration_s: duration, total_distance_m: distance }
        if (!scene) patch.environment = {type:'urban_street', weather:'clear', traffic_density:'medium', channel_snapshots:[]}
        else if (scene.environment && singleModel && duration !== route?.duration_s)
          patch.environment = {...scene.environment, channel_snapshots:[{...snapshots[0], duration_s:duration}]}
      }
      if (original) return updateScenario(original.scene.id, patch, original.revision)
      return createScenario({...patch, source:'custom', tags:['软件模拟预设'], base_stations:[],
        network:{type:'5G_NR', band:'n78', bandwidth_mhz:100, duplex_mode:'TDD', scs_khz:30},
        traffic:{type:'ftp', direction:'DL'}, kpi_definitions:[]})
    },
    onSuccess: async result => {
      cache.setQueryData(['scenario-detail', result.id], result)
      await cache.invalidateQueries({queryKey:['scenarios']})
      onClose()
    },
  })
  const detail = isAxiosError(save.error) && save.error.response?.data?.detail
  return <Stack>
    <TextInput label="场景名称" required value={name} onChange={e=>setName(e.currentTarget.value)}/>
    <Textarea label="场景说明" value={description} onChange={e=>setDescription(e.currentTarget.value)}/>
    <Select label="分类" value={category} data={categories} onChange={v=>v && setCategory(v as ScenarioCategory)}/>
    <Text fw={600}>{simple ? '简化路线' : '原始轨迹（只读）'}</Text>
    {simple ? <>
      <Group grow>
        <NumberInput label="平均车速（km/h）" min={0} value={speed} onChange={setSpeed}/>
        <NumberInput label="路线时长（秒）" min={0} value={duration} onChange={setDuration}/>
      </Group>
      <Text>路线距离 {distance === null ? '请填写车速和时长' : distance.toLocaleString('zh-CN', {maximumFractionDigits:2}) + ' 米'}</Text>

    </> : <Text>航点 {route?.waypoints.length ?? '未知'} 个 · 距离 {route?.total_distance_m ?? '未知'} 米 · 时长 {route?.duration_s ?? '未知'} 秒</Text>}
    {!scene && <Text size="sm">简化路线仅保存车速、时长和距离。逐点回放需要带航点的路线。准备测试时可调整默认的 5G NR、n78、100 MHz 和下行文件传输业务。</Text>}
    {save.error && <Alert color="red">{typeof detail === 'string' ? detail : save.error.message}</Alert>}
    <Group justify="end"><Button variant="default" onClick={onClose}>取消</Button>
      <Button loading={save.isPending} disabled={!name.trim() || (simple && distance === null)} onClick={()=>save.mutate()}>
        {scene?.source === 'standard' ? '另存为自定义场景' : '保存场景'}
      </Button></Group>
  </Stack>
}

function ExistingSceneEditor({ id, onClose }: { id: string; onClose: () => void }) {
  const [initial, setInitial] = useState<Awaited<ReturnType<typeof fetchScenarioForEdit>>>()
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let open = true
    fetchScenarioForEdit(id).then(
      result => { if (open) setInitial(result) },
      () => { if (open) setFailed(true) },
    )
    return () => { open = false }
  }, [id])
  if (initial) return <Editor initial={initial} onClose={onClose}/>
  return <Text>{failed ? '读取原始路线失败，请关闭后重试。' : '正在读取原始路线…'}</Text>
}

export function ScenarioEditorDialog({ opened, onClose, scenario }: {
  opened: boolean; onClose: () => void; scenario?: ScenarioSummary
}) {
  return <Modal opened={opened} onClose={onClose} title={scenario ? '编辑道路场景' : '新建简化路线'} size="lg">
    {opened && (scenario
      ? <ExistingSceneEditor key={scenario.id} id={scenario.id} onClose={onClose}/>
      : <Editor onClose={onClose}/>)}
  </Modal>
}
