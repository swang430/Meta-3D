// 已完成首次配置的独立全模拟实验室。仅在显式声明为临时库时模拟提交后回执丢失。
async (page, { temporaryLab = false } = {}) => {
  const status = await page.request.get(new URL('/api/v1/instruments/hal/status', page.url()).href)
  if (!status.ok()) throw new Error('无法核对模拟环境')
  const data = await status.json()
  if (data.runtime_state !== 'ready' || data.mode !== 'mock' ||
      Object.keys(data.driver_modes).length !== 7 ||
      !Object.values(data.driver_modes).every(value => value === 'mock')) {
    throw new Error('需要完整的七类模拟驱动')
  }
  await page.getByRole('tab', { name: '实验室配置', exact: true }).click()
  await page.getByRole('tab', { name: '仪器资源', exact: true }).click()
  const check = async () => {
    await page.getByText('默认方式：模拟', { exact: true }).waitFor()
    await page.getByText('全部为模拟驱动', { exact: true }).waitFor()
    await page.getByText('上次检查：通过', { exact: true }).nth(6).waitFor()
    if (await page.getByText('模拟驱动', { exact: true }).count() !== 7) throw new Error('缺少逐类模拟身份')
  }
  await check()
  const refreshed = page.waitForResponse(response => response.url().endsWith('/instruments/hal/status'))
  await page.getByRole('button', { name: '读取驱动状态' }).click()
  if (!(await refreshed).ok()) throw new Error('读取失败')
  await check()
  if (!temporaryLab) return
  const lab = page.getByRole('textbox', { name: '当前 LabProfile' })
  if (!(await lab.inputValue()).startsWith('P0-10 独立模拟实验室')) throw new Error('非专用模拟实验室')
  const writes = []
  page.on('request', request => {
    if (/\/(driver-mode|hal\/activate)$/.test(request.url())) writes.push(request.method())
  })
  await page.route('**/instruments/channelEmulator/driver-mode', async route => {
    if (route.request().postDataJSON().mode !== 'auto') throw new Error('仅测试跟随全局模拟')
    const committed = await route.fetch()
    if (!committed.ok()) throw new Error('测试前提：提交已成功')
    await route.abort()
  }, { times: 1 })
  const catalog = page.waitForResponse(response => response.url().endsWith('/instruments/catalog'))
  await page.getByText('⚙️ Auto', { exact: true }).first().click()
  if (!(await catalog).ok()) throw new Error('回执丢失后未重新取得目录')
  await check()
  await page.getByRole('button', { name: '替换 / 配置实装', exact: true }).first().click()
  await page.getByText('已保存驱动模式：auto', { exact: true }).waitFor()
  if (writes.join(',') !== 'PATCH') throw new Error('回执丢失后重发保存或激活')
}
