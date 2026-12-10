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
  Text,
  Button,
  Group,
  Stack,
  Alert,
} from '@mantine/core';
import {
  IconCertificate,
  IconChartLine,
  IconFileCheck,
  IconInfoCircle,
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
      <Stack gap="lg">
        {/* Header */}
        <Group justify="space-between" align="flex-start" wrap="wrap">
          <div>
            <Title order={2}>系统校准</Title>
            <Text size="sm" c="dimmed" mt={4}>
              按当前实验室接线直接核对通路覆盖、导入或实测校准数据，以及换件后局部复校。
            </Text>
          </div>
          <Group gap="xs">
            <Button
              variant="subtle"
              leftSection={<IconInfoCircle size={16} />}
              onClick={() => setWizardOpen(true)}
            >
              方法与边界说明
            </Button>
            <Button variant="light" disabled={pathUnavailableReason !== null} onClick={openPath}>
              进入当前实验室射频拓扑
            </Button>
          </Group>
        </Group>

        {pathUnavailableReason && <Alert color="yellow">{pathUnavailableReason}</Alert>}
        {lab.selectedLabProfileId && lab.chamberId && !pathUnavailableReason && <CalibrationWorkspace
          key={lab.selectedLabProfileId+lab.chamberId} labId={lab.selectedLabProfileId} chamberId={lab.chamberId}
          entry={entry?.labId===lab.selectedLabProfileId && entry.chamberId===lab.chamberId ? entry.draft : undefined} consume={consume}/>}

        {/* Secondary Tabs: 诚实系统级状态、历史记录与证书 */}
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

          <Tabs.Panel value="dashboard" pt="md">
            <CalibrationDashboard />
          </Tabs.Panel>

          <Tabs.Panel value="history" pt="md">
            <CalibrationHistory />
          </Tabs.Panel>

          <Tabs.Panel value="certificates" pt="md">
            <CertificateViewer />
          </Tabs.Panel>
        </Tabs>
      </Stack>

      {/* Calibration Method Boundary Modal */}
      <CalibrationWizard
        opened={wizardOpen}
        onClose={() => setWizardOpen(false)}
        onOpenPathCalibration={openPath}
        pathUnavailableReason={pathUnavailableReason}
      />
    </Container>
  );
}
