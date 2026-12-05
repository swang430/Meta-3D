import { useState, type ReactNode } from 'react'
import { Alert, Box, SegmentedControl, Stack, Tabs, Text } from '@mantine/core'
import { ConductedTopologyLibrary } from './ConductedTopologyLibrary'
import { LabOverview } from './LabOverview'

export type LabWorkspaceView = 'labWorkspace' | 'equipment' | 'probeManager' | 'topologyEditor'

export function LabWorkspace({ view, onNavigate, children }: {
  view: LabWorkspaceView
  onNavigate: (view: LabWorkspaceView) => void
  children: ReactNode
}) {
  const [rfMode,setRfMode]=useState('chamber')
  return (
    <Stack gap="md" style={{ minWidth: 0 }}>
      <Text size="sm" c="dimmed">使用顶部所选LabProfile；总览是当前配置与运行快照，不是历史执行冻结证据。</Text>
      <Tabs value={view} onChange={next => {
        if (next === 'labWorkspace' || next === 'equipment' || next === 'probeManager' || next === 'topologyEditor') {
          onNavigate(next)
        }
      }}>
        <Tabs.List aria-label="实验室配置子视图">
          <Tabs.Tab value="labWorkspace">总览</Tabs.Tab>
          <Tabs.Tab value="equipment">仪器资源</Tabs.Tab>
          <Tabs.Tab value="probeManager">探头与暗室</Tabs.Tab>
          <Tabs.Tab value="topologyEditor">射频拓扑</Tabs.Tab>
        </Tabs.List>
      </Tabs>
      {view === 'equipment' && <Alert color="blue">
        仪器资源为全局配置，并非所选LabProfile已同步绑定。保存后分类HAL激活；同步到LabProfile仍需单独操作。
      </Alert>}
      <Box style={{ minWidth: 0 }}>
        {view === 'topologyEditor' && <SegmentedControl mb="md" aria-label="射频拓扑类型" value={rfMode} onChange={setRfMode}
          data={[{value:'chamber',label:'暗室与开关接线'},{value:'conducted',label:'传导直连接线'}]}/>}
        {view === 'labWorkspace' ? <LabOverview /> : view==='topologyEditor' ? <>
          <div hidden={rfMode==='conducted'}>{children}</div>
          {rfMode==='conducted'&&<ConductedTopologyLibrary/>}
        </> : children}
      </Box>
    </Stack>
  )
}
