import {useState, type FormEvent} from 'react'
import {json, type Estimate, type Pilot} from './client'

const labels: Record<string, string> = {
  technical_rate: 'Falhas técnicas', citation_accuracy: 'Citações resolvidas', agreement: 'Concordância nos vereditos',
  false_support: 'Falso «sustentada»', coverage: 'Cobertura conclusiva', time_ratio: 'Tempo em relação à revisão manual',
  ece: 'Erro de calibração', cost_error: 'Desvio do custo estimado', budget_met: 'Dentro do orçamento',
  reuse: 'Usaria novamente', satisfaction: 'Satisfação',
}

export function RunEstimate({estimate}: {estimate: Estimate}) {
  return <div className="stack" aria-label="Estimativa da análise">
    <p><strong>{estimate.parts} trechos no escopo</strong></p>
    {estimate.citation_check && (estimate.citation_check.counts.missing + estimate.citation_check.counts.ambiguous > 0) &&
      <p>{estimate.citation_check.counts.missing + estimate.citation_check.counts.ambiguous} marcadores ainda estão sem fonte confirmada para julgar a referência original.</p>}
    {estimate.cost_usd === null || estimate.seconds === null ? <p>O projeto ainda precisa de uma análise concluída para estimar custo e duração com o modelo atual.</p>
      : <p>Estimativa de {estimate.cost_usd.toLocaleString('pt-BR', {style: 'currency', currency: 'USD', maximumFractionDigits: 6})}
          {' '}e {Math.max(1, Math.ceil(estimate.seconds / 60))} min com base em {estimate.sample} análises concluídas.</p>}
  </div>
}

function display(name: string, value: number | boolean | null) {
  if (value === null) return 'A medir'
  if (typeof value === 'boolean') return value ? 'Sim' : 'Não'
  return name === 'satisfaction' ? String(value) : name === 'ece' ? value.toFixed(3) : `${(value * 100).toFixed(1)}%`
}

export function PilotPanel({pilot, audit, token, saved}: {pilot: Pilot; audit: string; token: string; saved: () => Promise<void>}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (busy) return
    const form = new FormData(event.currentTarget)
    const data = Object.fromEntries([...form].map(([name, value]) => [name, Number(value)]))
    const record = {...data, manual_seconds: Math.round(data.manual_minutes * 60), tool_seconds: Math.round(data.tool_minutes * 60),
      reuse: data.reuse === 1}
    setBusy(true); setError('')
    try {
      await json(`/audits/${audit}/pilot`, token, 'PUT', record)
      await saved()
    } catch (reason) { setError(reason instanceof Error ? reason.message : 'Falha ao registrar o piloto.') }
    finally { setBusy(false) }
  }
  return <details className="details-card">
    <summary>Medições do piloto</summary>
    <div className="stack">
      <p>{pilot.sample} respostas de revisão · {pilot.conclusive_reviewed} vereditos conclusivos avaliados · {pilot.ece_sample} no cálculo de calibração</p>
      <table className="pilot-metrics"><thead><tr><th>Métrica</th><th>Medida</th><th>Meta</th></tr></thead>
        <tbody>{Object.entries(pilot.metrics).map(([name, item]) => <tr key={name}>
          <th scope="row">{labels[name]}</th><td>{display(name, item.value)}</td>
          <td>{typeof item.target === 'number' ? (item.direction === 'max' ? '≤ ' : '≥ ') : ''}{display(name, item.target)}
            {item.passed === true && ' · atingida'}{item.passed === false && ' · a melhorar'}</td>
        </tr>)}</tbody>
      </table>
      <form className="stack" onSubmit={(event) => void submit(event)}>
        <div className="columns">
          <label>Revisão manual em minutos<input type="number" name="manual_minutes" min="0.1" step="0.1" required defaultValue={pilot.record ? pilot.record.manual_seconds / 60 : undefined}/></label>
          <label>Revisão com Thesys em minutos<input type="number" name="tool_minutes" min="0.1" step="0.1" required defaultValue={pilot.record ? pilot.record.tool_seconds / 60 : undefined}/></label>
          <label>Citações com PDF na biblioteca<input type="number" name="citations_present" min="0" required defaultValue={pilot.record?.citations_present}/></label>
          <label>Citações ligadas ao PDF certo<input type="number" name="citations_correct" min="0" required defaultValue={pilot.record?.citations_correct}/></label>
          <label>Orçamento do capítulo em US$<input type="number" name="budget_usd" min="0" step="any" required defaultValue={pilot.record?.budget_usd}/></label>
          <label>Satisfação de 0 a 10<input type="number" name="rating" min="0" max="10" required defaultValue={pilot.record?.rating}/></label>
          <label>Usaria novamente<select name="reuse" aria-label="Usaria novamente" required defaultValue={pilot.record ? Number(pilot.record.reuse) : ''}>
            <option value="" disabled>Selecione</option><option value="1">Sim</option><option value="0">Não</option>
          </select></label>
        </div>
        {error && <p className="notice error" role="alert">{error}</p>}
        <button className="secondary" disabled={busy}>{busy ? 'Salvando…' : 'Salvar medições'}</button>
      </form>
    </div>
  </details>
}
