// 使用已完成首次配置的独立全模拟实验室，只读状态，不调用切换、重载或连接。
async (page) => {
  const status = await page.request.get('/api/v1/instruments/hal/status')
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
}
