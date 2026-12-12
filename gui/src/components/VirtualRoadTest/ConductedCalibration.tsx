import { useEffect, useState } from 'react'
import { Alert, Button, Group, Modal, NumberInput, TextInput, Select, Stack, Table, Text } from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'
import {
  fetchConductedCalibration, fetchConductedCalibrations, registerConductedCalibration,
  previewConductedRehearsal, saveConductedRehearsal,
} from '../../api/roadTestService'
import type { ConductedCalibrationCheck, ConductedRehearsalPreview, ConductedSelection } from '../../types/roadTest'
import { preparationError } from './preparationError'

export function ConductedCalibration({ value, onSelect, disabled, onBusyChange }: {
  value: string | null
  onSelect: (id: string | null) => void
  disabled: boolean
  onBusyChange?: (busy: boolean) => void
}) {
  const cache = useQueryClient()
  const records = useQuery({ queryKey: ['vrt-calibrations'], queryFn: fetchConductedCalibrations })
  const detailQuery = useQuery({
    queryKey: ['vrt-calibration', value],
    queryFn: () => fetchConductedCalibration(value!),
    enabled: !!value,
  })
  const selected = detailQuery.data
  const [file, setFile] = useState('')
  const validName = /^[^/\\]+\.json$/.test(file.trim())
  const register = useMutation({
    mutationFn: (name: string) => registerConductedCalibration({ report_file: name.trim() }),
    onSuccess: async record => {
      await cache.invalidateQueries({ queryKey: ['vrt-calibrations'] })
      await cache.invalidateQueries({ queryKey: ['vrt-prepare'] })
      onSelect(record.id)
      setFile('')
    },
  })
  useEffect(() => {
    onBusyChange?.(register.isPending)
    return () => { onBusyChange?.(false) }
  }, [register.isPending, onBusyChange])
  const error = register.error || detailQuery.error || records.error
  const detail = isAxiosError(error) && error.response?.data?.detail
  return <Stack gap="xs">
    <Select label="逐端口校准记录" placeholder="请选择校准记录" value={value} clearable searchable
      disabled={disabled || register.isPending} onChange={onSelect}
      data={(records.data || []).map(row => ({ value: row.id, label: [row.revoked_at ? '已撤销' : '', row.report_number, row.issuer, row.id].filter(Boolean).join(' · ') }))} />
    {selected && <Stack gap={2}>
      <Text>校准签发方 {selected.issuer}</Text>
      <Text style={{ overflowWrap: 'anywhere' }}>测量原文摘要（SHA-256） {selected.evidence_sha256}</Text>
      {selected.revoked_at && <Alert color="red">该记录已撤销：{selected.revocation_reason}</Alert>}
      <Text component="a" href={`data:application/json;base64,${selected.evidence_b64}`}
        download={selected.report_file}>下载逐端口测量原文</Text>
      <Text component="a" href={`data:text/csv;base64,${selected.readings_b64}`}
        download={'仪器原始读数-' + selected.id + '.csv'}>下载仪器原始读数</Text>
    </Stack>}
    <Text>从实验室已审核目录登记已有的 JSON 报告及其引用的原始读数，不启动采集，不能登记模拟演练。</Text>
    <TextInput description="局部复校报告可引用原报告摘要，只提交重测路径的原始读数；也可在「系统校准 → 传导直连逐端口校准」统一管理、查看换线影响及撤销记录。" label="实验室已审核目录中的报告文件名" placeholder="报告编号.json" value={file}
      onChange={event => setFile(event.currentTarget.value)} disabled={disabled || register.isPending} />
    <Button variant="light" disabled={!validName || disabled} loading={register.isPending}
      onClick={() => file && register.mutate(file)}>登记已有实测校准报告</Button>
    {error && <Alert color="red">{typeof detail === 'string' ? detail : error.message}</Alert>}
  </Stack>
}

export function RehearsalDetails({ data }: { data: ConductedRehearsalPreview }) {
  return <Stack gap="xs">
    <Text>{data.frequency_mhz} MHz · 带宽 {data.bandwidth_mhz} MHz · 模拟演练，非实测，不是校准证书。</Text>
    <Text size="sm">以 0 dBm 为虚拟参考，按负线损加上 −0.10、−0.05、0、+0.05、+0.10 dB 生成五个样本。演练损耗为 0 减去样本的算术平均值，不含仿真器内部信道。</Text>
    <Table.ScrollContainer minWidth={640}><Table><Table.Thead><Table.Tr>
      {['电缆与端口', '输入来源', '给定损耗（dB）', '模拟接收样本（dBm）', '演练损耗（dB）'].map(label => <Table.Th key={label}>{label}</Table.Th>)}
    </Table.Tr></Table.Thead><Table.Tbody>{data.rows.map(r => <Table.Tr key={r.cable_id}>
      <Table.Td style={{ overflowWrap: 'anywhere' }}>{r.cable_id}<br/>{r.segment === 'tx'
        ? `基站 ${r.source_port} → 仿真器输入 ${r.target_port}`
        : `仿真器输出 ${r.source_port} → 终端 ${r.target_port}`}</Table.Td>
      <Table.Td>{{ topology: '拓扑设定', manual: '手填模拟值', missing: '未登记' }[r.source]}</Table.Td>
      <Table.Td>{r.input_loss_db ?? '缺失'}</Table.Td>
      <Table.Td>{r.samples_dbm.join('、') || '未生成'}</Table.Td>
      <Table.Td>{r.loss_db ?? '未计算'}</Table.Td>
    </Table.Tr>)}</Table.Tbody></Table></Table.ScrollContainer>
  </Stack>
}

export function ConductedRehearsal({ selection, disabled, onSelect }: {
  selection: ConductedSelection; disabled: boolean; onSelect: (id: string) => void
}) {
  const [opened, setOpened] = useState(false)
  const [existing, setExisting] = useState('')
  const [losses, setLosses] = useState<Record<string, number | string>>({})
  const preview = useMutation({
    mutationFn: async (values: Record<string, number | string>) => {
      // 保留输入中的小数点；空白不是 0。保存须复用已预览的数值。
      const losses_db = Object.fromEntries(Object.entries(values)
        .filter(([, value]) => value !== '').map(([id, value]) => [id, Number(value)]))
      const data = await previewConductedRehearsal({ selection, losses_db })
      return { data, losses_db, key: crypto.randomUUID() }
    },
  })
  const save = useMutation({ mutationFn: saveConductedRehearsal })
  const current = preview.data?.data
  const busy = preview.isPending || save.isPending
  const close = () => {
    if (busy) return
    setOpened(false)
    setExisting('')
    setLosses({})
    preview.reset()
    save.reset()
  }
  const error = save.error || preview.error
  return <>
    <Button variant="light" disabled={disabled} onClick={() => setOpened(true)}>模拟端口校准</Button>
    <Modal opened={opened} onClose={close} withCloseButton={!busy} size="xl" title="模拟端口校准">
      <Stack>
        <Text>演练为可选步骤，不连接仪器、不改接线或发射功率，不参与正式判定。只有点击保存才会建立演练记录。</Text>
        {!current && <Group align="end">
          <TextInput label="引用已有演练编号（可选）" value={existing} disabled={busy}
            onChange={event => setExisting(event.currentTarget.value.trim())} />
          <Button disabled={busy || !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(existing)}
            onClick={() => onSelect(existing)}>核对并引用已有记录</Button>
        </Group>}
        {current && !save.data && current.rows.some(row => row.source !== 'topology') && <>
          <Text>下列电缆未登记损耗。请为每根电缆填写仅用于本次演练的模拟值，然后重新预览。</Text>
          {current.rows.filter(row => row.source !== 'topology').map(row =>
            <NumberInput key={row.cable_id} label={row.cable_id + ' 本次模拟损耗（dB）'}
              disabled={busy} allowNegative={false} value={Object.hasOwn(losses, row.cable_id) ? losses[row.cable_id] : ''}
              onChange={value => setLosses(previous => ({ ...previous, [row.cable_id]: value }))} />)}
        </>}
        {current && preview.variables === losses && <RehearsalDetails data={current} />}
        {save.data && <Text style={{overflowWrap:'anywhere'}}>已保存演练记录：{save.data.id}</Text>}
        {error && <Alert color="red">{preparationError(error)}</Alert>}
        <Group>
          {!save.data && <Button loading={preview.isPending} disabled={busy}
            onClick={() => { save.reset(); preview.mutate(losses) }}>预览模拟校准</Button>}
          {preview.data && !save.data && <Button disabled={busy || !current?.complete || preview.variables !== losses}
            loading={save.isPending} onClick={() => save.mutate({
              selection, losses_db: preview.data.losses_db, preview_sha256: preview.data.data.sha256, idempotency_key: preview.data.key,
            })}>保存演练记录</Button>}
          {save.data && <Button onClick={() => onSelect(save.data.id)}>本次执行引用这条演练记录</Button>}
          <Button variant="default" disabled={busy} onClick={close}>{save.data ? '关闭，不引用' : '取消'}</Button>
        </Group>
      </Stack>
    </Modal>
  </>
}

export function CalibrationDetails({ check }: { check: ConductedCalibrationCheck }) {
  return <Stack gap="xs">
    <Text fw={600}>逐端口校准{check.applicable === true ? '适用于本次执行' : check.applicable === false ? '尚未通过核验' : '结果未知'}</Text>
    {check.report_number && <Text>报告编号 {check.report_number} · 签发方 {check.issuer} · 有效期至 {check.valid_until}</Text>}
    {check.scope && <>
      <Text>本次校准核对的中心频率 {check.scope.center_frequency_hz ?? '未知'} Hz，带宽 {check.scope.bandwidth_mhz ?? '未知'} MHz，基站小区设定功率 {check.scope.tx_power_dbm ?? '未知'} dBm。</Text>
      <Text>基站 {check.scope.base_station_id || '未知'} · 信道仿真器 {check.scope.channel_emulator_id || '未知'} · 车载设备 {check.scope.dut_id || '未知'}</Text>
    </>}
    {check.required_margin_db != null && <Text>要求的最小安全余量 {check.required_margin_db} dB</Text>}
    {check.reasons.map(message => <Text key={message} c="red">{message}</Text>)}
    {!!check.ports.length && <Table.ScrollContainer minWidth={660}><Table><Table.Thead><Table.Tr>
      {['发射 → 接收端口', '测量位置', '上游物理输出（dBm）', '电缆损耗（dB）', '实测峰值（dBm）', '不确定度（dB）', '输入上限（dBm）', '安全余量（dB）'].map(label => <Table.Th key={label}>{label}</Table.Th>)}
    </Table.Tr></Table.Thead><Table.Tbody>{check.ports.flatMap(p => (['emulator_input', 'dut_input'] as const).map(k =>
      <Table.Tr key={p.tx + '-' + p.rx + k}><Table.Td>{p.tx} → {p.rx}{p.report_sha256 && <Text size="xs">报告 {p.report_number} · {p.measured_at} · {p.report_sha256}</Text>}</Table.Td>
        <Table.Td>{k === 'emulator_input' ? '仿真器输入 ' + p.input_port : '车载设备输入 ' + p.rx}</Table.Td>
        <Table.Td>{k === 'emulator_input' ? p.base_station_output_dbm : p.emulator_output_dbm}</Table.Td>
        <Table.Td>{k === 'emulator_input' ? p.tx_cable_loss_db : p.rx_cable_loss_db}</Table.Td>
        <Table.Td>{p[k].peak_dbm}</Table.Td><Table.Td>{p[k].uncertainty_db}</Table.Td>
        <Table.Td>{p[k].max_safe_input_dbm}</Table.Td><Table.Td>{p[`${k}_margin_db`]}</Table.Td>
      </Table.Tr>))}</Table.Tbody></Table></Table.ScrollContainer>}
  </Stack>
}
