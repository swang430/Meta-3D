import type { getRehearsal, listRehearsals, rehearsalDownload } from '../src/api/systemCalibrationReadService'

type Detail = Awaited<ReturnType<typeof getRehearsal>>
type Page = Awaited<ReturnType<typeof listRehearsals>>
type Equal<A,B> = (<T>() => T extends A ? 1 : 2) extends (<T>() => T extends B ? 1 : 2) ? true : false
type Assert<T extends true> = T
export type ReportContract = [
  Assert<Equal<Page['items'][number]['kind'], 'batch' | 'conducted'>>,
  Assert<Equal<Detail['formal_eligible'], false>>,
  Assert<Equal<Detail['rows'][number]['loss_db'], number | null>>,
  Assert<Equal<Parameters<typeof rehearsalDownload>[2], 'csv' | 'pdf'>>,
]
