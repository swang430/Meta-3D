/**
 * System Calibration Component
 *
 * Main dashboard for system-level calibration management
 */
import { useEffect, useState } from 'react';
import {
  Container,
  Title,
  Tabs,
  Grid,
  Text,
  Button,
  Group,
  Stack,
  Paper,
  ThemeIcon,
  Alert,
} from '@mantine/core';
import {
  IconCertificate,
  IconChartLine,
  IconFileCheck,
  IconPlus,
} from '@tabler/icons-react';
import { CalibrationWorkspace } from './CalibrationWorkspace';
import type { CalibrationEntry } from './calibrationTask';
import { CalibrationWizard } from './CalibrationWizard';
import { CalibrationHistory } from './CalibrationHistory';
import { CertificateViewer } from './CertificateViewer';
import { CalibrationDashboard } from './CalibrationDashboard';
import { PathLossCalibrationCard } from './PathLossCalibrationCard';
import { useOperationalLab } from '../../features/OperationalLab';

// Re-export components for external use
export { PathLossCalibrationCard };

interface SystemCalibrationProps { onOpenPathCalibration: () => void; entry:CalibrationEntry|null; consume:()=>void }

export function SystemCalibration({ onOpenPathCalibration,entry,consume }: SystemCalibrationProps) {
  const [activeTab, setActiveTab] = useState<string | null>('dashboard');
  const [wizardOpen, setWizardOpen] = useState(false);
  const lab = useOperationalLab();
  const pathUnavailableReason = lab.loading ? '正在加载当前实验室'
    : lab.error ? '当前实验室读取失败'
    : !lab.selectedLabProfileId ? '请先选择当前 LabProfile'
    : !lab.chamberId ? '当前 LabProfile 未绑定暗室' : null;
  useEffect(() => {
    if (entry && !lab.loading && (pathUnavailableReason || entry.labId !== lab.selectedLabProfileId || entry.chamberId !== lab.chamberId)) {
      consume();
    }
  }, [entry, lab.loading, lab.selectedLabProfileId, lab.chamberId, pathUnavailableReason, consume]);
  const openPath = () => {
    if (pathUnavailableReason) return;
    setWizardOpen(false);
    onOpenPathCalibration();
  };

  return (
    <Container size="xl" py="xl">
      <Stack gap="xl">
        {/* Header */}
        <Group justify="apart">
          <div>
            <Title order={2}>系统校准</Title>
            <Text size="sm" color="dimmed" mt={4}>
              按当前实验室接线确定校准范围，保存和继续本机草稿。
            </Text>
          </div>
          <Button
            leftSection={<IconPlus size={16} />}
            onClick={() => setWizardOpen(true)}
          >
            新建校准
          </Button>
        </Group>

        {lab.selectedLabProfileId && lab.chamberId && !pathUnavailableReason && <CalibrationWorkspace
          key={lab.selectedLabProfileId+lab.chamberId} labId={lab.selectedLabProfileId} chamberId={lab.chamberId}
          entry={entry?.labId===lab.selectedLabProfileId && entry.chamberId===lab.chamberId ? entry.draft : undefined} consume={consume}/>}
        <Stack gap="xs">
          <Text size="sm">需要查看或修改接线时，可打开当前实验室的射频拓扑。</Text>
          {pathUnavailableReason && <Alert color="yellow">{pathUnavailableReason}</Alert>}
          <Button disabled={pathUnavailableReason !== null} onClick={openPath}>
            进入当前实验室射频拓扑
          </Button>
        </Stack>

        {/* Status Cards */}
        <Grid data-testid="system-calibration-summary">
          <Grid.Col span={3}>
            <Paper p="md" withBorder>
              <Group justify="apart">
                <div>
                  <Text size="xs" color="dimmed" tt="uppercase" fw={700}>
                    最新证书状态
                  </Text>
                  <Text size="xl" fw={700} mt={4}>
                    未知
                  </Text>
                </div>
                <ThemeIcon size={44} radius="md" variant="light" color="gray">
                  <IconCertificate size={24} />
                </ThemeIcon>
              </Group>
              <Text size="xs" color="dimmed" mt="md">
                当前首页未接入可验证的证书来源
              </Text>
            </Paper>
          </Grid.Col>

          <Grid.Col span={3}>
            <Paper p="md" withBorder>
              <Group justify="apart">
                <div>
                  <Text size="xs" color="dimmed" tt="uppercase" fw={700}>
                    TRP 精度
                  </Text>
                  <Text size="xl" fw={700} mt={4}>
                    未知
                  </Text>
                </div>
                <ThemeIcon size={44} radius="md" variant="light" color="gray">
                  <IconChartLine size={24} />
                </ThemeIcon>
              </Group>
              <Text size="xs" color="dimmed" mt="md">
                当前首页未接入可验证的 TRP 验证结果
              </Text>
            </Paper>
          </Grid.Col>

          <Grid.Col span={3}>
            <Paper p="md" withBorder>
              <Group justify="apart">
                <div>
                  <Text size="xs" color="dimmed" tt="uppercase" fw={700}>
                    TIS 精度
                  </Text>
                  <Text size="xl" fw={700} mt={4}>
                    未知
                  </Text>
                </div>
                <ThemeIcon size={44} radius="md" variant="light" color="gray">
                  <IconChartLine size={24} />
                </ThemeIcon>
              </Group>
              <Text size="xs" color="dimmed" mt="md">
                当前首页未接入可验证的 TIS 验证结果
              </Text>
            </Paper>
          </Grid.Col>

          <Grid.Col span={3}>
            <Paper p="md" withBorder>
              <Group justify="apart">
                <div>
                  <Text size="xs" color="dimmed" tt="uppercase" fw={700}>
                    可重复性
                  </Text>
                  <Text size="xl" fw={700} mt={4}>
                    未知
                  </Text>
                </div>
                <ThemeIcon size={44} radius="md" variant="light" color="gray">
                  <IconChartLine size={24} />
                </ThemeIcon>
              </Group>
              <Text size="xs" color="dimmed" mt="md">
                当前首页未接入可验证的重复性结果
              </Text>
            </Paper>
          </Grid.Col>
        </Grid>

        {/* Main Content Tabs */}
        <Tabs value={activeTab} onChange={setActiveTab} keepMounted={false}>
          <Tabs.List>
            <Tabs.Tab value="dashboard" leftSection={<IconChartLine size={16} />}>
              概览
            </Tabs.Tab>
            <Tabs.Tab value="history" leftSection={<IconFileCheck size={16} />}>
              校准记录
            </Tabs.Tab>
            <Tabs.Tab value="certificates" leftSection={<IconCertificate size={16} />}>
              证书管理
            </Tabs.Tab>
          </Tabs.List>

          <Tabs.Panel value="dashboard" pt="xl">
            <CalibrationDashboard />
          </Tabs.Panel>

          <Tabs.Panel value="history" pt="xl">
            <CalibrationHistory />
          </Tabs.Panel>

          <Tabs.Panel value="certificates" pt="xl">
            <CertificateViewer />
          </Tabs.Panel>
        </Tabs>
      </Stack>

      {/* Calibration Wizard Modal */}
      <CalibrationWizard
        opened={wizardOpen}
        onClose={() => setWizardOpen(false)}
        onOpenPathCalibration={openPath}
        pathUnavailableReason={pathUnavailableReason}
      />
    </Container>
  );
}
