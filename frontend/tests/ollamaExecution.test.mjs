import test from 'node:test'
import assert from 'node:assert/strict'
import { assertSingleGpuModel, runExclusive } from '../src/lib/ollamaExecution.ts'

test('GPU check accepts no loaded model or the requested model', () => {
  assert.doesNotThrow(() => assertSingleGpuModel([], 'example'))
  assert.doesNotThrow(() => assertSingleGpuModel([
    { name: 'example:latest', size_vram: 42 },
    { name: 'cpu-only', size_vram: 0 },
  ], 'example'))
})

test('GPU check rejects another loaded GPU model or multiple GPU models', () => {
  assert.throws(() => assertSingleGpuModel([
    { name: 'other', size_vram: 10 },
  ], 'example'), /GPU already holds other/)
  assert.throws(() => assertSingleGpuModel([
    { name: 'example', size_vram: 10 },
    { name: 'other', size_vram: 20 },
  ], 'example'), /GPU already holds/)
})

test('exclusive work runs sequentially and continues after failure', async () => {
  const events = []
  const first = runExclusive('test', async () => {
    events.push('first start')
    await new Promise((resolve) => setTimeout(resolve, 10))
    events.push('first end')
    throw new Error('expected')
  })
  const second = runExclusive('test', async () => {
    events.push('second')
    return 2
  })
  await assert.rejects(first, /expected/)
  assert.equal(await second, 2)
  assert.deepEqual(events, ['first start', 'first end', 'second'])
})
