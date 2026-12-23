/**
 * "Models" tab — lets the user inspect the ModelEvaluation/temp.txt
 * benchmark tables for each AI task/purpose and choose which local
 * Ollama model to use for each one.
 */

import { useState } from 'react'
import {
  EVALUATION_NOTE,
  getSelectedModels,
  saveSelectedModels,
  TASK_BENCHMARKS,
  type TaskKey,
  type TaskModels,
} from '../lib/modelConfig'
import { OLLAMA_URL, type LocalAIStatus } from '../lib/localAI'

interface ModelsPanelProps {
  localAI: LocalAIStatus | null
}

export default function ModelsPanel({ localAI }: ModelsPanelProps) {
  const [models, setModels] = useState<TaskModels>(() => getSelectedModels())
  const [customInputs, setCustomInputs] = useState<Record<TaskKey, string>>({
    resumeParsing: '',
    eligibility: '',
    fieldMatching: '',
  })
  const [savedMsg, setSavedMsg] = useState<string | null>(null)

  const selectModel = (task: TaskKey, model: string) => {
    const trimmed = model.trim()
    if (!trimmed) return
    const next = { ...models, [task]: trimmed }
    setModels(next)
    saveSelectedModels(next)
    setSavedMsg(`Saved ${trimmed} for ${TASK_BENCHMARKS.find((t) => t.key === task)?.title}`)
  }

  return (
    <div className="panel-stack">
      <section className="card">
        <h3 className="card-title">Local AI Models (Ollama on your computer)</h3>
        <p className="card-sub">
          All AI tasks run on <strong>your own computer</strong> via Ollama (
          <code>{OLLAMA_URL}</code>). Choose a model for each task below using
          the benchmark results shown below.
          Each evaluated model automatically uses its best-tested prompt and
          Ollama configuration.
        </p>

        <div className="model-status-banner">
          <span
            className={`chip ${localAI?.reachable ? 'parse-ok' : 'chip-error'}`}
          >
            {localAI
              ? localAI.reachable
                ? 'Ollama ready ✓'
                : 'Ollama / model attention needed'
              : 'Checking Ollama…'}
          </span>
          {localAI?.detail && <span className="dim">{localAI.detail}</span>}
          {localAI?.gpuModels && (
            <span className={localAI.gpuModels.length > 1 ? 'chip chip-error' : 'dim'}>
              GPU-loaded models: {localAI.gpuModels.join(', ') || 'none'}
            </span>
          )}
          {localAI?.gpuCheckError && (
            <span className="field-error">{localAI.gpuCheckError}</span>
          )}
          {savedMsg && <span className="parse-ok">{savedMsg}</span>}
        </div>
      </section>

      {TASK_BENCHMARKS.map((spec) => {
        const current = models[spec.key]
        const isKnown = spec.rows.some((r) => r.model === current)
        const currentPulled = localAI?.modelsStatus?.[current]

        return (
          <section key={spec.key} className="card">
            <div className="model-task-header">
              <div>
                <h3 className="card-title">{spec.title}</h3>
                <p className="card-sub">{spec.description}</p>
              </div>
              <div className="model-active-badge">
                <span className="dim">Active:</span>{' '}
                <code>{current}</code>
                {currentPulled === true && (
                  <span className="chip parse-ok">Pulled ✓</span>
                )}
                {currentPulled === false && (
                  <span className="chip chip-error">
                    Not pulled — run: ollama pull {current}
                  </span>
                )}
              </div>
            </div>

            <div className="eval-table-title">{spec.tableTitle}</div>
            <div className="eval-table-wrap">
              <table className="eval-table">
                <thead>
                  <tr>
                    <th>Use</th>
                    <th>Model (Best Test)</th>
                    <th>Out % (/100)</th>
                    <th>Speed Scale</th>
                  </tr>
                </thead>
                <tbody>
                  {spec.rows.map((row) => {
                    const checked = current === row.model
                    return (
                      <tr
                        key={row.model}
                        className={checked ? 'eval-row-selected' : ''}
                        onClick={() => selectModel(spec.key, row.model)}
                      >
                        <td>
                          <input
                            type="radio"
                            name={`model-${spec.key}`}
                            checked={checked}
                            onChange={() => selectModel(spec.key, row.model)}
                            aria-label={`Select ${row.model} for ${spec.title}`}
                          />
                        </td>
                        <td>
                          <code>{row.model}</code>{' '}
                          <span className="dim">({row.bestTest})</span>
                        </td>
                        <td className="eval-num">{row.outPercent}</td>
                        <td className="eval-num">{row.speedScale}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
            </div>

            <div className="custom-model-row">
              <label className="dim" htmlFor={`custom-${spec.key}`}>
                Or use another pulled Ollama model:
              </label>
              <input
                id={`custom-${spec.key}`}
                type="text"
                className="start-input"
                placeholder={
                  isKnown ? 'e.g. phi4-mini:3.8b-q4_K_M' : current
                }
                value={customInputs[spec.key]}
                onChange={(e) =>
                  setCustomInputs((prev) => ({
                    ...prev,
                    [spec.key]: e.target.value,
                  }))
                }
              />
              <button
                type="button"
                className="btn btn-ghost btn-small"
                disabled={!customInputs[spec.key].trim()}
                onClick={() => {
                  selectModel(spec.key, customInputs[spec.key])
                  setCustomInputs((prev) => ({ ...prev, [spec.key]: '' }))
                }}
              >
                Use model
              </button>
            </div>
          </section>
        )
      })}

      <p className="dim eval-note">{EVALUATION_NOTE}</p>
    </div>
  )
}
