/**
 * P2-8 ② 运行态 — left main zone, titled "最近执行".
 *
 * ARCH-1 S2: 数据源换到 test_executions 本表 — 每次执行一行 (用例执行 /
 * 暗室首测 / 诊断 / 虚拟路测)，含运行中、暂停和已结束的执行。
 * 进度单位是相位 (phases_done/phases_total), 不再是伪造的"成功率"。
 * phases_* 为 null = 该执行链不记相位进度, 进度条不渲染。
 * Empty list → "暂无执行记录" + 一键去 TestManagement.
 *
 * Polls ~5s.
 */
import { useQuery } from '@tanstack/react-query'
import {
  Card,
  Group,
  Stack,
  Text,
  Badge,
  Loader,
  Alert,
  Button,
  Progress,
  Tooltip,
} from '@mantine/core'
import { IconHistory, IconArrowRight, IconClock } from '@tabler/icons-react'
import { fetchDashboardExecutions } from '../../api/service'
import { formatVrtNumber } from '../../components/VirtualRoadTest/vrtNumber'
import { historyTarget, runLabel, runState, unavailableMessage,
  type DashboardExecution, type NavigateToTests } from './dashboardExecutions'

const STATUS_COLOR: Record<string, string> = {
  running: 'blue',
  completed: 'green',
  failed: 'red',
  cancelled: 'gray',
  pending: 'gray',
  paused: 'yellow',
  stopped: 'orange',
  skipped: 'yellow',
}

function formatStarted(iso: string | null): string {
  if (!iso) return '—'
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return iso
  return d.toLocaleString('zh-CN', { hour12: false })
}

function formatDurationSec(seconds: number | null): string {
  if (seconds === null) return '—'
  if (seconds < 60) return `${Math.round(seconds)} 秒`
  return `${Math.round(seconds / 60)} 分钟`
}

function ExecutionRow({ item, navigate }: { item: DashboardExecution; navigate: NavigateToTests }) {
  const hasPhases = item.phases_done !== null && item.phases_total !== null
  const color = STATUS_COLOR[item.status] ?? 'gray'
  return (
    <Card withBorder radius="sm" padding="sm" data-execution-id={item.id}>
      <Stack gap={6}>
        <Group justify="space-between" wrap="nowrap">
          <Text fw={600} lineClamp={1} title={item.name}>
            {item.name}
          </Text>
          <Badge color={color} variant="light" style={{ flexShrink: 0 }}>
            {runState(item)}
          </Badge>
        </Group>
        <Group justify="space-between" gap="xs">
          <Text size="sm">{runLabel(item)}</Text>
          <Button variant="light" size="compact-xs" onClick={() => navigate(historyTarget(item))}>
            查看执行
          </Button>
        </Group>

        {hasPhases && (
          <Group gap="xs" wrap="nowrap">
            <Text size="xs" c="dimmed" w={64}>
              相位
            </Text>
            <Progress
              value={
                item.phases_total! > 0
                  ? (item.phases_done! / item.phases_total!) * 100
                  : 0
              }
              color={color}
              size="sm"
              radius="sm"
              style={{ flex: 1 }}
            />
            <Text size="xs" fw={600} w={48} ta="right">
              {item.phases_done}/{item.phases_total}
            </Text>
          </Group>
        )}

        <Group gap="md" wrap="wrap">
          <Group gap={4}>
            <IconClock size={13} color="var(--mantine-color-gray-5)" />
            <Text size="xs" c="dimmed">
              {item.mode && item.duration_sec != null
                ? formatVrtNumber(item.duration_sec) + ' 秒' : formatDurationSec(item.duration_sec)}
            </Text>
          </Group>
          {item.phases_failed !== null && item.phases_failed > 0 && (
            <Text size="xs" c="red">
              {item.phases_failed} 相位失败
            </Text>
          )}
          <Text size="xs" c="dimmed">
            {formatStarted(item.started_at)}
          </Text>
          <Text size="xs" c="dimmed" title={item.id}>编号 {item.id.slice(0, 12)}…</Text>
        </Group>

        {item.error_message && (
          <Text size="xs" c="red.7" lineClamp={2} title={item.error_message}>
            {item.error_message}
          </Text>
        )}
      </Stack>
    </Card>
  )
}

export function ZoneActiveRun({ onNavigateTestManagement }: { onNavigateTestManagement: NavigateToTests }) {
  const { data, isLoading, error, fetchStatus } = useQuery({
    queryKey: ['cockpit', 'executions', 'v3'],
    queryFn: fetchDashboardExecutions,
    retry: false,
    refetchInterval: 5_000,
  })

  const failed = Boolean(error) || fetchStatus === 'paused'
  const items = failed ? [] : data?.items ?? []
  const warning = failed ? '无法读取最新执行记录，请检查网络或稍后重试。'
    : unavailableMessage(data?.unavailable_sources ?? [])

  return (
    <Card withBorder radius="md" padding="lg" h="100%">
      <Stack gap="md" h="100%">
        <Group justify="space-between">
          <Group gap="xs">
            <IconHistory size={20} />
            <Text fw={700} fz="lg">
              最近执行
            </Text>
          </Group>
          <Tooltip label="按开始时间倒序，包含运行中、已暂停和已结束的执行">
            <Badge variant="light" color="gray">
              最近 5 条
            </Badge>
          </Tooltip>
        </Group>

        {isLoading && (
          <Group gap="xs">
            <Loader size="sm" />
            <Text size="sm" c="dimmed">
              执行记录读取中……
            </Text>
          </Group>
        )}

        {warning && (
          <Alert color={failed ? 'red' : 'yellow'} variant="light">
            {warning}
          </Alert>
        )}

        {!isLoading && !warning && items.length === 0 && (
          <Stack gap="sm" align="center" py="lg">
            <Text fw={600}>暂无执行记录</Text>
            <Text size="sm" c="dimmed">
              尚无已启动的常规测试或虚拟路测
            </Text>
            <Button
              variant="light"
              rightSection={<IconArrowRight size={16} />}
              onClick={() => onNavigateTestManagement()}
            >
              去测试管理
            </Button>
          </Stack>
        )}

        {items.length > 0 && (
          <Stack gap="sm">
            {items.map((item) => (
              <ExecutionRow key={item.id} item={item} navigate={onNavigateTestManagement} />
            ))}
            <Button
              variant="subtle"
              size="xs"
              rightSection={<IconArrowRight size={14} />}
              onClick={() => onNavigateTestManagement({ source: 'case' })}
            >
              查看全部执行历史
            </Button>
          </Stack>
        )}
      </Stack>
    </Card>
  )
}
