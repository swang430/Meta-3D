/**
 * Test Case Library Component
 *
 * Displays test cases grouped by template_category as card-based layout.
 * This is the foundation of the test management system — users pick test cases
 * from here to compose test plans.
 */
import { CopyableId } from '../CopyableId'
import { useState, useEffect, useCallback } from 'react';
import {
  Stack,
  Group,
  Text,
  Title,
  TextInput,
  Badge,
  Paper,
  Button,
  SimpleGrid,
  Accordion,
  ActionIcon,
  Tooltip,
  Checkbox,
  Loader,
  Center,
  Divider,
  ThemeIcon,
  Select,
} from '@mantine/core';
import {
  IconSearch,
  IconPlus,
  IconFlask,
  IconAntenna,
  IconWifi,
  IconRoute,
  IconChartLine,
  IconRadar,
  IconArrowsShuffle,
  IconChecklist,
  IconEdit,
} from '@tabler/icons-react';
import { notifications } from '@mantine/notifications';
import { useQueryClient } from '@tanstack/react-query';
import { testHistoryKeys } from '../../features/TestManagement/hooks/useTestHistory';
import {
  listTestCases,
  executeTestCase,
  getCaseExecutionStatus,
  cancelCaseExecution,
  fetchRunningExecution,
  type TestCaseSummary,
  type TestCaseType,
  getTestTypeLabel,
} from '../../api/testPlanService';
import { IconPlayerPlay, IconPlayerStop } from '@tabler/icons-react';
import { TestCaseEditModal } from './TestCaseEditModal';
import { TestCaseExecuteModal } from './TestCaseExecuteModal';

// Category icon mapping
const CATEGORY_ICONS: Record<string, React.ReactNode> = {
  'TRP 全向辐射功率': <IconAntenna size={20} />,
  'TIS 全向灵敏度': <IconWifi size={20} />,
  'MIMO OTA 吞吐量': <IconRadar size={20} />,
  '信道模型验证': <IconChartLine size={20} />,
  '波束管理': <IconFlask size={20} />,
  '虚拟路测': <IconRoute size={20} />,
  '切换测试': <IconArrowsShuffle size={20} />,
};

const CATEGORY_COLORS: Record<string, string> = {
  'TRP 全向辐射功率': 'blue',
  'TIS 全向灵敏度': 'cyan',
  'MIMO OTA 吞吐量': 'violet',
  '信道模型验证': 'orange',
  '波束管理': 'teal',
  '虚拟路测': 'green',
  '切换测试': 'pink',
};

interface TestCaseLibraryProps {
  /** When set, shows checkboxes for multi-select mode (used by CreateTestPlanWizard) */
  selectionMode?: boolean;
  /** Currently selected test case IDs */
  selectedIds?: string[];
  /** Callback when selection changes */
  onSelectionChange?: (ids: string[]) => void;
  /** Callback to open create test case dialog */
  onCreateNew?: () => void;
  /** ARCH-1 S1: 是否显示"直接执行"按钮。只有正门用例库 Tab 传 true —
      本组件也被创建计划向导弹窗复用, 那个上下文里绿色 ▶ 会被当成"勾选"
      误点, 且弹窗关闭即丢 activeRun (取消入口跟着丢)。显隐不从
      selectionMode 反推 (正门 Tab 也以 selectionMode 渲染, 已被实测证伪),
      用显式 prop。 */
  enableExecute?: boolean;
}

export function TestCaseLibrary({
  selectionMode = false,
  selectedIds = [],
  onSelectionChange,
  onCreateNew,
  enableExecute = false,
}: TestCaseLibraryProps) {
  const queryClient = useQueryClient();
  const [testCases, setTestCases] = useState<TestCaseSummary[]>([]);
  const [loading, setLoading] = useState(true);
  const [searchQuery, setSearchQuery] = useState('');
  const [filterType, setFilterType] = useState<string | null>(null);
  // Phase 3b: edit dialog state
  const [editingId, setEditingId] = useState<string | null>(null);
  // P2-138: execute confirmation modal state (allow per-run lab override)
  const [executingCase, setExecutingCase] = useState<TestCaseSummary | null>(null);
  const [startingExecution, setStartingExecution] = useState(false);

  // ── ARCH-1 S1: 用例直接执行 (正式测试正门) ──
  // activeRun 非空 = 有执行在跑; 单飞由后端 409 保证, 前端只是把按钮禁掉。
  const [activeRun, setActiveRun] = useState<{
    executionId: string;
    sourceId: string;
    status: string;
    phaseDone: number;
  } | null>(null);

  useEffect(() => {
    // ARCH-1 S2 (Codex #237 C3): 挂载时查一次"在跑的执行", 把导航切走
    // 再切回来丢掉的 activeRun (含取消入口) 恢复出来。判据在 DB 不在
    // 进程内存 — 跨进程可见, 与后端单飞 409 是两层 (409 保证不双跑,
    // 这条只是把入口找回来)。用现成的 status=running 参数, 零新增端点。
    let cancelled = false;
    (async () => {
      try {
        const running = await fetchRunningExecution();
        if (!cancelled && running && running.source_test_case_id) {
          setActiveRun((prev) =>
            prev ?? {
              executionId: running.id,
              sourceId: running.source_test_case_id!,
              status: running.status,
              phaseDone: running.phases_done ?? 0,
            }
          );
        }
      } catch {
        // 恢复失败不打扰 (后端不可达时按钮照常, 单飞仍由后端 409 兜底)
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    // 轮询执行状态 (2s); 终态 → 通知 + 清 activeRun。interval 随
    // executionId 变化重建, 卸载时清理。
    if (!activeRun?.executionId) return;
    const executionId = activeRun.executionId;
    let finished = false;
    const timer = setInterval(async () => {
      try {
        const st = await getCaseExecutionStatus(executionId);
        if (finished) return;
        if (st.status === 'running' || st.status === 'pending') {
          setActiveRun((prev) =>
            prev && prev.executionId === executionId
              ? { ...prev, status: st.status, phaseDone: st.phase_progress.length }
              : prev
          );
          return;
        }
        finished = true;
        clearInterval(timer);
        void queryClient.invalidateQueries({ queryKey: testHistoryKeys.lists() });
        setActiveRun(null);
        if (st.status === 'completed') {
          const passed = st.phase_progress.filter(p => p.status === 'success').length;
          const skipped = st.phase_progress.filter(p => p.status === 'skipped').length;
          notifications.show({
            title: '用例执行完成',
            message: `完成 ${passed} 个阶段，跳过 ${skipped} 个阶段。${st.execution_evidence_outcome?.formal_eligible ? '正式结论见执行记录' : '本次未取得正式判定'}（执行 ${executionId.slice(0, 8)}…）`,
            color: 'blue',
          });
        } else if (st.status === 'cancelled') {
          notifications.show({
            title: '已登记取消',
            message: '当前操作可能仍在收尾。请核对设备状态，收尾后刷新执行历史查看最终结果。',
            color: 'yellow',
          });
        } else {
          notifications.show({
            title: '用例执行失败',
            message: st.failed_phase
              ? `相位 ${st.failed_phase} 失败: ${st.error_message ?? '明细见执行记录'}`
              : st.error_message ?? '明细见执行记录',
            color: 'red',
          });
        }
      } catch {
        // 单次轮询失败不终止 (后端短暂不可达时继续轮)
      }
    }, 2000);
    return () => { finished = true; clearInterval(timer); };
  }, [activeRun?.executionId, queryClient]);

  const handleExecute = async (tc: TestCaseSummary, labProfileId?: string | null) => {
    setStartingExecution(true);
    try {
      const res = await executeTestCase(
        tc.id,
        labProfileId ? { lab_profile_id: labProfileId } : undefined,
      );
      setActiveRun({
        executionId: res.execution_id,
        sourceId: tc.id,
        status: res.status,
        phaseDone: 0,
      });
      setExecutingCase(null);
      void queryClient.invalidateQueries({ queryKey: testHistoryKeys.lists() });
      notifications.show({
        title: '执行已启动',
        message: res.lab_profile_overridden
          ? `${tc.name} — 已按本次指定实验室启动 5 相位链后台执行`
          : `${tc.name} — 5 相位链后台执行中`,
        color: 'blue',
      });
    } catch (error: any) {
      const detail = error?.response?.data?.detail;
      notifications.show({
        title: '无法启动执行',
        message: typeof detail === 'string' ? detail : '启动失败, 明细见后端日志',
        color: 'red',
      });
    } finally {
      setStartingExecution(false);
    }
  };

  const handleCancel = async () => {
    if (!activeRun) return;
    try {
      await cancelCaseExecution(activeRun.executionId);
      // 状态推进交给轮询；取消记录不等于已确认设备停止。
    } catch (error: any) {
      const detail = error?.response?.data?.detail;
      notifications.show({
        title: '取消失败',
        message: typeof detail === 'string' ? detail : '取消请求失败',
        color: 'red',
      });
    }
  };

  const loadTestCases = useCallback(async () => {
    setLoading(true);
    try {
      const response = await listTestCases(0, 500, filterType as TestCaseType | undefined, true);
      setTestCases(response.items);
    } catch (error) {
      notifications.show({
        title: '加载失败',
        message: '无法加载测试用例库',
        color: 'red',
      });
    } finally {
      setLoading(false);
    }
  }, [filterType]);

  useEffect(() => {
    loadTestCases();
  }, [loadTestCases]);

  // Group by template_category
  const grouped = testCases.reduce<Record<string, TestCaseSummary[]>>((acc, tc) => {
    const cat = (tc as any).template_category || '未分类';
    if (!acc[cat]) acc[cat] = [];

    // Apply search filter
    if (searchQuery) {
      const q = searchQuery.toLowerCase();
      const matchName = tc.name.toLowerCase().includes(q);
      const matchType = tc.test_type.toLowerCase().includes(q);
      const matchDesc = ((tc as any).description || '').toLowerCase().includes(q);
      const matchTags = ((tc as any).tags || []).some((t: string) => t.toLowerCase().includes(q));
      if (!matchName && !matchType && !matchDesc && !matchTags) return acc;
    }

    acc[cat].push(tc);
    return acc;
  }, {});

  // Remove empty groups
  const categories = Object.keys(grouped).filter((k) => grouped[k].length > 0);

  const toggleSelection = (id: string) => {
    if (!onSelectionChange) return;
    const newIds = selectedIds.includes(id)
      ? selectedIds.filter((x) => x !== id)
      : [...selectedIds, id];
    onSelectionChange(newIds);
  };

  const selectAllInCategory = (cat: string) => {
    if (!onSelectionChange) return;
    const catIds = grouped[cat].map((tc) => tc.id);
    const allSelected = catIds.every((id) => selectedIds.includes(id));
    if (allSelected) {
      onSelectionChange(selectedIds.filter((id) => !catIds.includes(id)));
    } else {
      const newIds = [...new Set([...selectedIds, ...catIds])];
      onSelectionChange(newIds);
    }
  };

  const formatDuration = (sec?: number) => {
    if (!sec) return '-';
    const min = Math.round(sec / 60);
    return min >= 60 ? `${Math.floor(min / 60)}h ${min % 60}m` : `${min} min`;
  };

  if (loading) {
    return (
      <Center py="xl">
        <Loader size="lg" />
      </Center>
    );
  }

  return (
    <Stack gap="md">
      {/* Header */}
      <Group justify="space-between" align="center">
        <Group gap="xs">
          <ThemeIcon size="lg" variant="light" color="brand">
            <IconChecklist size={20} />
          </ThemeIcon>
          <div>
            <Title order={4}>测试用例库</Title>
            <Text size="xs" c="dimmed">
              共 {testCases.length} 个标准测试用例模板，{categories.length} 个类别
            </Text>
          </div>
        </Group>
        {onCreateNew && (
          <Button
            leftSection={<IconPlus size={16} />}
            variant="light"
            size="compact-md"
            onClick={onCreateNew}
          >
            新建用例
          </Button>
        )}
      </Group>

      {/* Search & Filter Bar */}
      <Group gap="sm">
        <TextInput
          placeholder="搜索用例名称、标签..."
          leftSection={<IconSearch size={16} />}
          value={searchQuery}
          onChange={(e) => setSearchQuery(e.target.value)}
          style={{ flex: 1 }}
        />
        <Select
          placeholder="按类型筛选"
          clearable
          value={filterType}
          onChange={setFilterType}
          data={[
            { value: 'TRP', label: 'TRP - 辐射功率' },
            { value: 'TIS', label: 'TIS - 灵敏度' },
            { value: 'MIMO', label: 'MIMO 性能' },
            { value: 'Throughput', label: '吞吐量' },
            { value: 'ChannelModel', label: '信道模型' },
            { value: 'Handover', label: '切换测试' },
            { value: 'VirtualRoadTest', label: 'VRT - 虚拟路测' },
            { value: 'Custom', label: '自定义' },
          ]}
          w={180}
        />
      </Group>

      {/* Selection Summary */}
      {selectionMode && selectedIds.length > 0 && (
        <Paper p="sm" withBorder radius="md" bg="blue.0">
          <Group justify="space-between">
            <Text size="sm" fw={600} c="blue.8">
              已选择 {selectedIds.length} 个测试用例
            </Text>
            <Button
              size="compact-xs"
              variant="subtle"
              color="red"
              onClick={() => onSelectionChange?.([])}
            >
              清除全部
            </Button>
          </Group>
        </Paper>
      )}

      {/* Empty State */}
      {categories.length === 0 && (
        <Paper p="xl" withBorder radius="md">
          <Center>
            <Stack align="center" gap="sm">
              <IconChecklist size={48} color="gray" />
              <Text c="dimmed" ta="center">
                {searchQuery
                  ? `未找到匹配"${searchQuery}"的测试用例`
                  : '测试用例库为空，请先运行 seed_test_cases.py 初始化标准模板'}
              </Text>
            </Stack>
          </Center>
        </Paper>
      )}

      {/* Grouped Cards */}
      <Accordion variant="separated" radius="md" multiple defaultValue={categories}>
        {categories.map((cat) => {
          const items = grouped[cat];
          const color = CATEGORY_COLORS[cat] || 'gray';
          const icon = CATEGORY_ICONS[cat] || <IconFlask size={20} />;
          const catAllSelected =
            selectionMode && items.every((tc) => selectedIds.includes(tc.id));

          return (
            <Accordion.Item key={cat} value={cat}>
              <Accordion.Control
                icon={
                  <ThemeIcon size="sm" variant="light" color={color}>
                    {icon}
                  </ThemeIcon>
                }
              >
                <Group gap="sm">
                  <Text fw={600}>{cat}</Text>
                  <Badge size="sm" variant="light" color={color}>
                    {items.length}
                  </Badge>
                  {selectionMode && (
                    <Checkbox
                      size="xs"
                      checked={catAllSelected}
                      onChange={() => selectAllInCategory(cat)}
                      onClick={(e) => e.stopPropagation()}
                      label="全选"
                    />
                  )}
                </Group>
              </Accordion.Control>
              <Accordion.Panel>
                <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="sm">
                  {items.map((tc) => (
                    <Paper
                      key={tc.id}
                      withBorder
                      radius="md"
                      p="md"
                      style={{
                        cursor: selectionMode ? 'pointer' : 'default',
                        borderColor: selectedIds.includes(tc.id)
                          ? `var(--mantine-color-${color}-5)`
                          : undefined,
                        borderWidth: selectedIds.includes(tc.id) ? 2 : 1,
                        backgroundColor: selectedIds.includes(tc.id)
                          ? `var(--mantine-color-${color}-0)`
                          : undefined,
                      }}
                      onClick={() => selectionMode && toggleSelection(tc.id)}
                    >
                      <Stack gap="xs">
                        <Group justify="space-between" align="flex-start" wrap="nowrap">
                          <div style={{ flex: 1, minWidth: 0 }}>
                            <Group gap="xs" wrap="nowrap">
                              {selectionMode && (
                                <Checkbox
                                  size="sm"
                                  checked={selectedIds.includes(tc.id)}
                                  onChange={() => toggleSelection(tc.id)}
                                  onClick={(e) => e.stopPropagation()}
                                />
                              )}
                              <Text fw={600} size="sm" truncate>
                                {tc.name}
                              </Text>
                            </Group>
                          </div>
                          <Group gap={4} wrap="nowrap">
                            <Badge size="xs" variant="light" color={color}>
                              {getTestTypeLabel(tc.test_type)}
                            </Badge>
                            {!selectionMode && (
                              <Tooltip label="编辑" withArrow>
                                <ActionIcon
                                  size="xs"
                                  variant="subtle"
                                  color="gray"
                                  onClick={(e) => {
                                    e.stopPropagation()
                                    setEditingId(tc.id)
                                  }}
                                >
                                  <IconEdit size={14} />
                                </ActionIcon>
                              </Tooltip>
                            )}
                            {/* ARCH-1 S1: 用例直接执行 (只挂 MIMO_OTA — 其它
                                类型后端 422, 不摆一个必失败的按钮)。
                                显隐走显式 enableExecute prop (见 props 注释):
                                selectionMode 反推被实测证伪, 无条件渲染又会
                                泄漏进创建计划向导弹窗 (agent F3)。 */}
                            {enableExecute && tc.test_type === 'MIMO_OTA' && (
                              activeRun?.sourceId === tc.id ? (
                                <Tooltip
                                  label={`执行中 (相位 ${activeRun.phaseDone}/5) — 点击取消`}
                                  withArrow
                                >
                                  <ActionIcon
                                    size="xs"
                                    variant="filled"
                                    color="yellow"
                                    onClick={(e) => {
                                      e.stopPropagation()
                                      handleCancel()
                                    }}
                                  >
                                    <IconPlayerStop size={14} />
                                  </ActionIcon>
                                </Tooltip>
                              ) : (
                                <Tooltip
                                  label={activeRun ? '已有执行在跑 (单飞)' : '直接执行 (5 相位链)'}
                                  withArrow
                                >
                                  <ActionIcon
                                    size="xs"
                                    variant="subtle"
                                    color="green"
                                    disabled={!!activeRun || startingExecution}
                                    onClick={(e) => {
                                      e.stopPropagation()
                                      setExecutingCase(tc)
                                    }}
                                  >
                                    <IconPlayerPlay size={14} />
                                  </ActionIcon>
                                </Tooltip>
                              )
                            )}
                          </Group>
                        </Group>

                        {(tc as any).description && (
                          <Text size="xs" c="dimmed" lineClamp={2}>
                            {(tc as any).description}
                          </Text>
                        )}

                        <Divider />

                        <Group gap="lg">
                          {/* P1-39: 用例 ID —— 显示前 8 位, 复制给全长。
                              此前全仓只有 API/DB 能拿到它。 */}
                          <CopyableId value={tc.id} label="点击复制完整用例 ID" />
                          {tc.frequency_mhz && (
                            <Tooltip label="中心频率">
                              <Text size="xs" c="dimmed">
                                📡 {tc.frequency_mhz} MHz
                              </Text>
                            </Tooltip>
                          )}
                          {(tc as any).bandwidth_mhz && (
                            <Tooltip label="带宽">
                              <Text size="xs" c="dimmed">
                                📶 {(tc as any).bandwidth_mhz} MHz
                              </Text>
                            </Tooltip>
                          )}
                          {/* MIMO 历史列来自未生效的 duration 公式，不作为有效预计时长。 */}
                          {tc.test_type !== 'MIMO_OTA' && tc.test_duration_sec && (
                            <Tooltip label="预计时长">
                              <Text size="xs" c="dimmed">
                                ⏱ {formatDuration(tc.test_duration_sec)}
                              </Text>
                            </Tooltip>
                          )}
                        </Group>

                        {(tc as any).tags && (tc as any).tags.length > 0 && (
                          <Group gap={4}>
                            {((tc as any).tags as string[]).map((tag) => (
                              <Badge key={tag} size="xs" variant="outline" color="gray">
                                {tag}
                              </Badge>
                            ))}
                          </Group>
                        )}
                      </Stack>
                    </Paper>
                  ))}
                </SimpleGrid>
              </Accordion.Panel>
            </Accordion.Item>
          );
        })}
      </Accordion>

      <TestCaseEditModal
        opened={editingId !== null}
        testCaseId={editingId}
        onClose={() => setEditingId(null)}
        onSaved={() => {
          // Refresh after edit
          loadTestCases()
          setEditingId(null)
        }}
      />

      <TestCaseExecuteModal
        opened={executingCase !== null}
        testCase={executingCase}
        submitting={startingExecution}
        onClose={() => {
          if (!startingExecution) setExecutingCase(null)
        }}
        onConfirm={async (tc, labId) => {
          await handleExecute(tc, labId)
        }}
      />
    </Stack>
  );
}
