import { formatVrtNumber } from './vrtNumber'
import { preparationError } from './preparationError'
import { useEffect, useState } from 'react'
import {
  Alert,
  Button,
  Group,
  Modal,
  NumberInput,
  Select,
  Stack,
  Text,
  Textarea,
  TextInput,
} from '@mantine/core'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import {
  createScenario,
  fetchScenarioForEdit,
  updateScenario,
} from '../../api/roadTestService'
import {
  type RoadTestScenario,
  type ScenarioCategory,
  type SceneEdits,
} from '../../types/roadTest'
import { SceneParameterFields } from './SceneParameterFields'

const categories = [
  ['standard', '标准'],
  ['functional', '功能'],
  ['performance', '性能'],
  ['environment', '环境'],
  ['extreme', '极端'],
  ['custom', '自定义'],
].map(([value, label]) => ({ value, label }))
const newScene: Partial<RoadTestScenario> = {
  name: '',
  description: '',
  category: 'custom',
  tags: ['软件模拟预设'],
  route: {
    type: 'generated',
    waypoints: [],
    duration_s: 60,
    total_distance_m: (50 * 60) / 3.6,
  },
  network: {
    type: '5G_NR',
    band: 'n78',
    bandwidth_mhz: 100,
    duplex_mode: 'TDD',
    scs_khz: 30,
  },
  traffic: { type: 'ftp', direction: 'DL' },
  environment: {
    type: 'urban_street',
    weather: 'clear',
    traffic_density: 'medium',
    channel_snapshots: [],
  },
  base_stations: [],
  events: [],
  kpi_definitions: [],
}
type SavedScene = Awaited<ReturnType<typeof fetchScenarioForEdit>>
type Trial = {
  edits?: SceneEdits | null
  apply: (edits: SceneEdits | null) => void
}

function Editor({
  initial,
  onClose,
  trial,
}: {
  initial?: SavedScene
  onClose: () => void
  trial?: Trial
}) {
  const base = initial?.scene ?? newScene
  const [draft, setDraft] = useState<Partial<RoadTestScenario>>(() => ({
    ...base,
    ...trial?.edits?.changes,
  }))
  const change = (patch: Partial<RoadTestScenario>) =>
    setDraft((prev) => ({ ...prev, ...patch }))
  const route = draft.route!
  const simple =
    route.type === 'generated' &&
    !route.waypoints.length &&
    !draft.events?.length
  const [speed, setSpeed] = useState<number | string>(() =>
    route.duration_s > 0
      ? (route.total_distance_m * 3.6) / route.duration_s
      : '',
  )
  const cache = useQueryClient()
  const save = useMutation({
    mutationFn: async () => {
      if (
        !draft.name?.trim() ||
        !draft.network?.band.trim() ||
        !(draft.network.bandwidth_mhz > 0)
      )
        throw Error('请填写场景名称、频段和大于零的带宽。')
      if (!(route.duration_s > 0) || !(route.total_distance_m >= 0))
        throw Error('路线时长须大于零，距离须为非负数。')
      if (
        draft.step_configuration?.network_config?.frequency_mhz != null &&
        !(draft.step_configuration.network_config.frequency_mhz > 0)
      )
        throw Error('中心频率须大于零。')
      const edited = {
        ...draft,
        name: draft.name.trim(),
        network: {
          ...draft.network,
          band: draft.network.band.trim(),
          terminal_protocol:
            draft.network.terminal_protocol?.trim() || undefined,
        },
      }
      const changes: Partial<RoadTestScenario> = {}
      for (const field of [
        'name',
        'description',
        'category',
        'tags',
        'network',
        'traffic',
        'route',
        'events',
        'environment',
        'base_stations',
        'kpi_definitions',
        'step_configuration',
      ] as const) {
        if (JSON.stringify(edited[field]) !== JSON.stringify(base[field]))
          Object.assign(changes, { [field]: edited[field] })
      }
      if (trial && initial) {
        trial.apply(
          Object.keys(changes).length
            ? { revision: initial.revision, changes }
            : null,
        )
        return
      }
      return initial
        ? updateScenario(initial.scene.id, changes, initial.revision)
        : createScenario(edited)
    },
    onSuccess: async (result) => {
      if (result) {
        cache.setQueryData(['scenario-detail', result.id], result)
        await Promise.all([
          cache.invalidateQueries({ queryKey: ['scenarios'] }),
          cache.invalidateQueries({ queryKey: ['vrt-test-channels'] }),
        ])
      }
      onClose()
    },
  })
  function updateRoute(seconds: number, kmh: number | string) {
    const environment = draft.environment!
    const snapshots = environment.channel_snapshots
    const followsRoute =
      snapshots.length === 1 &&
      snapshots[0].timestamp_s === 0 &&
      snapshots[0].duration_s === route.duration_s
    change({
      route: {
        ...route,
        duration_s: seconds,
        total_distance_m: typeof kmh === 'number' ? (seconds * kmh) / 3.6 : -1,
      },
      ...(followsRoute
        ? {
            environment: {
              ...environment,
              channel_snapshots: [{ ...snapshots[0], duration_s: seconds }],
            },
          }
        : {}),
    })
  }
  return (
    <form
      onInvalidCapture={(e) => {
        const field = e.target as HTMLElement
        for (let node = field.parentElement; node; node = node.parentElement)
          if (node instanceof HTMLDetailsElement) node.open = true
      }}
      onSubmit={(e) => {
        e.preventDefault()
        save.mutate()
      }}
    >
      <Stack>
        <TextInput
          required
          label="场景名称"
          value={draft.name}
          onChange={(e) => change({ name: e.currentTarget.value })}
        />
        <Textarea
          label="场景说明"
          value={draft.description ?? ''}
          onChange={(e) => change({ description: e.currentTarget.value })}
        />
        <Select
          label="分类"
          value={draft.category}
          data={categories}
          onChange={(v) => v && change({ category: v as ScenarioCategory })}
        />
        {simple ? (
          <>
            <Text fw={600}>简化路线</Text>
            <Group grow>
              <NumberInput
                label="平均车速（km/h）"
                min={0}
                value={speed}
                onChange={(v) => {
                  setSpeed(v)
                  updateRoute(route.duration_s, v)
                }}
              />
              <NumberInput
                label="路线时长（秒）"
                min={0}
                value={route.duration_s || ''}
                onChange={(v) =>
                  updateRoute(typeof v === 'number' ? v : 0, speed)
                }
              />
            </Group>
            <Text>
              路线距离{' '}
              {route.total_distance_m >= 0
                ? route.total_distance_m.toLocaleString('zh-CN', {
                    maximumFractionDigits: 2,
                  }) + ' 米'
                : '待填写'}
            </Text>
          </>
        ) : (
          route.type !== 'generated' && (
            <Text>
              原始轨迹（只读） · {route.waypoints.length} 个航点 ·{' '}
              {formatVrtNumber(route.duration_s)} 秒
            </Text>
          )
        )}
        <SceneParameterFields draft={draft} change={change} simple={simple} />
        {save.error && (
          <Alert color="red">
            {preparationError(save.error)}
          </Alert>
        )}
        <Group justify="end">
          <Button variant="default" onClick={onClose}>
            取消
          </Button>
          <Button type="submit" loading={save.isPending}>
            {trial
              ? '应用到本次测试'
              : initial?.scene.source === 'standard'
                ? '另存为自定义场景'
                : '保存场景'}
          </Button>
        </Group>
      </Stack>
    </form>
  )
}

function ExistingSceneEditor({
  id,
  onClose,
  trial,
}: {
  id: string
  onClose: () => void
  trial?: Trial
}) {
  const [initial, setInitial] = useState<SavedScene>()
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    let open = true
    fetchScenarioForEdit(id).then(
      (r) => open && setInitial(r),
      () => open && setFailed(true),
    )
    return () => {
      open = false
    }
  }, [id])
  if (initial && trial?.edits && initial.revision !== trial.edits.revision)
    return (
      <Alert color="orange">场景已更新，请关闭并清除本次修改后重新核对。</Alert>
    )
  if (initial)
    return <Editor initial={initial} onClose={onClose} trial={trial} />
  return (
    <Text>
      {failed ? '读取场景参数失败，请关闭后重试。' : '正在读取场景参数…'}
    </Text>
  )
}

export function ScenarioEditorDialog({
  opened,
  onClose,
  scenario,
  trial,
}: {
  opened: boolean
  onClose: () => void
  scenario?: { id: string }
  trial?: Trial
}) {
  return (
    <Modal
      opened={opened}
      onClose={onClose}
      title={
        trial ? '修改本次场景参数' : scenario ? '编辑道路场景' : '新建简化路线'
      }
      size="lg"
    >
      {opened &&
        (scenario ? (
          <ExistingSceneEditor
            key={scenario.id}
            id={scenario.id}
            trial={trial}
            onClose={onClose}
          />
        ) : (
          <Editor onClose={onClose} />
        ))}
    </Modal>
  )
}

export function TrialSceneSettings({
  scenario,
  edits,
  onChange,
}: {
  scenario: { id: string }
  edits?: SceneEdits | null
  onChange: (value: SceneEdits | null) => void
}) {
  const [open, setOpen] = useState(false)
  return (
    <>
      <Group>
        <Button variant="light" onClick={() => setOpen(true)}>
          修改本次场景参数
        </Button>
        {edits && (
          <Button variant="subtle" onClick={() => onChange(null)}>
            清除本次场景修改
          </Button>
        )}
      </Group>
      <ScenarioEditorDialog
        opened={open}
        onClose={() => setOpen(false)}
        scenario={scenario}
        trial={{ edits, apply: onChange }}
      />
    </>
  )
}
