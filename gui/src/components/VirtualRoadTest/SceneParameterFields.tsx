import { useState } from 'react'
import {
  Button,
  Group,
  NumberInput,
  Select,
  Stack,
  TagsInput,
  Text,
  TextInput,
  Textarea,
} from '@mantine/core'
import { trafficOptions } from './roadTraffic'
import type { RoadTestScenario } from '../../types/roadTest'

type Row = Record<string, any>
type Field = {
  key: string
  label: string
  choices?: string[]
  number?: boolean
  json?: boolean
}
const num = (key: string, label: string): Field => ({
  key,
  label,
  number: true,
})
const str = (key: string, label: string): Field => ({ key, label })
const options = (key: string, label: string, choices: string[]): Field => ({
  key,
  label,
  choices,
})
const position = [
  num('position.lat', '纬度（°）'),
  num('position.lon', '经度（°）'),
  num('position.alt', '海拔（米）'),
]
const stations = [
  str('bs_id', '基站编号'),
  str('name', '基站名称'),
  ...position,
  num('tx_power_dbm', '发射功率（dBm）'),
  num('antenna_height_m', '天线高度（米）'),
  str('antenna_config', '天线配置'),
  num('azimuth_deg', '方位角（°）'),
  num('tilt_deg', '下倾角（°）'),
]
const waypoints = [
  num('time_s', '航点时刻（秒）'),
  ...position,
  num('velocity.speed_kmh', '车速（km/h）'),
  num('velocity.heading_deg', '航向（°）'),
]
const metrics = [
  options('kpi_type', '指标种类', [
    'throughput',
    'latency',
    'bler',
    'rsrp',
    'sinr',
    'handover_success_rate',
  ]),
  str('unit', '单位'),
  num('target_value', '目标值'),
  num('percentile', '百分位'),
  num('threshold_min', '下限'),
  num('threshold_max', '上限'),
]
const events: Record<string, Field[]> = {
  handover: [
    str('source_cell_id', '原小区'),
    str('target_cell_id', '目标小区'),
    options('handover_type', '切换类型', [
      'intra-freq',
      'inter-freq',
      'inter-rat',
    ]),
  ],
  beam_switch: [
    num('source_beam_id', '原波束编号'),
    num('target_beam_id', '目标波束编号'),
    str('reason', '切换原因'),
  ],
  rf_impairment: [
    options('impairment_type', '影响类型', [
      'signal_loss',
      'interference',
      'fading',
    ]),
    num('duration_s', '持续时间（秒）'),
    num('severity_db', '影响幅度（dB）'),
  ],
  traffic_burst: [
    options(
      'traffic_type',
      '突发业务类型',
      trafficOptions.map((o) => o.value),
    ),
    num('data_volume_mb', '数据量（MB）'),
    num('duration_s', '持续时间（秒）'),
  ],
}
const labels: Record<string, string> = {
  DL: '下行',
  UL: '上行',
  BOTH: '双向',
  urban_canyon: '城市峡谷',
  urban_street: '城市街道',
  highway: '高速公路',
  tunnel: '隧道',
  parking_lot: '停车场',
  rural: '乡村',
  clear: '晴',
  rain: '雨',
  fog: '雾',
  snow: '雪',
  low: '低',
  medium: '中',
  high: '高',
  handover: '小区切换',
  beam_switch: '波束切换',
  rf_impairment: '射频损伤',
  traffic_burst: '突发业务',
  throughput: '吞吐率',
  latency: '时延',
  bler: '误块率',
  rsrp: '参考信号接收功率',
  sinr: '信号与干扰加噪声比',
  handover_success_rate: '切换成功率',
  'intra-freq': '同频',
  'inter-freq': '异频',
  'inter-rat': '跨制式',
  signal_loss: '信号衰减',
  interference: '干扰',
  fading: '衰落',
  Custom: '自定义',
  ...Object.fromEntries(trafficOptions.map((o) => [o.value, o.label])),
}

// 未规定内部结构的障碍物和自定义射线矩阵，按原格式保留。
function StructuredValue({
  field,
  value,
  onChange,
}: {
  field: Field
  value: unknown
  onChange: (v: unknown) => void
}) {
  const [text, setText] = useState(
    value == null ? '' : JSON.stringify(value, null, 2),
  )
  const [error, setError] = useState('')
  return (
    <Textarea
      label={field.label}
      autosize
      minRows={2}
      value={text}
      error={error}
      onChange={(e) => {
        const input = e.currentTarget,
          next = input.value
        setText(next)
        try {
          const parsed = next.trim() ? JSON.parse(next) : null
          if (
            parsed !== null &&
            (field.key === 'obstructions'
              ? !Array.isArray(parsed)
              : typeof parsed !== 'object' || Array.isArray(parsed))
          )
            throw Error()
          onChange(parsed)
          setError('')
          input.setCustomValidity('')
        } catch {
          const message = '请核对 JSON 格式和数据类型。'
          setError(message)
          input.setCustomValidity(message)
        }
      }}
    />
  )
}

function Fields({
  row,
  fields,
  update,
}: {
  row: Row
  fields: Field[]
  update: (next: Row) => void
}) {
  return (
    <>
      {fields.map((field) => {
        const [key, sub] = field.key.split('.')
        const value = sub ? row[key]?.[sub] : row[key]
        const set = (v: unknown) => {
          if (key === 'event_type' && v !== row.event_type) {
            update({event_type:v, trigger_time_s:row.trigger_time_s, description:row.description})
          } else if (key === 'channel_type' && v !== row.channel_type) {
            update({channel_type:v, timestamp_s:row.timestamp_s, duration_s:row.duration_s})
          } else {
            update({ ...row, [key]: sub ? { ...row[key], [sub]: v } : v })
          }
        }
        if (field.json)
          return (
            <StructuredValue
              key={key}
              field={field}
              value={value}
              onChange={set}
            />
          )
        if (field.choices)
          return (
            <Select
              key={field.key}
              label={field.label}
              value={value ?? null}
              data={field.choices.map((value) => ({
                value,
                label: labels[value] ?? value,
              }))}
              onChange={(v) => v && set(v)}
            />
          )
        if (field.number)
          return (
            <NumberInput
              key={field.key}
              label={field.label}
              value={value ?? ''}
              onChange={(v) => set(typeof v === 'number' ? v : undefined)}
            />
          )
        return (
          <TextInput
            key={field.key}
            label={field.label}
            value={value ?? ''}
            onChange={(e) => set(e.currentTarget.value)}
          />
        )
      })}
    </>
  )
}

function Rows({
  title,
  rows,
  fields,
  add,
  update,
}: {
  title: string
  rows: Row[]
  fields: (r: Row) => Field[]
  add: () => Row
  update: (rows: Row[]) => void
}) {
  const [index, setIndex] = useState(0)
  const [removals, setRemovals] = useState(0)
  const current = Math.min(index, rows.length - 1)
  const row = rows[current]
  return (
    <details>
      <summary>
        {title}（{rows.length}）
      </summary>
      <Stack mt="xs">
        <Group>
          <Select
            label={'选择' + title}
            value={row ? String(current) : null}
            data={rows.map((r, i) => ({
              value: String(i),
              label: [
                String(i + 1),
                r.name ||
                  labels[r.event_type] ||
                  labels[r.kpi_type] ||
                  r.standard_model,
              ]
                .filter(Boolean)
                .join(' · '),
            }))}
            onChange={(v) => v !== null && setIndex(Number(v))}
          />
          <Button
            type="button"
            variant="light"
            onClick={() => {
              update([...rows, add()])
              setIndex(rows.length)
            }}
          >
            添加{title}
          </Button>
          {row && (
            <Button
              type="button"
              variant="subtle"
              color="red"
              onClick={() => { setRemovals(n=>n+1); update(rows.filter((_, i) => i !== current)) }}
            >
              移除所选{title}
            </Button>
          )}
        </Group>
        {row && (
          <Fields
            key={current + "/" + removals}
            row={row}
            fields={fields(row)}
            update={(next) =>
              update(rows.map((r, i) => (i === current ? next : r)))
            }
          />
        )}
      </Stack>
    </details>
  )
}

export function SceneParameterFields({
  draft,
  change,
  simple,
}: {
  draft: Partial<RoadTestScenario>
  change: (patch: Partial<RoadTestScenario>) => void
  simple: boolean
}) {
  const network = draft.network!,
    traffic = draft.traffic,
    environment = draft.environment!,
    route = draft.route!
  const center = draft.step_configuration?.network_config?.frequency_mhz
  return (
    <>
      <TagsInput
        label="场景标签"
        value={draft.tags ?? []}
        onChange={(tags) => change({ tags })}
      />
      <details open>
        <summary>网络和终端</summary>
        <Stack mt="xs">
          <Fields
            row={network}
            fields={[
              options('type', '网络制式', ['5G_NR', 'LTE', 'C-V2X']),
              str('band', '频段'),
              num('bandwidth_mhz', '带宽（MHz）'),
              options('duplex_mode', '双工方式', ['TDD', 'FDD']),
              num('scs_khz', '子载波间隔（kHz）'),
              str('terminal_protocol', '终端协议说明（仅记录）'),
            ]}
            update={(v) => change({ network: v as typeof network })}
          />
          <NumberInput
            label="场景中心频率（MHz）"
            value={center ?? ''}
            min={0}
            onChange={(v) =>
              change({
                step_configuration: {
                  ...draft.step_configuration,
                  network_config: {
                    ...draft.step_configuration?.network_config,
                    frequency_mhz: typeof v === 'number' ? v : null,
                  },
                } as RoadTestScenario['step_configuration'],
              })
            }
          />
        </Stack>
      </details>
      <details>
        <summary>业务和指标</summary>
        <Stack mt="xs">
          <Fields
            row={traffic}
            fields={[
              options(
                'type',
                '默认业务',
                trafficOptions.map((o) => o.value),
              ),
              options('direction', '业务方向', ['DL', 'UL', 'BOTH']),
              num('data_rate_mbps', '目标速率（Mbps）'),
              num('packet_size_bytes', '包长（字节）'),
              num('inter_arrival_ms', '发包间隔（毫秒）'),
            ]}
            update={(traffic) => change({ traffic })}
          />
          <Rows
            title="指标"
            rows={draft.kpi_definitions ?? []}
            fields={() => metrics}
            add={() => ({
              kpi_type: 'throughput',
              unit: 'Mbps',
              target_value: 0,
            })}
            update={(rows) =>
              change({
                kpi_definitions: rows as RoadTestScenario['kpi_definitions'],
              })
            }
          />
        </Stack>
      </details>
      <Rows
        title="基站"
        rows={draft.base_stations ?? []}
        fields={() => stations}
        add={() => ({
          bs_id: '',
          name: '',
          position: { lat: 0, lon: 0, alt: 0 },
          antenna_config: '',
          antenna_height_m: 0,
          azimuth_deg: 0,
          tilt_deg: 0,
        })}
        update={(rows) =>
          change({ base_stations: rows as RoadTestScenario['base_stations'] })
        }
      />
      <details>
        <summary>仿真环境和信道变化</summary>
        <Stack mt="xs">
          <Fields
            row={environment}
            fields={[
              options('type', '环境类型', [
                'urban_canyon',
                'urban_street',
                'highway',
                'tunnel',
                'parking_lot',
                'rural',
              ]),
              options('weather', '天气', ['clear', 'rain', 'fog', 'snow']),
              options('traffic_density', '车流密度', ['low', 'medium', 'high']),
              {
                key: 'obstructions',
                label: '自定义障碍物（JSON 数组）',
                json: true,
              },
            ]}
            update={(v) => change({ environment: v as typeof environment })}
          />
          <Rows
            title="信道快照"
            rows={environment.channel_snapshots}
            add={() => ({
              timestamp_s: 0,
              duration_s: 1,
              channel_type: '3GPP',
              standard_model: 'CDL-C',
            })}
            fields={(r) => [
              num('timestamp_s', '开始时刻（秒）'),
              num('duration_s', '持续时间（秒）'),
              options('channel_type', '快照来源', ['3GPP', 'Custom']),
              r.channel_type === 'Custom'
                ? {
                    key: 'custom_matrix_config',
                    label: '自定义射线矩阵（JSON 对象）',
                    json: true,
                  }
                : options('standard_model', '标准模型', [
                    'UMa',
                    'UMi',
                    'RMa',
                    'InH',
                    'CDL-A',
                    'CDL-B',
                    'CDL-C',
                    'CDL-D',
                    'CDL-E',
                    'TDL-A',
                    'TDL-B',
                    'TDL-C',
                  ]),
            ]}
            update={(rows) =>
              change({
                environment: {
                  ...environment,
                  channel_snapshots:
                    rows as typeof environment.channel_snapshots,
                },
              })
            }
          />
        </Stack>
      </details>
      <Rows
        title="场景事件"
        rows={draft.events ?? []}
        add={() => ({
          event_type: 'handover',
          trigger_time_s: 0,
          handover_type: 'intra-freq',
        })}
        fields={(r) => [
          options('event_type', '事件类型', Object.keys(events)),
          num('trigger_time_s', '触发时刻（秒）'),
          str('description', '事件说明'),
          ...(events[r.event_type] ?? []),
        ]}
        update={(events) => change({ events })}
      />
      {route.type === 'generated' && (
        <details>
          <summary>软件路线与航点</summary>
          <Stack mt="xs">
            <Fields
              row={route}
              fields={[
                str('description', '路线说明'),
                ...(simple
                  ? []
                  : [
                      num('duration_s', '软件路线时长（秒）'),
                      num('total_distance_m', '软件路线距离（米）'),
                    ]),
              ]}
              update={(r) => change({ route: r as typeof route })}
            />
            <Rows
              title="航点"
              rows={route.waypoints}
              fields={() => waypoints}
              add={() => ({
                time_s: 0,
                position: { lat: 0, lon: 0, alt: 0 },
                velocity: { speed_kmh: 0, heading_deg: 0 },
              })}
              update={(rows) =>
                change({
                  route: {
                    ...route,
                    waypoints: rows as typeof route.waypoints,
                  },
                })
              }
            />
          </Stack>
        </details>
      )}
      <Text size="xs">
        基站和环境描述仿真场景。设备工程的端口、波形及实测校准在准备测试时核对。
      </Text>
    </>
  )
}
