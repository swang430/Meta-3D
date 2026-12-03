import { isAxiosError } from 'axios'

export function preparationError(error:unknown):string {
  const detail = isAxiosError(error) ? error.response?.data?.detail : undefined
  if(typeof detail==='string') return detail
  if(Array.isArray(detail)) return detail.map(item=>{
    const location = Array.isArray(item?.loc) ? item.loc.filter((part:unknown)=>part!=='body').join(' / ') : ''
    return [location,item?.msg].filter(Boolean).join(' · ')
  }).filter(Boolean).join('；') || '参数无法核对，请检查本次填写的内容。'
  return error instanceof Error ? error.message : '读取失败，请重试。'
}
