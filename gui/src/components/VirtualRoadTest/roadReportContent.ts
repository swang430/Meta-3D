import type { ReportContentData } from '../../types/report'

// 详情弹窗已经转换过，归档保留服务器的平铺执行字段。只整理展示，不回写报告。
export function roadReportContent(data: ReportContentData): ReportContentData {
  if (data.execution || !['digital_twin', 'conducted', 'ota'].includes(data.mode ?? '')) return data
  const { mode, status, start_time, end_time, duration_s, notes } =
    data as ReportContentData & ReportContentData['execution']
  return { ...data, source: 'road_test', execution: { mode, status, start_time, end_time, duration_s, notes } }
}
