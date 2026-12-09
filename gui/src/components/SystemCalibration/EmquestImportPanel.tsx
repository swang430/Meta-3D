import { useState } from 'react'
import {
  Alert,
  Badge,
  Button,
  Card,
  Checkbox,
  FileInput,
  Group,
  NumberInput,
  Select,
  Stack,
  Table,
  Text,
  TextInput,
  Title,
} from '@mantine/core'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { isAxiosError } from 'axios'

interface RouteOption {
  chain_id: string
  ce_port: string
  probe_id: number
  polarization: string
}
import {
  confirmEmquestAdoption,
  fetchEmquestAdoptionPreview,
  fetchEmquestCoverageGaps,
  fetchEmquestImports,
  fetchEmquestReviews,
  revokeEmquestAdoption,
  uploadEmquestImports,
  upsertEmquestReview,
  type EmquestAntennaCorrectionSign,
  type EmquestCompensationLocation,
  type EmquestImportRole,
  type EmquestLoopbackStatus,
  type EmquestReferencePlaneAlignment,
  type EmquestReviewStatus,
} from '../../api/emquestCalibrationService'

function errMsg(error: unknown): string {
  if (isAxiosError(error)) {
    const detail = error.response?.data?.detail
    if (typeof detail === 'string') return detail
  }
  return error instanceof Error ? error.message : String(error)
}

const ROLE_LABELS: Record<EmquestImportRole, string> = {
  output_v: '输出校准 CSV（垂直极化）',
  output_h: '输出校准 CSV（水平极化）',
  output_mixed: '输出校准 CSV（混合/待确认极化）',
  input_cal: '关联输入校准资料',
  loopback_cable: '关联环回线修正资料',
  raw_attachment: '关联原始 .raw 文件',
  compiled_rsp: '关联合成 .rsp 参考文件',
  reference_antenna_doc: '关联参考天线增益资料',
}

const GAP_STATUS_LABELS: Record<string, { label: string; color: string }> = {
  adopted: { label: '已采用', color: 'green' },
  approved_not_adopted: { label: '审核有效，待采用', color: 'teal' },
  pending_review: { label: '待核对', color: 'yellow' },
  missing_port_mapping: { label: '缺少端口映射', color: 'red' },
  missing_frequency: { label: '缺少目标频点', color: 'orange' },
  needs_retest_replaced: { label: '换件后须复测', color: 'red' },
  rejected: { label: '已标记不采用', color: 'gray' },
}

export function EmquestImportPanel({
  labId,
  topologyId,
  mode,
  routes,
}: {
  labId: string
  topologyId: string
  mode: string
  routes: RouteOption[]
}) {
  const queryClient = useQueryClient()
  const [opened, setOpened] = useState(false)

  // 上传状态
  const [uploadFile, setUploadFile] = useState<File | null>(null)
  const [uploadRole, setUploadRole] = useState<EmquestImportRole>('output_v')
  const [duplicateNotices, setDuplicateNotices] = useState<string[]>([])

  // 逐路核对表单状态
  const [selectedImportId, setSelectedImportId] = useState<string>('')
  const [selectedChainId, setSelectedChainId] = useState<string>('')
  const [selectedFilePort, setSelectedFilePort] = useState<string>('')
  const [selectedFreq, setSelectedFreq] = useState<string>('')
  const [measuredAtInput, setMeasuredAtInput] = useState<string>('')
  const [linkVerified, setLinkVerified] = useState(false)
  const [linkNote, setLinkNote] = useState('')
  const [paVerified, setPaVerified] = useState(false)
  const [paNote, setPaNote] = useState('')
  const [refAntDesc, setRefAntDesc] = useState('')
  const [refAntPos, setRefAntPos] = useState('')
  const [loopbackStatus, setLoopbackStatus] = useState<EmquestLoopbackStatus>('unknown')
  const [loopbackNote, setLoopbackNote] = useState('')
  const [validityBasis, setValidityBasis] = useState('')
  const [planeAlignment, setPlaneAlignment] = useState<EmquestReferencePlaneAlignment>('unverified')
  const [planeEvidence, setPlaneEvidence] = useState('')
  const [antGainDb, setAntGainDb] = useState<number | string>('')
  const [antCorrSign, setAntCorrSign] = useState<EmquestAntennaCorrectionSign>('subtracted_in_emquest')
  const [antGainSource, setAntGainSource] = useState('')
  const [compLocation, setCompLocation] = useState<EmquestCompensationLocation>('unknown')
  const [dupChecked, setDupChecked] = useState(false)
  const [compEvidence, setCompEvidence] = useState('')
  const [desiredStatus, setDesiredStatus] = useState<EmquestReviewStatus>('pending_review')

  // 采用与缺口查询状态
  const [previewReviewId, setPreviewReviewId] = useState<string | null>(null)
  const [validUntilInput, setValidUntilInput] = useState<string>(() => {
    const dt = new Date(Date.now() + 30 * 24 * 3600 * 1000)
    return dt.toISOString().slice(0, 16)
  })
  const [gapFreqInput, setGapFreqInput] = useState<string>('1842.5')
  const [gapTargetFreq, setGapTargetFreq] = useState<number | null>(null)
  const [actionNotice, setActionNotice] = useState<string>('')

  const importsQuery = useQuery({
    queryKey: ['emquest-imports', labId, topologyId, mode],
    enabled: opened,
    queryFn: () => fetchEmquestImports(labId, topologyId, mode),
    retry: false,
  })
  const reviewsQuery = useQuery({
    queryKey: ['emquest-reviews', labId, topologyId, mode],
    enabled: opened,
    queryFn: () => fetchEmquestReviews(labId, topologyId, mode),
    retry: false,
  })
  const previewQuery = useQuery({
    queryKey: ['emquest-adoption-preview', labId, previewReviewId],
    enabled: !!previewReviewId,
    queryFn: () => fetchEmquestAdoptionPreview(labId, previewReviewId!),
    retry: false,
  })
  const gapQuery = useQuery({
    queryKey: ['emquest-coverage-gaps', labId, topologyId, mode, gapTargetFreq],
    enabled: gapTargetFreq !== null && gapTargetFreq > 0,
    queryFn: () => fetchEmquestCoverageGaps(labId, topologyId, mode, gapTargetFreq!),
    retry: false,
  })

  const uploadMutation = useMutation({
    mutationFn: async () => {
      if (!uploadFile) throw new Error('请先选择要导入的文件')
      return uploadEmquestImports(labId, {
        topology_id: topologyId,
        operating_mode: mode,
        files: [{ file: uploadFile, role: uploadRole }],
        tz_offset_minutes: -new Date().getTimezoneOffset(),
      })
    },
    onSuccess: (res) => {
      setDuplicateNotices(res.duplicate_notices)
      setUploadFile(null)
      const firstOutput = res.files.find((f) => f.ports.length > 0)
      if (firstOutput) {
        setSelectedImportId(firstOutput.id)
      }
      void queryClient.invalidateQueries({ queryKey: ['emquest-imports', labId, topologyId, mode] })
    },
  })

  const reviewMutation = useMutation({
    mutationFn: async () => {
      if (!selectedImportId || !selectedChainId || !selectedFilePort || !selectedFreq) {
        throw new Error('请先选择输出原件、目标通路、文件端口和实测频点')
      }
      return upsertEmquestReview(labId, {
        import_id: selectedImportId,
        topology_id: topologyId,
        operating_mode: mode,
        chain_id: selectedChainId,
        file_port: Number(selectedFilePort),
        frequency_mhz: Number(selectedFreq),
        measured_at: measuredAtInput ? new Date(measuredAtInput).toISOString() : null,
        link_endpoints_verified: linkVerified,
        link_endpoints_note: linkNote || null,
        pa_state_verified: paVerified,
        pa_state_note: paNote || null,
        reference_antenna_description: refAntDesc || null,
        reference_antenna_position: refAntPos || null,
        loopback_correction_status: loopbackStatus,
        loopback_correction_note: loopbackNote || null,
        validity_basis: validityBasis || null,
        reference_plane_alignment: planeAlignment,
        reference_plane_evidence: planeEvidence || null,
        reference_antenna_gain_db: antGainDb === '' ? null : Number(antGainDb),
        reference_antenna_correction_sign:
          planeAlignment === 'restored_with_antenna_gain' ? antCorrSign : null,
        reference_antenna_gain_source: antGainSource || null,
        compensation_location: compLocation,
        duplicate_compensation_checked: dupChecked,
        compensation_location_evidence: compEvidence || null,
        desired_status: desiredStatus,
      })
    },
    onSuccess: (saved) => {
      setActionNotice(
        saved.status === 'approved'
          ? `通路 ${saved.chain_id}（${saved.frequency_mhz} MHz）已保存为「审核有效」，可预览并确认采用。`
          : `通路 ${saved.chain_id}（${saved.frequency_mhz} MHz）已保存为「${saved.status === 'rejected' ? '不采用' : '待核对'}」；缺项：${saved.missing_items.join('；') || '无'}。`,
      )
      setPreviewReviewId(saved.id)
      void queryClient.invalidateQueries({ queryKey: ['emquest-reviews', labId, topologyId, mode] })
      void queryClient.invalidateQueries({ queryKey: ['emquest-coverage-gaps', labId, topologyId, mode] })
    },
  })

  const adoptMutation = useMutation({
    mutationFn: async () => {
      const preview = previewQuery.data
      if (!preview || !preview.eligible_for_adoption) {
        throw new Error('当前记录尚未满足正式采用条件')
      }
      return confirmEmquestAdoption(labId, {
        review_id: preview.review.id,
        review_version: preview.review.version,
        route_digest: preview.review.route_digest,
        expected_current_adoption_id: preview.expected_current_adoption_id ?? null,
        idempotency_key: crypto.randomUUID(),
        confirmed: true,
        adoption_valid_until: new Date(validUntilInput).toISOString(),
      })
    },
    onSuccess: (adopted) => {
      setActionNotice(
        `已确认采用 EMQuest 外部增益（净损耗 ${adopted.net_loss_db} dB，原件摘要 ${adopted.import_sha256.slice(0, 12)}…，审阅版本 v${adopted.review_version}）。`,
      )
      void queryClient.invalidateQueries({ queryKey: ['emquest-adoption-preview', labId, previewReviewId] })
      void queryClient.invalidateQueries({ queryKey: ['emquest-coverage-gaps', labId, topologyId, mode] })
      void queryClient.invalidateQueries({ queryKey: ['route-availability', labId] })
    },
  })

  const revokeMutation = useMutation({
    mutationFn: async (adoptionId: string) =>
      revokeEmquestAdoption(labId, adoptionId, '操作员在系统校准工作台撤销后续选用'),
    onSuccess: () => {
      setActionNotice('已撤销该次 EMQuest 采用的后续选用；历史已冻结执行不受影响。')
      void queryClient.invalidateQueries({ queryKey: ['emquest-coverage-gaps', labId, topologyId, mode] })
      void queryClient.invalidateQueries({ queryKey: ['route-availability', labId] })
    },
  })

  const outputImports = (importsQuery.data ?? []).filter(
    (item) => item.role === 'output_v' || item.role === 'output_h' || item.role === 'output_mixed',
  )
  const selectedImport = outputImports.find((item) => item.id === selectedImportId)

  return (
    <details
      data-testid="emquest-import-panel"
      open={opened}
      onToggle={(e) => setOpened(e.currentTarget.open)}
    >
      <summary>导入并核对 EMQuest 已有输出校准（仅采用外部增益）</summary>
      {opened && (
      <Stack mt="sm" gap="md">
        <Text size="sm" c="dimmed">
          仅从输出校准 CSV 的外部增益（External Gain）提取功率修正，保留原文件正负号与单位；内部增益、总增益、相对增益与合成参考值仅用于核对原件，不填入逐路补偿，也不生成相位校准。
        </Text>

        {/* 1. 导入同批文件 */}
        <Card withBorder>
          <Stack gap="xs">
            <Title order={5}>第一步：导入 EMQuest 输出 CSV 及关联资料</Title>
            <Group align="end">
              <Select
                label="文件类型"
                value={uploadRole}
                allowDeselect={false}
                onChange={(v) => v && setUploadRole(v as EmquestImportRole)}
                data={Object.entries(ROLE_LABELS).map(([value, label]) => ({ value, label }))}
              />
              <FileInput
                label="选择原件文件"
                placeholder="例如 16V 1842.5&1880.csv"
                value={uploadFile}
                onChange={setUploadFile}
              />
              <Button
                disabled={!uploadFile}
                loading={uploadMutation.isPending}
                onClick={() => uploadMutation.mutate()}
              >
                导入原件
              </Button>
            </Group>
            {uploadMutation.isError && <Alert color="red">{errMsg(uploadMutation.error)}</Alert>}
            {duplicateNotices.map((msg, idx) => (
              <Alert key={idx} color="blue">
                {msg}
              </Alert>
            ))}
            {(importsQuery.data ?? []).length > 0 && (
              <Table>
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th>文件名</Table.Th>
                    <Table.Th>角色</Table.Th>
                    <Table.Th>端口数 / 实测频点</Table.Th>
                    <Table.Th>原始测量时间</Table.Th>
                    <Table.Th>原件摘要</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {(importsQuery.data ?? []).map((item) => (
                    <Table.Tr key={item.id}>
                      <Table.Td>{item.filename}</Table.Td>
                      <Table.Td>{ROLE_LABELS[item.role] ?? item.role}</Table.Td>
                      <Table.Td>
                        {item.ports.length
                          ? `${item.ports.length} 端口 · ${item.frequencies_mhz.join(', ')} MHz`
                          : '关联参考资料'}
                      </Table.Td>
                      <Table.Td>{item.test_end_time_raw || item.measured_at || '未知'}</Table.Td>
                      <Table.Td>
                        <Text size="xs" ff="monospace">
                          {item.sha256.slice(0, 12)}…
                        </Text>
                      </Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            )}
          </Stack>
        </Card>

        {/* 2. 逐路映射与核对 */}
        <Card withBorder>
          <Stack gap="xs">
            <Title order={5}>第二步：文件端口映射到实验室物理通路并逐路核对</Title>
            <Group grow>
              <Select
                label="选择输出校准原件"
                allowDeselect={false}
                value={selectedImportId || null}
                onChange={(v) => {
                  setSelectedImportId(v || '')
                  setSelectedFilePort('')
                  setSelectedFreq('')
                }}
                data={outputImports.map((i) => ({
                  value: i.id,
                  label: `${i.filename}（${i.ports.length}口 · ${i.frequencies_mhz.join('/')} MHz）`,
                }))}
              />
              <Select
                label="目标物理通路"
                searchable
                allowDeselect={false}
                value={selectedChainId || null}
                onChange={(v) => setSelectedChainId(v || '')}
                data={routes.map((r) => ({
                  value: r.chain_id,
                  label: `${r.chain_id} · ${r.ce_port} → 探头 ${r.probe_id} ${r.polarization}`,
                }))}
              />
            </Group>
            <Group grow>
              <Select
                label="文件输出端口（Output Port）"
                allowDeselect={false}
                value={selectedFilePort || null}
                onChange={(v) => setSelectedFilePort(v || '')}
                data={(selectedImport?.ports ?? []).map((p) => ({
                  value: String(p),
                  label: `端口 ${p}`,
                }))}
              />
              <Select
                label="实测频点（MHz）"
                allowDeselect={false}
                value={selectedFreq || null}
                onChange={(v) => setSelectedFreq(v || '')}
                data={(selectedImport?.frequencies_mhz ?? []).map((f) => ({
                  value: String(f),
                  label: `${f} MHz`,
                }))}
              />
              <TextInput
                label="有依据的原始测量时间（留空则用原件头时间）"
                type="datetime-local"
                value={measuredAtInput}
                onChange={(e) => setMeasuredAtInput(e.currentTarget.value)}
              />
            </Group>
            <Group grow>
              <Checkbox
                label="已核对链路两端（起点物理输出口到参考天线输出接头）"
                checked={linkVerified}
                onChange={(e) => setLinkVerified(e.currentTarget.checked)}
              />
              <TextInput
                label="链路两端核对说明"
                value={linkNote}
                onChange={(e) => setLinkNote(e.currentTarget.value)}
              />
            </Group>
            <Group grow>
              <Checkbox
                label="已核对功放状态及工作点"
                checked={paVerified}
                onChange={(e) => setPaVerified(e.currentTarget.checked)}
              />
              <TextInput
                label="功放状态说明"
                value={paNote}
                onChange={(e) => setPaNote(e.currentTarget.value)}
              />
            </Group>
            <Group grow>
              <TextInput
                label="参考天线型号与编号"
                value={refAntDesc}
                onChange={(e) => setRefAntDesc(e.currentTarget.value)}
              />
              <TextInput
                label="参考天线位置与极化朝向"
                value={refAntPos}
                onChange={(e) => setRefAntPos(e.currentTarget.value)}
              />
            </Group>
            <Group grow>
              <Select
                label="环回线修正核对"
                value={loopbackStatus}
                allowDeselect={false}
                onChange={(v) => v && setLoopbackStatus(v as EmquestLoopbackStatus)}
                data={[
                  { value: 'unknown', label: '未核对（待核对）' },
                  { value: 'verified_deducted', label: '已核对：环回线损耗已正确扣除' },
                  { value: 'not_applicable', label: '不适用（本批次未用环回线）' },
                ]}
              />
              <TextInput
                label="环回线修正依据"
                value={loopbackNote}
                onChange={(e) => setLoopbackNote(e.currentTarget.value)}
              />
              <TextInput
                label="覆盖频点与有效性依据"
                value={validityBasis}
                onChange={(e) => setValidityBasis(e.currentTarget.value)}
              />
            </Group>
            <Group grow>
              <Select
                label="参考面对齐（终点为参考天线输出接头）"
                value={planeAlignment}
                allowDeselect={false}
                onChange={(v) => v && setPlaneAlignment(v as EmquestReferencePlaneAlignment)}
                data={[
                  { value: 'unverified', label: '依据不足，保留原值待核对' },
                  { value: 'already_at_reference_antenna_output', label: '已直接对应参考天线输出接头' },
                  { value: 'restored_with_antenna_gain', label: '按有据参考天线增益还原至输出接头' },
                ]}
              />
              <TextInput
                label="参考面核查依据"
                value={planeEvidence}
                onChange={(e) => setPlaneEvidence(e.currentTarget.value)}
              />
            </Group>
            {planeAlignment === 'restored_with_antenna_gain' && (
              <Group grow>
                <NumberInput
                  label="该频点参考天线增益（dB）"
                  value={antGainDb}
                  onChange={setAntGainDb}
                />
                <Select
                  label="EMQuest 历史修正中的符号方向"
                  value={antCorrSign}
                  allowDeselect={false}
                  onChange={(v) => v && setAntCorrSign(v as EmquestAntennaCorrectionSign)}
                  data={[
                    { value: 'subtracted_in_emquest', label: '原件中带减号（还原时加回）' },
                    { value: 'added_in_emquest', label: '原件中带加号（还原时减去）' },
                  ]}
                />
                <TextInput
                  label="参考天线增益出处（证书/文件）"
                  value={antGainSource}
                  onChange={(e) => setAntGainSource(e.currentTarget.value)}
                />
              </Group>
            )}
            <Group grow>
              <Select
                label="外部增益补偿实际施加位置"
                value={compLocation}
                allowDeselect={false}
                onChange={(v) => v && setCompLocation(v as EmquestCompensationLocation)}
                data={[
                  { value: 'unknown', label: '施加位置不明（待核对）' },
                  { value: 'channel_engine_only', label: '仅由本系统信道引擎施加一次' },
                  { value: 'f64_output_loss', label: '已在 F64 输出损耗施加（避免重复）' },
                  { value: 'emquest_project', label: '已在 EMQuest 工程施加（避免重复）' },
                  { value: 'multiple_or_duplicate', label: '存在多处重复施加风险' },
                ]}
              />
              <Checkbox
                label="已查明仪器、工程与软件未重复补偿同一段"
                checked={dupChecked}
                onChange={(e) => setDupChecked(e.currentTarget.checked)}
              />
              <TextInput
                label="补偿位置查重依据"
                value={compEvidence}
                onChange={(e) => setCompEvidence(e.currentTarget.value)}
              />
            </Group>
            <Group align="end">
              <Select
                label="提交核对结论"
                value={desiredStatus}
                allowDeselect={false}
                onChange={(v) => v && setDesiredStatus(v as EmquestReviewStatus)}
                data={[
                  { value: 'pending_review', label: '保存为待核对' },
                  { value: 'approved', label: '提交审核有效（缺项自动回退待核对）' },
                  { value: 'rejected', label: '标记为不采用' },
                ]}
              />
              <Button loading={reviewMutation.isPending} onClick={() => reviewMutation.mutate()}>
                保存本路核对记录
              </Button>
            </Group>
            {reviewMutation.isError && <Alert color="red">{errMsg(reviewMutation.error)}</Alert>}
            {actionNotice && <Alert color="blue">{actionNotice}</Alert>}
          </Stack>
        </Card>

        {/* 3. 已保存核对与确认采用 */}
        {(reviewsQuery.data ?? []).length > 0 && (
          <Card withBorder>
            <Stack gap="xs">
              <Title order={5}>第三步：审阅与确认采用</Title>
              <Table>
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th>通路 / 极化</Table.Th>
                    <Table.Th>文件端口 / 频点</Table.Th>
                    <Table.Th>外部增益 / 净损耗</Table.Th>
                    <Table.Th>状态与缺项</Table.Th>
                    <Table.Th>操作</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {(reviewsQuery.data ?? []).map((rev) => (
                    <Table.Tr key={rev.id}>
                      <Table.Td>
                        {rev.chain_id} · 探头 {rev.probe_id} {rev.polarization}
                      </Table.Td>
                      <Table.Td>
                        端口 {rev.file_port} · {rev.frequency_mhz} MHz
                      </Table.Td>
                      <Table.Td>
                        {rev.external_gain_db} dB / {rev.net_loss_db ?? '待对齐'} dB
                      </Table.Td>
                      <Table.Td>
                        <Badge color={rev.status === 'approved' ? 'green' : rev.status === 'rejected' ? 'gray' : 'yellow'}>
                          {rev.status === 'approved' ? '审核有效' : rev.status === 'rejected' ? '不采用' : '待核对'}
                        </Badge>
                        {rev.missing_items.length > 0 && (
                          <Text size="xs" c="red">
                            {rev.missing_items.join('；')}
                          </Text>
                        )}
                        {rev.replacement_blockers.length > 0 && (
                          <Text size="xs" c="red">
                            {rev.replacement_blockers.join('；')}
                          </Text>
                        )}
                      </Table.Td>
                      <Table.Td>
                        <Button size="xs" variant="light" onClick={() => setPreviewReviewId(rev.id)}>
                          预览采用
                        </Button>
                      </Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>

              {previewQuery.data && (
                <Card withBorder>
                  <Stack gap="xs">
                    <Text fw={600}>
                      采用预览：{previewQuery.data.review.chain_id} · {previewQuery.data.review.frequency_mhz} MHz（原件摘要{' '}
                      {previewQuery.data.review.import_sha256.slice(0, 12)}… · 审阅版本 v{previewQuery.data.review.version}）
                    </Text>
                    <Text size="sm">
                      新净损耗：{previewQuery.data.new_net_loss_db ?? '不可采用'} dB · 旧有效值：
                      {previewQuery.data.old_value_db ?? '无'} dB
                    </Text>
                    {previewQuery.data.blockers.length > 0 && (
                      <Alert color="red">阻断项：{previewQuery.data.blockers.join('；')}</Alert>
                    )}
                    <Group align="end">
                      <TextInput
                        label="操作员选用截止时间（本地时间）"
                        type="datetime-local"
                        value={validUntilInput}
                        onChange={(e) => setValidUntilInput(e.currentTarget.value)}
                      />
                      <Button
                        disabled={!previewQuery.data.eligible_for_adoption}
                        loading={adoptMutation.isPending}
                        onClick={() => adoptMutation.mutate()}
                      >
                        确认采用此 EMQuest 外部增益
                      </Button>
                    </Group>
                    {adoptMutation.isError && <Alert color="red">{errMsg(adoptMutation.error)}</Alert>}
                  </Stack>
                </Card>
              )}
            </Stack>
          </Card>
        )}

        {/* 4. 逐路覆盖与缺口补测清单 */}
        <Card withBorder>
          <Stack gap="xs">
            <Title order={5}>第四步：按目标频点核对缺口与补测清单</Title>
            <Group align="end">
              <TextInput
                label="检查目标频点（MHz）"
                type="number"
                step="any"
                value={gapFreqInput}
                onChange={(e) => setGapFreqInput(e.currentTarget.value)}
              />
              <Button
                variant="light"
                onClick={() => {
                  const n = Number(gapFreqInput)
                  if (Number.isFinite(n) && n > 0) setGapTargetFreq(n)
                }}
              >
                核对缺口与补测清单
              </Button>
            </Group>
            {gapQuery.isError && <Alert color="red">{errMsg(gapQuery.error)}</Alert>}
            {gapQuery.data && (
              <Stack gap="xs">
                <Alert color={gapQuery.data.retest_checklist.length === 0 ? 'green' : 'yellow'}>
                  目标频点 {gapQuery.data.target_frequency_mhz} MHz：共 {gapQuery.data.total_routes} 条通路，已采用{' '}
                  {gapQuery.data.adopted_count} 条，缺少端口映射 {gapQuery.data.missing_mapping_count} 条，缺少目标频点{' '}
                  {gapQuery.data.missing_frequency_count} 条，待核对 {gapQuery.data.pending_review_count} 条，换件须复测{' '}
                  {gapQuery.data.needs_retest_count} 条。
                </Alert>
                <Table>
                  <Table.Thead>
                    <Table.Tr>
                      <Table.Th>通路 / 输出口 / 探头极化</Table.Th>
                      <Table.Th>状态</Table.Th>
                      <Table.Th>来源与说明</Table.Th>
                      <Table.Th>操作</Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {gapQuery.data.rows.map((row) => {
                      const badge = GAP_STATUS_LABELS[row.status] ?? { label: row.status, color: 'gray' }
                      return (
                        <Table.Tr key={row.chain_id}>
                          <Table.Td>
                            {row.chain_id} · {row.ce_port} → 探头 {row.probe_id} {row.polarization}
                          </Table.Td>
                          <Table.Td>
                            <Badge color={badge.color}>{badge.label}</Badge>
                          </Table.Td>
                          <Table.Td>
                            <Text size="sm">{row.recommendation}</Text>
                            {row.import_filename && (
                              <Text size="xs" c="dimmed">
                                来源：{row.import_filename}（端口 {row.file_port}，摘要 {row.import_sha256?.slice(0, 12)}…）
                              </Text>
                            )}
                          </Table.Td>
                          <Table.Td>
                            {row.adoption_id && (
                              <Button
                                size="xs"
                                color="red"
                                variant="subtle"
                                loading={revokeMutation.isPending}
                                onClick={() => revokeMutation.mutate(row.adoption_id!)}
                              >
                                撤销选用
                              </Button>
                            )}
                          </Table.Td>
                        </Table.Tr>
                      )
                    })}
                  </Table.Tbody>
                </Table>
              </Stack>
            )}
          </Stack>
        </Card>
      </Stack>
      )}
    </details>
  )
}
