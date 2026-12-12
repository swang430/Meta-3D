import type { RunnerObservation } from '../../types/roadTest'

export function formatVrtNumber(value: number | null | undefined, missing = '未知'): string {
  if (value == null || !Number.isFinite(value)) return missing
  const rounded = Number(value.toFixed(3))
  if (value !== 0 && rounded === 0) return value < 0 ? '>-0.001' : '<0.001'
  return String(rounded)
}

// 批次键用未舍入的原始时间；没有播放记录的旧批次不从计时字段补值。
export function mockBatchPositions(samples: readonly RunnerObservation[]) {
  const positions = new Map<number, number>()
  for (const s of samples) {
    if (s.metric === 'playback_position_s' && s.provenance === 'simulated'
      && typeof s.time_s === 'number' && Number.isFinite(s.time_s) && s.time_s >= 0
      && typeof s.value === 'number' && Number.isFinite(s.value) && s.value >= 0) {
      positions.set(s.time_s, s.value)
    }
  }
  return positions
}
