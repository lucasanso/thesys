import {useState} from 'react'
import {ChevronDown} from 'lucide-react'
import {classes, type Verdict} from './client'

export const plagiarismRisk = 'Risco de plágio'
export const quotedOverlap = 'Coincidência literal entre aspas'
const labels = [...classes, plagiarismRisk, quotedOverlap] as const

const meanings: Record<typeof labels[number], string> = {
  sustentada: 'As fontes confirmam a afirmação.',
  parcial: 'As fontes confirmam apenas parte da afirmação.',
  contraditória: 'Uma fonte apresenta evidência incompatível com a afirmação.',
  'não sustentada': 'A fonte pertinente não oferece base para a afirmação.',
  'fora do escopo da fonte': 'A referência localizada trata de outra população, medida ou condição.',
  'fonte não disponível': 'A fonte citada precisa ser importada ou identificada na biblioteca.',
  'sem atribuição': 'Nenhuma fonte pôde ser atribuída à afirmação. Considere citar uma fonte.',
  indeterminada: 'A evidência disponível é insuficiente para concluir.',
  [plagiarismRisk]: 'Trecho sem aspas coincide com um artigo indexado. Confira a atribuição.',
  [quotedOverlap]: 'Trecho entre aspas coincide com um artigo indexado.',
}

export function VerdictBadge({verdict}: {verdict: Verdict}) {
  const label = verdict === 'sem referência' ? 'sem atribuição' : verdict
  return <span className="verdict" data-analysis={label}>{label}</span>
}

export function AnalysisLegend() {
  const [expanded, setExpanded] = useState(() => window.matchMedia('(min-width: 626px)').matches)
  return <details className="analysis-legend" open={expanded} onToggle={(event) => setExpanded(event.currentTarget.open)}>
    <summary>Legenda das análises <ChevronDown size={15} aria-hidden="true"/></summary>
    <dl>{labels.map((label) => <div key={label} data-analysis={label}>
      <dt>{label}</dt><dd>{meanings[label]}</dd>
    </div>)}</dl>
  </details>
}
