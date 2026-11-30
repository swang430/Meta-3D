// 编译期验收：下面的类型来自公开的 HTTP 操作，不是面板自己的手写定义。
import type { paths } from '../src/types/api.generated'

type Budget = paths['/api/v1/channel-assets/mpdb-projects/budget-comparisons']['post']['requestBody']['content']['multipart/form-data']
type Purpose = paths['/api/v1/channel-assets/mpdb-projects/purpose-evaluations']['post']['requestBody']['content']['multipart/form-data']
declare const file: File
const budget: Budget = { archive: file, members: file }
const purpose: Purpose = { ...budget, asc: file }
const withoutAsc: Purpose = { ...budget }
const form = new FormData()
form.append('archive', budget.archive, 'original.zip')
// @ts-expect-error 纯文本不是二进制文件
const wrong: Budget = { ...budget, archive: 'original.zip' }
