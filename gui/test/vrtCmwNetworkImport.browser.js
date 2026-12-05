import assert from 'node:assert/strict'

export async function verifyMockDeviceReady(page, openModal) {
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url()).pathname
    const data = url.endsWith('/executions/sample') ? {mode:'conducted',scenario_id:'scenario',config:{conducted:{
      scenario_id:'scenario',scenario_snapshot:{name:'高速道路 LTE B41',network:{type:'LTE',band:'B41',bandwidth_mhz:20}},
      diagnostic:{}, topology_id:'direct',asset:{name:'原工程',instrument_path:'B41.smu',sha256:'c'.repeat(64)},
      binding:{execution_mode:'simulated',simulated_device_project:true},ready:true,reasons:[],port_mapping:[]}}} :
      url.endsWith('/status') ? {status:'idle',warnings:[]} : url.endsWith('/metrics') ? {observations:[]} : {labs:[],assets:[],topologies:[]}
    await route.fulfill({json:data})
  })
  await openModal()
  await page.getByText(/服务端状态 等待启动/).waitFor()
  assert.equal(await page.getByRole('button',{name:'启动传导测试'}).isEnabled(),true)
  assert.equal(await page.getByRole('button',{name:/按用例配置基站/}).count(),0)
}

export async function verifyPartialDiagnostic(page, openModal) {
  await page.route('**/api/**',async route=>{
    const url=new URL(route.request().url()).pathname
    let data={}
    if (url.endsWith('/executions/sample')) data={mode:'conducted',status:'stopped',diagnostic_result:'partial',scenario_id:'scenario',
      config:{conducted:{scenario_id:'scenario',diagnostic:{},ready:false,port_mapping:[],reasons:[]}}}
    if (url.endsWith('/status')) data={status:'stopped',diagnostic_result:'partial',warnings:[]}
    if (url.endsWith('/metrics')) data={observations:[{metric:'dl_throughput_mbps',value:12.375,unit:'Mbps',
      provenance:'diagnostic_measured',sampled_at:'2026-01-01T00:00:00Z',window_id:'valid-window',statistical_basis_subframes:1000}]}
    if (url.endsWith('/options')) data={labs:[],topologies:[],assets:[]}
    await route.fulfill({json:data})
  })
  await openModal()
  await page.getByText(/服务端状态 部分完成/).waitFor({timeout:3500})
  await page.getByText(/已保留完整吞吐窗口/).waitFor()
  await page.getByRole('row').filter({hasText:'12.375 Mbps'}).waitFor()
  assert.equal(await page.getByRole('button',{name:'归档报告'}).count(),0)
}

export async function verifyPartialHistory(page,openModal) {
  const row=(name,status,result)=>({execution_id:name,scenario_name:name,mode:'conducted',status,diagnostic_result:result,
    conducted:{diagnostic:{},binding:{execution_mode:'real'}},progress_percent:75})
  await page.route('**/api/**',route=>route.fulfill({json:[
    row('部分诊断','stopped','partial'),row('手动停止','stopped',null),row('完整诊断','completed',null)]}))
  await openModal()
  await page.getByRole('row').filter({hasText:'部分诊断'}).getByText('部分完成',{exact:true}).waitFor({timeout:3500})
  await page.getByRole('row').filter({hasText:'手动停止'}).getByText('已停止',{exact:true}).waitFor()
  await page.getByRole('row').filter({hasText:'完整诊断'}).getByText('已完成',{exact:true}).waitFor()
  assert.equal(await page.getByRole('button',{name:'查看报告'}).count(),0)
}

export async function verifyDiagnosticWindow(page, openModal) {
  let finished=false
  await page.route('**/api/**',async route=>{
    const url=new URL(route.request().url()).pathname
    let data={}
    if (url.endsWith('/executions/sample')) data={mode:'conducted',scenario_id:'scenario',config:{conducted:{
      scenario_id:'scenario',scenario_version:'1',diagnostic:{four_cables_confirmed:true,rf1c_confirmed:true},
      test_settings:{traffic:{type:'cmw_dl_throughput',direction:'DL'}},ready:false,reasons:[],port_mapping:[]}}}
    if (url.endsWith('/status')) data={status:finished?'completed':'running',warnings:[]}
    if (url.endsWith('/metrics')) data={observations:!finished?[]:[{metric:'dl_throughput_mbps',value:12.375,unit:'Mbps',source:'RealCmw500Driver',
      provenance:'diagnostic_measured',sampled_at:'2026-01-01T00:00:01Z',window_id:'W-offline-123',statistical_basis_subframes:1000,
      source_frame_time_s:null,device_playback_time_s:null}]}
    if (url.endsWith('/options')) data={labs:[],assets:[],topologies:[]}
    await route.fulfill({json:data})
  })
  await openModal()
  await page.getByText('暂无服务端采样记录。',{exact:true}).waitFor()
  await page.getByText(/服务端状态 运行中/).waitFor()
  finished=true
  await page.getByRole('button',{name:'重新读取执行状态'}).click()
  await page.getByText(/服务端状态 执行完成/).waitFor()
  const row=page.getByRole('row').filter({hasText:'12.375 Mbps'})
  await row.getByText(/真机诊断实测/).waitFor({timeout:3500})
  assert.match(await row.innerText(),/W-offline-123/)
  assert.match(await row.innerText(),/1000 子帧/)
  assert.equal(await page.getByRole('button',{name:'归档报告'}).count(),0)
}

// 组件交互回归，所有 HTTP 为测试夹具；不是现场记录，也不是仪器执行证据。
export async function verifyCmwNetworkImport(page, openModal) {
  const id = 'e2100000-0000-4000-8000-000000000001'
  const original = {expected_network:'LTE', band:'B41', center_frequency_mhz:2565, bandwidth_mhz:20,
    lte_rs_epre_dbm:-81, lte_window_subframes:1000}
  const scenario = {name:'高速道路',network:{type:'5G_NR',band:'n41',bandwidth_mhz:20},
    traffic:{type:'ftp',direction:'DL',data_rate_mbps:80},kpi_definitions:[]}
  let applied, commands = 0
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url()).pathname
    let data = {}
    if (url.endsWith('/options')) data = {labs:[],assets:[],topologies:[]}
    if (url.endsWith('/calibrations')) data = []
    if (url.endsWith('/cmw-lte-network-sources')) data = [{execution_id:id,test_case_id:'case-1',test_case_name:'离线样本 LTE',settings:original}]
    if (url.endsWith('/prepare')) {
      applied = route.request().postDataJSON().test_settings
      data = {scenario_id:'scenario',scenario_snapshot:scenario,scenario_version:'1',binding:{execution_mode:'real'},ready:false,
        port_mapping:[],reasons:[],pending_checks:[],test_settings:applied}
    }
    if (url.endsWith('/control') || url.endsWith('/executions') || url.includes('configure-idle')) commands++
    await route.fulfill({json:data})
  })
  await openModal()
  const dialog = page.getByRole('dialog',{name:'传导测试准备与执行'})
  await dialog.getByRole('button',{name:'从已跑通的 CMW500 用例带入网络'}).click({timeout:3500})
  await dialog.getByRole('textbox',{name:'来源用例与执行记录'}).click()
  await page.getByRole('option',{name:/离线样本 LTE/}).click()
  await dialog.getByRole('button',{name:'采用此网络并测量 CMW 下行吞吐'}).click()
  const frequency = dialog.getByRole('textbox',{name:'中心频率（MHz）',exact:true})
  assert.equal(await frequency.inputValue(),'2565')
  await dialog.getByRole('checkbox',{name:/真机传导诊断/}).check({timeout:3500})
  const next = page.waitForRequest(req => req.url().endsWith('/prepare') &&
    req.postDataJSON()?.test_settings?.center_frequency_mhz === 2555)
  await frequency.fill('2555')
  const settings = (await next).postDataJSON().test_settings
  assert.equal(settings.source_execution_id,id)
  assert.equal(settings.traffic.type,'cmw_dl_throughput')
  assert.equal(settings.traffic.direction,'DL')
  assert.equal(settings.traffic.data_rate_mbps ?? null,null)
  assert.equal(settings.lte_window_subframes,1000)
  assert.equal(commands,0)
}
