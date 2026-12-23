export interface LoadedModel {
  name: string
  size_vram: number
}

let localQueue: Promise<unknown> = Promise.resolve()

// Web Locks also coordinates tabs on the same origin. The fallback
// coordinates requests within this tab.
export async function runExclusive<T>(
  ollamaUrl: string, work: () => Promise<T>, signal?: AbortSignal,
): Promise<T> {
  if (typeof navigator !== 'undefined' && navigator.locks) {
    return await navigator.locks.request(
      `intern-assist:ollama:${ollamaUrl}`, signal ? { signal } : {}, work,
    )
  }
  const execute = () => {
    signal?.throwIfAborted()
    return work()
  }
  const result = localQueue.then(execute, execute)
  localQueue = result.catch(() => undefined)
  return result
}

export async function getLoadedModels(ollamaUrl: string): Promise<LoadedModel[]> {
  const response = await fetch(`${ollamaUrl}/api/ps`, {
    signal: AbortSignal.timeout(5000),
  })
  if (!response.ok) throw new Error(`Cannot check Ollama GPU usage (HTTP ${response.status}).`)
  const data = await response.json() as { models?: LoadedModel[] }
  if (!Array.isArray(data.models) || data.models.some(
    (model) => typeof model.name !== 'string' || typeof model.size_vram !== 'number',
  )) {
    throw new Error('Ollama did not report GPU usage. Update Ollama and retry.')
  }
  return data.models
}

function canonicalName(name: string): string {
  const lastPart = name.split('/').at(-1) ?? name
  return lastPart.includes(':') ? name : `${name}:latest`
}

export function assertSingleGpuModel(models: LoadedModel[], requested: string): void {
  const gpuModels = models.filter((model) => model.size_vram > 0)
  if (gpuModels.length > 1 || gpuModels.some(
    (model) => canonicalName(model.name) !== canonicalName(requested),
  )) {
    throw new Error(
      `GPU already holds ${gpuModels.map((model) => model.name).join(', ')}. ` +
      'Wait for the model to unload, then retry.',
    )
  }
}
