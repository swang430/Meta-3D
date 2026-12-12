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
  SegmentedControl,
} from '@mantine/core';
import {
  IconCertificate,
  IconChartLine,
  IconFileCheck,
  IconInfoCircle,
} from '@tabler/icons-react';
import { CalibrationWorkspace } from './CalibrationWorkspace';
import { ConductedCalibrationWorkspace } from './ConductedCalibrationWorkspace';
import { resolveCalibrationWorkspaceMode, type CalibrationEntry, type CalibrationWorkspaceMode } from './calibrationTask';
import { CalibrationWizard } from './CalibrationWizard';
import { CalibrationHistory } from './CalibrationHistory';
import { CertificateViewer } from './CertificateViewer';
import { RehearsalReports } from './RehearsalReports';
import { CalibrationDashboard } from './CalibrationDashboard';
import { PathLossCalibrationCard } from './PathLossCalibrationCard';
import { useOperationalLab } from '../../features/OperationalLab';

// Re-export components for external use
export { PathLossCalibrationCard };

interface SystemCalibrationProps { onOpenPathCalibration: () => void; entry:CalibrationEntry|null; consume:()=>void }

export function SystemCalibration({ onOpenPathCalibration,entry,consume }: SystemCalibrationProps) {
  const [activeTab, setActiveTab] = useState<string | null>('dashboard');
  const [wizardOpen, setWizardOpen] = useState(false);
  const [workspaceMode, setWorkspaceMode] = useState<CalibrationWorkspaceMode>('ota');
  const [otaBusy, setOtaBusy] = useState(false);
  const [conductedBusy, setConductedBusy] = useState(false);
  const workspaceBusy = otaBusy || conductedBusy;
  const lab = useOperationalLab();
  const labUnavailableReason = lab.loading ? '正在加载当前实验室'
    : lab.error ? '当前实验室读取失败'
    : !lab.selectedLabProfileId ? '请先选择当前 LabProfile' : null;
  const pathUnavailableReason = labUnavailableReason
    ?? (!lab.chamberId ? '当前 LabProfile 未绑定暗室' : null);

  useEffect(() => {
    if (entry && !lab.loading && (pathUnavailableReason || entry.labId !== lab.selectedLabProfileId || entry.chamberId !== lab.chamberId)) {
      consume();
    } else if (entry && !pathUnavailableReason && entry.labId === lab.selectedLabProfileId && entry.chamberId === lab.chamberId) {
      setWorkspaceMode('ota');
    }
  }, [entry, lab.loading, lab.selectedLabProfileId, lab.chamberId, pathUnavailableReason, consume]);

  const effectiveMode = resolveCalibrationWorkspaceMode(lab.chamberId, workspaceMode);
  const reports = !labUnavailableReason && lab.selectedLabProfileId
    ? <RehearsalReports key={lab.selectedLabProfileId} labId={lab.selectedLabProfileId} />
    : <Alert color="yellow">请选择当前实验室后查看模拟演练报告。</Alert>;

  const openPath = () => {
    if (pathUnavailableReason || workspaceBusy) return;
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
              按当前实验室配置自动分流空口暗室通路校准与传导直连逐端口校准，核对通路覆盖、导入或实测数据，以及换件后局部复校。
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
            <Button variant="light" disabled={pathUnavailableReason !== null || workspaceBusy} onClick={openPath}>
              进入当前实验室射频拓扑
            </Button>
          </Group>
        </Group>

        {labUnavailableReason && <Alert color="yellow">{labUnavailableReason}</Alert>}
        {!labUnavailableReason && lab.selectedLabProfileId && (
          <Stack gap="sm">
            <Group justify="space-between" align="center" wrap="wrap">
              <SegmentedControl
                aria-label="校准工作台类型"
                disabled={workspaceBusy}
                value={effectiveMode}
                onChange={(val) => {
                  if (workspaceBusy) return;
                  if (val === 'ota' && !lab.chamberId) return;
                  setWorkspaceMode(val === 'conducted' ? 'conducted' : 'ota');
                }}
                data={[
                  { value: 'ota', label: '空口暗室通路校准', disabled: !lab.chamberId },
                  { value: 'conducted', label: '传导直连逐端口校准' },
                ]}
              />
              {!lab.chamberId && (
                <Text size="xs" c="dimmed">
                  当前 LabProfile 未绑定暗室，已自动进入传导直连校准视图。
                </Text>
              )}
            </Group>
            {pathUnavailableReason && !lab.chamberId && <Alert color="yellow">{pathUnavailableReason}</Alert>}

            {effectiveMode === 'ota' && lab.chamberId && (
              <CalibrationWorkspace
                key={lab.selectedLabProfileId + lab.chamberId}
                labId={lab.selectedLabProfileId}
                chamberId={lab.chamberId}
                entry={entry?.labId === lab.selectedLabProfileId && entry.chamberId === lab.chamberId ? entry.draft : undefined}
                consume={consume}
                onBusyChange={setOtaBusy}
              />
            )}
            {effectiveMode === 'conducted' && (
              <ConductedCalibrationWorkspace
                key={lab.selectedLabProfileId}
                labId={lab.selectedLabProfileId}
                onBusyChange={setConductedBusy}
              />
            )}
          </Stack>
        )}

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
              报告与证书
            </Tabs.Tab>
          </Tabs.List>

          <Tabs.Panel value="dashboard" pt="md">
            <CalibrationDashboard />
          </Tabs.Panel>

          <Tabs.Panel value="history" pt="md">
            <Stack>
              {reports}
              <Title order={4}>旧系统校准记录（全局）</Title>
              <CalibrationHistory />
            </Stack>
          </Tabs.Panel>

          <Tabs.Panel value="certificates" pt="md">
            <Stack>
              {reports}
              <CertificateViewer />
            </Stack>
          </Tabs.Panel>
        </Tabs>
      </Stack>

      {/* Calibration Method Boundary Modal */}
      <CalibrationWizard
        opened={wizardOpen}
        onClose={() => setWizardOpen(false)}
        onOpenPathCalibration={openPath}
        pathUnavailableReason={pathUnavailableReason}
        busy={workspaceBusy}
      />
    </Container>
  );
}
