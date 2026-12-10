import { useEffect, useState } from 'react'
import { Alert, Button, Group, Loader, Modal, Select, Stack, Text } from '@mantine/core'
import { IconPlayerPlay } from '@tabler/icons-react'
import { fetchLabProfiles, type LabProfileSummary } from '../../api/labProfileService'
import { getTestCase, type TestCase, type TestCaseSummary } from '../../api/testPlanService'
import { TestCaseLabSummaryCard } from './TestCaseLabSummaryCard'

const DEFAULT_LAB_VALUE = '__use_case_default__'

interface TestCaseExecuteModalProps {
  opened: boolean
  testCase: TestCaseSummary | null
  submitting: boolean
  onClose: () => void
  onConfirm: (testCase: TestCaseSummary, labProfileId: string | null) => Promise<void>
}

export function TestCaseExecuteModal({
  opened,
  testCase,
  submitting,
  onClose,
  onConfirm,
}: TestCaseExecuteModalProps) {
  const [loading, setLoading] = useState(false)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [detail, setDetail] = useState<TestCase | null>(null)
  const [labs, setLabs] = useState<LabProfileSummary[]>([])
  const [selectedValue, setSelectedValue] = useState<string>(DEFAULT_LAB_VALUE)

  useEffect(() => {
    if (!opened || !testCase) {
      setDetail(null)
      setLabs([])
      setLoadError(null)
      setSelectedValue(DEFAULT_LAB_VALUE)
      setLoading(false)
      return
    }
    let cancelled = false
    setLoading(true)
    setDetail(null)
    setLoadError(null)
    setSelectedValue(DEFAULT_LAB_VALUE)
    Promise.all([getTestCase(testCase.id), fetchLabProfiles(true)])
      .then(([tcDetail, activeLabs]) => {
        if (cancelled) return
        setDetail(tcDetail)
        setLabs(activeLabs)
      })
      .catch((err) => {
        if (cancelled) return
        setLoadError(err instanceof Error ? err.message : '加载用例或实验室列表失败')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [opened, testCase])

  const isStale = !detail || !testCase || detail.id !== testCase.id
  const showLoading = loading || (!loadError && isStale)
  const activeDetail = isStale ? null : detail

  const defaultLabId = activeDetail?.lab_profile_id ?? null
  const defaultLabName = defaultLabId
    ? labs.find((l) => l.id === defaultLabId)?.name ?? `${defaultLabId.slice(0, 8)}…`
    : null

  const overrideLabId = selectedValue === DEFAULT_LAB_VALUE ? null : selectedValue
  const previewLabId = overrideLabId ?? defaultLabId

  const switchModeId =
    typeof activeDetail?.configuration?.switch_mode_id === 'string'
      ? activeDetail.configuration.switch_mode_id
      : null
  const frequencyMhz = activeDetail?.frequency_mhz ?? testCase?.frequency_mhz ?? null

  const selectData = [
    {
      value: DEFAULT_LAB_VALUE,
      label: defaultLabName
        ? `沿用用例默认实验室（${defaultLabName}）`
        : '沿用用例默认解析（需仅有唯一活动实验室）',
    },
    ...labs.map((lab) => ({
      value: lab.id,
      label: `${lab.name}${lab.id === defaultLabId ? '（用例默认）' : ''}`,
    })),
  ]

  const handleConfirm = async () => {
    if (!testCase) return
    await onConfirm(testCase, overrideLabId)
  }

  return (
    <Modal
      opened={opened}
      onClose={() => {
        if (!submitting) onClose()
      }}
      closeOnClickOutside={!submitting}
      closeOnEscape={!submitting}
      withCloseButton={!submitting}
      title="确认执行测试用例"
      size="lg"
      centered
    >
      <Stack gap="md">
        {testCase && (
          <Text size="sm" fw={500}>
            测试用例：{testCase.name}
          </Text>
        )}

        {showLoading ? (
          <Group gap="xs" py="md">
            <Loader size="xs" />
            <Text size="xs" c="dimmed">正在读取用例绑定与可用实验室…</Text>
          </Group>
        ) : loadError ? (
          <Alert color="red" variant="light">
            {loadError}
          </Alert>
        ) : (
          <>
            <Select
              label="本次执行使用的实验室"
              description="默认沿用用例绑定配置；如需在其他暗室或台架临时运行，可在此切换，不会修改原测试用例。"
              data={selectData}
              value={selectedValue}
              onChange={(val) => setSelectedValue(val || DEFAULT_LAB_VALUE)}
              allowDeselect={false}
              data-testid="testcase-execute-lab-select"
            />

            {overrideLabId && overrideLabId !== defaultLabId && (
              <Alert color="blue" variant="light" py={8}>
                本次执行将临时使用所选实验室及其当前校准证书，原测试用例的默认实验室绑定保持不变。
              </Alert>
            )}

            <TestCaseLabSummaryCard
              labProfileId={previewLabId}
              switchModeId={switchModeId}
              frequencyMhz={frequencyMhz}
            />
          </>
        )}

        <Group justify="flex-end" gap="sm" mt="xs">
          <Button variant="default" onClick={onClose} disabled={submitting}>
            取消
          </Button>
          <Button
            leftSection={<IconPlayerPlay size={14} />}
            color="green"
            loading={submitting}
            disabled={showLoading || !!loadError || !testCase}
            onClick={handleConfirm}
            data-testid="testcase-execute-confirm-btn"
          >
            开始执行
          </Button>
        </Group>
      </Stack>
    </Modal>
  )
}
