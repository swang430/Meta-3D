import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Alert, Badge, Button, Group, Loader, Paper, ScrollArea, Stack, Table, Text, Title } from '@mantine/core';
import { getRehearsal, listRehearsals, rehearsalDownload } from '../../api/systemCalibrationReadService';
import type { components } from '../../types/api.generated';

type Summary = components['schemas']['RehearsalSummary'];
const limit = 20;
const states: Record<string, string> = {
  running: '进行中', waiting_manual: '等待确认', paused_failure: '已暂停', failed: '失败',
  cancelled: '已取消', interrupted: '已中断', cleanup_unconfirmed: '清理未核实',
};
const kindName = (row: Summary) => row.kind === 'batch' ? '通路批量演练' : '传导端口演练';
const coverage = (row: Summary) => row.completed + ' / ' + (row.total ?? '未知');
function db(value?: number | null) {
  if (value == null) return '未记录';
  return (value !== 0 && Math.abs(value) < 1e-4 ? value.toExponential(4) : value.toFixed(4)) + ' dB';
}

export function RehearsalReports({ labId }: { labId: string }) {
  const [offset, setOffset] = useState(0);
  const [selected, select] = useState<Summary | null>(null);
  const list = useQuery({
    queryKey: ['calibration-rehearsals', labId, offset],
    queryFn: () => listRehearsals(labId, offset, limit),
    retry: false, refetchOnMount: 'always',
  });
  const page = list.isSuccess && list.fetchStatus === 'idle' ? list.data : undefined;
  const choice = page?.items.find(r => r.id === selected?.id && r.kind === selected.kind);
  function changePage(next: number) {
    setOffset(next);
    select(null);
  }

  return <Paper withBorder p="md" data-testid="rehearsal-reports" style={{ overflowWrap: 'anywhere' }}>
    <Stack gap="sm">
      <Group justify="space-between">
        <Title order={4}>当前实验室的模拟演练报告</Title>
        <Button size="xs" variant="light" loading={list.isFetching}
          onClick={() => void list.refetch()}>刷新演练记录</Button>
      </Group>
      <Text size="sm" c="orange.9">模拟演练，非实测，不是校准证书。仅完整记录可下载，不参与正式判定或功率补偿。</Text>
      {list.isError || list.isPaused ? <Alert color="red">未能读取演练列表，请检查连接后刷新。</Alert>
        : !page ? <Loader size="sm" />
        : page.items.length === 0 ? <Text c="dimmed">本页暂无模拟演练记录</Text>
        : <ScrollArea><Table striped miw={740}>
          <Table.Thead><Table.Tr>
            <Table.Th>类型与编号</Table.Th><Table.Th>记录时间（UTC）</Table.Th>
            <Table.Th>状态</Table.Th><Table.Th>已完成 / 总项数</Table.Th><Table.Th>操作</Table.Th>
          </Table.Tr></Table.Thead>
          <Table.Tbody>{page.items.map(row => <Table.Tr key={row.kind + row.id}>
            <Table.Td>{kindName(row)}<Text size="xs">{row.id}</Text></Table.Td>
            <Table.Td>{new Date(row.created_at).toISOString().slice(0, 19).replace('T', ' ')}</Table.Td>
            <Table.Td><Badge color={row.complete ? 'blue' : 'gray'}>
              {row.complete ? '演练完成' : states[row.status] ?? '证据不完整'}
            </Badge></Table.Td>
            <Table.Td>{coverage(row)}</Table.Td>
            <Table.Td><Button size="xs" variant="subtle" aria-label={'查看演练 ' + row.id}
              onClick={() => select(row)}>查看演练</Button></Table.Td>
          </Table.Tr>)}</Table.Tbody>
        </Table></ScrollArea>}
      {page && <Group>
        <Text size="sm">共 {page.total} 条</Text>
        <Button size="xs" variant="default" disabled={!offset}
          onClick={() => changePage(Math.max(offset - limit, 0))}>上一页演练</Button>
        <Button size="xs" variant="default" disabled={offset + limit >= page.total}
          onClick={() => changePage(offset + limit)}>下一页演练</Button>
      </Group>}
      {choice && <ReportDetail key={choice.kind + choice.id} choice={choice} />}
    </Stack>
  </Paper>;
}

function ReportDetail({ choice }: { choice: Summary }) {
  const lab = choice.lab_id;
  const query = useQuery({
    queryKey: ['calibration-rehearsal', lab, choice.kind, choice.id],
    queryFn: () => getRehearsal(lab, choice), retry: false, refetchOnMount: 'always',
  });
  if (query.isError || query.isPaused) {
    return <Alert color="red">未能核实这条记录，请刷新演练记录后重试。</Alert>;
  }
  if (!query.data || query.isFetching) return <Loader size="sm" />;
  const detail = query.data;
  const batch = detail.kind === 'batch';
  return <Stack gap="xs" data-testid="rehearsal-detail">
    <Group justify="space-between">
      <Text fw={600}>{kindName(detail)} · {detail.id} · 已完成 {coverage(detail)}</Text>
      {detail.complete && <Group gap="xs">
        {(['pdf', 'csv'] as const).map(format =>
          <Button key={format} size="xs" component="a" href={rehearsalDownload(lab, detail, format)}
            download>下载 {format.toUpperCase()}</Button>)}
      </Group>}
    </Group>
    {detail.reason && <Alert color="yellow">{detail.reason}</Alert>}
    <Text size="sm" style={{ whiteSpace: 'pre-line' }}>{detail.scope}</Text>
    <Text size="sm">{detail.method}</Text>
    {detail.rows.length > 0 && <ScrollArea><Table miw={760} withTableBorder>
      <Table.Thead><Table.Tr>
        <Table.Th>{batch ? '通路与输出口' : '电缆与端口'}</Table.Th>
        <Table.Th>频率</Table.Th><Table.Th>来源与输入</Table.Th>
        <Table.Th>{batch ? '源端前 / 接收 / 源端后' : '接收样本'}（dBm）</Table.Th>
        <Table.Th>演练损耗</Table.Th>
      </Table.Tr></Table.Thead>
      <Table.Tbody>{detail.rows.map((row, i) => <Table.Tr key={i}>
        <Table.Td>{row.label}</Table.Td><Table.Td>{row.frequency_mhz} MHz</Table.Td>
        <Table.Td>{row.input_label}{batch ? <>
          <Text size="xs">参考位置：{row.reference_antenna} · 请求功率：{row.requested_power_dbm} dBm</Text>
          <Text size="xs">接收线缆：{db(row.receive_cable_loss_db)} · {row.receive_cable_source ?? '来源未知'}</Text>
          {row.expected_loss_db != null && <Text size="xs">期望损耗：{db(row.expected_loss_db)}</Text>}
        </> : '：' + db(row.input_loss_db)}</Table.Td>
        <Table.Td>{row.samples.map(s => batch
          ? [s.source_before_dbm, s.received_dbm, s.source_after_dbm].join(' / ')
          : s.received_dbm).join('；')}</Table.Td>
        <Table.Td>{db(row.loss_db)}
          {batch && <Text size="xs">标准差：{db(row.sample_std_db)}</Text>}
        </Table.Td>
      </Table.Tr>)}</Table.Tbody>
    </Table></ScrollArea>}
  </Stack>;
}
