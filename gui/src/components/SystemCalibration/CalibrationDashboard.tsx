import { Alert, Grid, Group, Paper, Stack, Text, ThemeIcon } from '@mantine/core';
import { IconCertificate, IconChartLine } from '@tabler/icons-react';
import { BaselineCalibrationCard } from './BaselineCalibrationCard';

export function CalibrationDashboard() {
  return (
    <Stack gap="md" data-testid="system-calibration-overview">
      <Grid data-testid="system-calibration-summary">
        <Grid.Col span={{ base: 12, sm: 6, md: 3 }}>
          <Paper p="md" withBorder>
            <Group justify="apart">
              <div>
                <Text size="xs" c="dimmed" tt="uppercase" fw={700}>
                  最新证书状态
                </Text>
                <Text size="xl" fw={700} mt={4}>
                  未知
                </Text>
              </div>
              <ThemeIcon size={40} radius="md" variant="light" color="gray">
                <IconCertificate size={22} />
              </ThemeIcon>
            </Group>
            <Text size="xs" c="dimmed" mt="sm">
              当前首页未接入可验证的证书来源
            </Text>
          </Paper>
        </Grid.Col>
        <Grid.Col span={{ base: 12, sm: 6, md: 3 }}>
          <Paper p="md" withBorder>
            <Group justify="apart">
              <div>
                <Text size="xs" c="dimmed" tt="uppercase" fw={700}>
                  TRP 精度
                </Text>
                <Text size="xl" fw={700} mt={4}>
                  未知
                </Text>
              </div>
              <ThemeIcon size={40} radius="md" variant="light" color="gray">
                <IconChartLine size={22} />
              </ThemeIcon>
            </Group>
            <Text size="xs" c="dimmed" mt="sm">
              当前首页未接入可验证的 TRP 验证结果
            </Text>
          </Paper>
        </Grid.Col>
        <Grid.Col span={{ base: 12, sm: 6, md: 3 }}>
          <Paper p="md" withBorder>
            <Group justify="apart">
              <div>
                <Text size="xs" c="dimmed" tt="uppercase" fw={700}>
                  TIS 精度
                </Text>
                <Text size="xl" fw={700} mt={4}>
                  未知
                </Text>
              </div>
              <ThemeIcon size={40} radius="md" variant="light" color="gray">
                <IconChartLine size={22} />
              </ThemeIcon>
            </Group>
            <Text size="xs" c="dimmed" mt="sm">
              当前首页未接入可验证的 TIS 验证结果
            </Text>
          </Paper>
        </Grid.Col>
        <Grid.Col span={{ base: 12, sm: 6, md: 3 }}>
          <Paper p="md" withBorder>
            <Group justify="apart">
              <div>
                <Text size="xs" c="dimmed" tt="uppercase" fw={700}>
                  可重复性
                </Text>
                <Text size="xl" fw={700} mt={4}>
                  未知
                </Text>
              </div>
              <ThemeIcon size={40} radius="md" variant="light" color="gray">
                <IconChartLine size={22} />
              </ThemeIcon>
            </Group>
            <Text size="xs" c="dimmed" mt="sm">
              当前首页未接入可验证的重复性结果
            </Text>
          </Paper>
        </Grid.Col>
      </Grid>
      <Alert color="gray" title="系统校准状态未知">
        当前首页未接入可验证的系统证书、TRP/TIS 或重复性证据，不展示精度、合格率或趋势。
      </Alert>
      <Alert color="gray" title="方法边界">
        基线状态不代表系统证书或 TRP/TIS 验证
      </Alert>
      <BaselineCalibrationCard />
    </Stack>
  );
}

