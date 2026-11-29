import assert from 'node:assert/strict'
import test from 'node:test'
import {standardResponseCount} from './standardClock.ts'

test('以本次填报的十进制车速和时长确定文件响应数，包含两端',()=>{
  for (const [speed,duration,count] of [[1,30.78,400],[120,0.9,1401],[312.5,34.56,140001],
    [312.5,34.56000000000001,140002],[120,66.6,103601],[1e-7,.001,2],[0,120,2]])
    assert.equal(standardResponseCount(speed,duration),count)
})
