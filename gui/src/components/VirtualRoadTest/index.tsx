import type { Choice } from './TestChannelPicker'
import { Stack, Title } from '@mantine/core'
import ScenarioLibrary from './ScenarioLibrary'

export type ExecutionLink = { id: string; mode: import('../../types/roadTest').TestMode }
export type SceneHistoryLink = (scene: { id: string; name: string }, execution?: ExecutionLink) => void

export function VirtualRoadTest({ onViewHistory,initialChoice }: { onViewHistory: SceneHistoryLink;initialChoice?:Choice|null }) {
  return <Stack>
    <Title order={3}>场景测试库</Title>
    <ScenarioLibrary initialChoice={initialChoice} onViewHistory={onViewHistory} />
  </Stack>
}
