import { useState } from 'react'
import { Button, Group, Checkbox, NumberInput, Select, Stack, Text, TextInput } from '@mantine/core'
import type { ConductedPreparation, ConductedTestSettings } from '../../types/roadTest'

import { trafficOptions } from './roadTraffic'

export function ConductedBusinessSettings({settings, preset, frequency, onChange, mockOnly}: {
  settings?: ConductedTestSettings | null
  frequency?: number | null
  preset: ConductedPreparation['scenario_snapshot']
  onChange: (value: ConductedTestSettings | null) => void
  mockOnly: boolean
}) {
  const [metric, setMetric] = useState<string | null>(null)
  const [target, setTarget] = useState<number | string>('')
  const metrics = [{value:'throughput',label:'吞吐量',unit:'Mbps'}, {value:'latency',label:'时延',unit:'ms'},
    {value:'bler',label:'误块率',unit:'%'}, {value:'rsrp',label:'参考信号接收功率',unit:'dBm'},
    {value:'sinr',label:'信号与干扰加噪声比',unit:'dB'}, {value:'handover_success_rate',label:'切换成功率',unit:'%'}]
  const selected = metrics.find(item=>item.value === metric)
  const cmw = settings?.traffic.type === 'cmw_dl_throughput'
  const update = onChange
  return <Stack gap="xs">
    <Checkbox label="调整本次网络、终端、业务和指标" checked={!!settings} onChange={e => {
      if (e.currentTarget.checked && preset?.traffic) update({traffic: {...preset.traffic}, kpi_definitions: preset.kpi_definitions})
      else onChange(null)
    }}/>
    <Text size="sm">业务和指标单独填写的工作点、业务和指标优先于本次场景参数。模拟采样不参与正式判定。</Text>
    {settings && <>
      <Select label="本次基站协议" clearable placeholder="沿用场景预设" value={settings.expected_network ?? null}
        data={[{value:'5G_NR',label:'5G NR'},{value:'LTE',label:'4G LTE'},{value:'C-V2X',label:'蜂窝车联网'}]}
        onChange={v=>{
          const next = v==='5G_NR'||v==='LTE'||v==='C-V2X'?v:null
          const effective = next ?? preset?.network?.type
          if (effective !== 'LTE') {
            update({
              ...settings,
              expected_network: next,
              source_test_case_id: null,
              source_execution_id: null,
              lte_transmission_mode: null,
              lte_uldl_configuration: null,
              lte_special_subframe: null,
              lte_rmc_version: null,
              ...(settings.traffic?.type === 'cmw_dl_throughput'
                ? {
                    traffic: preset?.traffic ? { ...preset.traffic } : { type: 'ftp', direction: 'DL' },
                    kpi_definitions: preset?.kpi_definitions ?? [],
                  }
                : {}),
            })
          } else {
            update({ ...settings, expected_network: next })
          }
        }}/>
      <TextInput label="本次频段" placeholder={preset?.network?.band} value={settings.band ?? ''}
        onChange={e=>update({...settings,band:e.currentTarget.value.trim() || null})}/>
      <NumberInput label="本次带宽（MHz）" min={0} error={settings.bandwidth_mhz != null && settings.bandwidth_mhz <= 0 ? '带宽必须大于零。' : undefined} placeholder={String(preset?.network?.bandwidth_mhz ?? '')}
        value={settings.bandwidth_mhz ?? ''} onChange={v=>update({...settings,bandwidth_mhz:typeof v==='number'?v:null})}/>
      <NumberInput label="中心频率（MHz）" min={0} error={settings.center_frequency_mhz != null && settings.center_frequency_mhz <= 0 ? '中心频率必须大于零。' : undefined} placeholder={frequency == null ? '请输入中心频率' : String(frequency)}
        value={settings.center_frequency_mhz ?? ''} onChange={v=>update({...settings,center_frequency_mhz:typeof v==='number'?v:null})}/>
      {(settings.expected_network ?? preset?.network?.type) === 'LTE' && <>
        <Checkbox
          label="本次改为测量 CMW500 仪表下行吞吐（不运行 FTP）"
          checked={cmw}
          onChange={e => {
            if (e.currentTarget.checked) {
              update({
                ...settings,
                expected_network: 'LTE',
                traffic: { type: 'cmw_dl_throughput', direction: 'DL' },
                kpi_definitions: [],
              })
            } else {
              update({
                ...settings,
                source_test_case_id: null,
                source_execution_id: null,
                lte_transmission_mode: null,
                lte_uldl_configuration: null,
                lte_special_subframe: null,
                lte_rmc_version: null,
                traffic: preset?.traffic ? { ...preset.traffic } : { type: 'ftp', direction: 'DL' },
                kpi_definitions: preset?.kpi_definitions ?? [],
              })
            }
          }}
        />
        <NumberInput label="CMW500 下行参考信号功率（RS-EPRE，dBm）" description="填写校准记录中的设备设置，不是整带宽功率或线缆端口实测功率。"
          value={settings.lte_rs_epre_dbm ?? ''} onChange={v=>update({...settings,lte_rs_epre_dbm:typeof v==='number'?v:null})}/>
        <NumberInput label="每个独立吞吐测量窗口的 LTE 子帧数" min={100} max={400000} allowDecimal={false}
          value={settings.lte_window_subframes ?? ''} onChange={v=>update({...settings,lte_window_subframes:typeof v==='number'?v:null})}/>
        <Select
          label="LTE 传输模式"
          description="LTE B41 两发两收传导诊断直接填写，不需要依赖历史成功执行。"
          clearable
          allowDeselect={false}
          placeholder="请选择传输模式（当前支持 TM3）"
          value={settings.lte_transmission_mode ?? null}
          data={[{ value: 'TM3', label: 'TM3（开环空间复用）' }]}
          onChange={v => update({ ...settings, lte_transmission_mode: v === 'TM3' ? 'TM3' : null })}
        />
        <Select
          label="LTE TDD 上下行子帧配置（0–6）"
          clearable
          allowDeselect={false}
          placeholder="请选择上下行子帧配置"
          value={settings.lte_uldl_configuration == null ? null : String(settings.lte_uldl_configuration)}
          data={[0, 1, 2, 3, 4, 5, 6].map(n => ({ value: String(n), label: `配置 ${n}` }))}
          onChange={v => update({ ...settings, lte_uldl_configuration: v == null ? null : Number(v) })}
        />
        <Select
          label="LTE TDD 特殊子帧配置（0–7）"
          clearable
          allowDeselect={false}
          placeholder="请选择特殊子帧配置"
          value={settings.lte_special_subframe == null ? null : String(settings.lte_special_subframe)}
          data={[0, 1, 2, 3, 4, 5, 6, 7].map(n => ({ value: String(n), label: `配置 ${n}` }))}
          onChange={v => update({ ...settings, lte_special_subframe: v == null ? null : Number(v) })}
        />
        <Select
          label="参考测量信道版本（RMC 版本）"
          description="20 MHz 带宽必填（0 或 1）；其他带宽请留空。"
          clearable
          allowDeselect={false}
          placeholder="20 MHz 时请选择 0 或 1"
          value={settings.lte_rmc_version == null ? null : String(settings.lte_rmc_version)}
          data={[{ value: '0', label: '版本 0' }, { value: '1', label: '版本 1' }]}
          onChange={v => update({ ...settings, lte_rmc_version: v == null ? null : Number(v) })}
        />
      </>}
      <TextInput label="终端协议配置（仅记录）" maxLength={120} placeholder={preset?.network?.terminal_protocol} value={settings.terminal_protocol ?? ''}
        onChange={e=>update({...settings,terminal_protocol:e.currentTarget.value || null})}/>
      {cmw ? <Text>本次测量：CMW500 仪表下行吞吐（Mbps）；不发起 FTP 文件传输。取消本次设置可恢复场景业务。</Text> : <>
      <Select label="业务类型" value={settings.traffic.type}
        data={trafficOptions}
        onChange={type=>type && update({...settings, traffic:{...settings.traffic,type}})}/>
      <NumberInput label="业务目标速率（Mbps）" min={0} value={settings.traffic.data_rate_mbps ?? ''}
        onChange={v=>update({...settings,traffic:{...settings.traffic,data_rate_mbps:typeof v === 'number'?v:null}})}/>
      </>}
      {(settings.kpi_definitions ?? []).map((item,index)=><NumberInput key={index}
        label={`指标 ${item.kpi_type} 的目标（${item.unit}）`} value={item.target_value}
        onChange={v=>typeof v === 'number' && update({...settings,kpi_definitions:settings.kpi_definitions?.map((k,i)=>i===index?{...k,target_value:v}:k)})}/>)}
      {!cmw && <Group align="end">
        <Select label="新增指标" clearable data={metrics.filter(item=>!settings.kpi_definitions?.some(k=>k.kpi_type===item.value))}
          value={metric} onChange={v=>{setMetric(v);setTarget('')}}/>
        {selected && <NumberInput label={'目标值（'+selected.unit+'）'} value={target} onChange={setTarget}/>}
        <Button variant="light" disabled={!selected || typeof target !== 'number'} onClick={()=>{
          if (!selected || typeof target !== 'number') return
          update({...settings,kpi_definitions:[...(settings.kpi_definitions ?? []),{kpi_type:selected.value,target_value:target,unit:selected.unit}]})
          setMetric(null);setTarget('')
        }}>添加指标</Button>
      </Group>}
      {(mockOnly || settings.playback_seconds != null) && <NumberInput label="从起点开始模拟播放的秒数（留空播完整段）" min={0}
        error={settings.playback_seconds != null && settings.playback_seconds <= 0 ? '播放秒数必须大于零。' : undefined}
        value={settings.playback_seconds ?? ''} onChange={v=>update({...settings,playback_seconds:typeof v==='number'?v:null})}/>}
    </>}
  </Stack>
}
