import test from 'node:test'
import assert from 'node:assert/strict'
import { pathsThroughPart, loadDraft, storeDraft, resolveCalibrationWorkspaceMode } from '../src/components/SystemCalibration/calibrationTask.ts'

test('部件同时检查正常路径与参考路径，接头编号不会与同名节点混淆', () => {
  const a = { node_ids:['shared'],connection_ids:['c1'],calibration_node_ids:[],calibration_connection_ids:['ref'] }
  const b = { node_ids:['shared','ref'],connection_ids:['c2'],calibration_node_ids:[],calibration_connection_ids:[] }
  assert.deepEqual(pathsThroughPart([a,b], 'node:shared'),[a,b])
  assert.deepEqual(pathsThroughPart([a,b], 'edge:ref'),[a])
  assert.deepEqual(pathsThroughPart([a,b], 'edge:missing'),[])
})
test('本机草稿按实验室与暗室读取，损坏内容不能恢复', () => {
  const rows=new Map<string,string>()
  const storage={getItem:(key:string)=>rows.get(key)??null,setItem:(key:string,value:string)=>{rows.set(key,value)}}
  const draft={kind:'maintenance' as const, topology:'t',revision:3,mode:'dl',part:'edge:c1'}
  storeDraft(storage,'a','b',draft)
  assert.deepEqual(loadDraft(storage,'a','b'),draft)
  assert.equal(loadDraft(storage,'other','b'),null)
  assert.equal(loadDraft(storage,'a','new'),null)
  for(const key of rows.keys())rows.set(key,'{"kind":"maintenance"}')
  assert.equal(loadDraft(storage,'a','b'),null)
})
test('无暗室实验室自动分流至传导校准工作台，有暗室实验室允许双向切换', () => {
  assert.equal(resolveCalibrationWorkspaceMode(null, 'ota'), 'conducted')
  assert.equal(resolveCalibrationWorkspaceMode(undefined, 'ota'), 'conducted')
  assert.equal(resolveCalibrationWorkspaceMode('', 'ota'), 'conducted')
  assert.equal(resolveCalibrationWorkspaceMode('chamber-1', 'ota'), 'ota')
  assert.equal(resolveCalibrationWorkspaceMode('chamber-1', 'conducted'), 'conducted')
})
