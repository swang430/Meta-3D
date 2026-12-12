// 测试数据：新临时库中运行 python -m tests.pc04a13_browser_fixture，详见该文件的空库与全模拟保护。
// node gui/test/p2151Batch.browser.js --samples 单独生成自备合成样本；界面回归入口为 exerciseBatch(page, base)。
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

const frequencies=[2565,3500,3549.99]
export function samples(){
  const rows=['chain_id,frequency_mhz,sample_index,source_before_dbm,received_dbm,source_after_dbm,receive_cable_loss_db,receive_cable_source,expected_loss_db']
  for(let i=1;i<=32;i++)for(const [j,f] of frequencies.entries()){
    const loss=20+i+j
    for(let n=1;n<=5;n++)rows.push([`pc13-${String(i).padStart(2,'0')}-3`,f,n,-30,
      (-30-loss-2+(n-3)*.05).toFixed(2),-30,2,'自备合成接收线',loss].join(','))
  }
  return rows.join('\r\n')
}
if(process.argv[1]&&import.meta.url===pathToFileURL(process.argv[1]).href&&process.argv[2]==='--samples'){
  const out=join(mkdtempSync(join(tmpdir(),'p2151-')),'samples.csv')
  writeFileSync(out,'\uFEFF'+samples(),{flag:'wx'})
  console.log(out)
}

export async function exerciseBatch(page,base){
  const origin=new URL(base)
  assert(['localhost','127.0.0.1'].includes(origin.hostname)&&origin.port&&!['5173','8000'].includes(origin.port))
  const get=async path=>{
    const response=await page.request.get(origin.origin+'/api/v1'+path)
    assert(response.ok(),path)
    return response.json()
  }
  const labs=await get('/lab-profiles')
  const lab=(labs.items??labs).find(l=>l.name==='PC13完整模拟隔离实验室')
  assert(lab&&(await get('/instruments/hal/status')).mode==='mock','必须是本片全模拟临时库')
  const path=`/lab-profiles/${lab.id}/route-calibration-batches`
  assert.equal((await get(path)).length,0,'只在新库启动')
  await page.goto(origin.origin)
  await page.getByRole('textbox',{name:'当前 LabProfile',exact:true}).click()
  await page.getByRole('option').filter({hasText:lab.name}).click()
  await page.getByText('系统校准',{exact:true}).first().click()
  await page.getByRole('button',{name:'进入当前实验室射频拓扑'}).click()
  const panel=page.getByTestId('route-batch-panel')
  await page.getByRole('button',{name:'展开校准面板'}).click()
  const button=name=>panel.getByRole('button',{name,exact:true})
  const input=name=>panel.getByLabel(name,{exact:true})
  await button('全选已保存路径').click()
  await input('批量频点（MHz，逗号分隔）').fill(frequencies.join(','))
  await input('批量请求功率（dBm，不作实测值）').fill('-30')
  await input('按完整链路模型模拟（非实测）').check()
  await input('统一虚拟参考位置').fill('虚拟中心')
  await input('已核对清单的固定接线条件').check()
  await input('已确认请求功率及现场安全条件').check()
  await button('预览完整批清单').click()
  await panel.getByText(/pc13-01-3 · 2565 MHz.*pc13-32-3 · 3549.99 MHz/s).first().waitFor()
  const template=page.waitForEvent('download')
  await button('下载模拟样本模板').click()
  assert.equal((await template).suggestedFilename(),'模拟样本模板.csv')
  await input('批量模拟演练样本（CSV）').check()
  assert.equal(await input('自动继续虚拟步骤').isChecked(),false)
  await input('自动继续虚拟步骤').check()
  await input('模拟样本 CSV 内容').fill(samples())
  await button('预览完整批清单').click()
  await panel.getByText('服务器完整清单：96项',{exact:true}).waitFor()
  const calls=[]
  const observe=req=>{
    const url=new URL(req.url())
    if(url.pathname.includes(path))calls.push({method:req.method(),path:url.pathname,children:url.searchParams.getAll('run_ids').length})
  }
  page.on('request',observe)
  try{
    const response=page.waitForResponse(r=>r.url().endsWith(path)&&r.request().method()==='POST',{timeout:120000})
    const started=Date.now()
    await button('明确开始此批校准').click()
    await panel.getByText(/正在核实是否已受理/).first().waitFor()
    const reply=await response
    const acceptedMs=Date.now()-started
    assert.equal(reply.status(),202)
    const {job_id}=await reply.json()
    const detail=panel.getByTestId('batch-history-detail')
    await detail.getByText(/纯模拟软件任务已结束/).waitFor({timeout:900000})
    assert((await detail.textContent()).includes(job_id))
    assert((await detail.textContent()).includes('模拟96 · 失败0'))
    assert.equal(await detail.getByText('未读取对应记录',{exact:true}).count(),0)
    assert.equal(await detail.getByText('21.0000 dB · 模拟（非实测）',{exact:true}).count(),1)
    assert.equal(await detail.getByText('0.0791 dB · 模拟（非实测）',{exact:true}).count(),96)
    const result=panel.getByTestId('batch-route-review').getByTestId('mock-calibration-result')
    await result.locator('summary').click()
    const csv=page.waitForEvent('download')
    await result.getByRole('button',{name:'下载模拟演练 CSV（非正式报告）'}).click()
    assert((await csv).suggestedFilename().includes(job_id))
    assert.equal(calls.filter(c=>c.method==='POST'&&c.path.endsWith(path)).length,1)
    assert.equal(calls.filter(c=>c.path.endsWith('/continue')).length,0)
    assert(calls.filter(c=>c.children===96).length===1)
    assert(calls.reduce((total,c)=>total+c.children,0)<=3*96)
    const row=await get(path+'/'+job_id)
    assert(row.finalization_committed&&row.f64_control_released===null&&row.items.every(i=>i.virtual_step))
    const records=await get(path+'/'+job_id+'/children?'+new URLSearchParams(row.items.map(i=>['run_ids',i.run_id])))
    assert.equal(records.length,96)
    for(const {result:r} of records){
      const loss=20+Number(r.request.chain_id.split('-')[1])+frequencies.indexOf(r.request.frequency_mhz)
      assert(r.states.batch_finalization_id===row.finalization_id&&r.status==='simulated'&&r.formal_eligible===false)
      assert.equal(r.samples.length,5)
      assert(Math.abs(r.net_loss_db-loss)<1e-8)
      r.samples.forEach((s,n)=>assert(s.source_before_dbm===-30&&s.source_after_dbm===-30&&
        Math.abs(s.received_dbm-(-32-loss+(n-2)*.05))<1e-8))
    }
    return {job_id,acceptedMs,calls,items:records.length,samples:480}
  }finally{page.off('request',observe)}
}
