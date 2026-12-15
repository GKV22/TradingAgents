import { useEffect, useState } from 'react'
import './Performance.css'

type Row = { label: string; n: number; mean_return: number; mean_excess: number; beat_pct: number; coverage_pct: number|null }
const groups = { by_rating: 'Portfolio rating', by_confidence: 'Confidence', by_verdict: 'Critic verdict', by_mode: 'Data mode', by_policy: 'Active policy' }
type Board = Record<keyof typeof groups, Row[]> & { runs: number; opportunities: number; scored: number; skipped: number
  diagnostics: {runs:number; flagged:number; fallbacks:number; steps:{name:string;calls:number;seconds:number;tokens:number|null}[]} }
const pct = (v:number|null) => v === null ? '—' : v.toFixed(2)+'%'

export default function Performance() {
  const [days, setDays] = useState('30')
  const [mode, setMode] = useState('')
  const [board, setBoard] = useState<Board>()
  const [error, setError] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    setBoard(undefined)
    setError(false)
    fetch('/api/performance?days='+days+'&mode='+mode, { signal:controller.signal })
      .then(r => { if (!r.ok) throw Error(); return r.json() })
      .then(b => { if (!controller.signal.aborted) setBoard(b) })
      .catch(() => { if (!controller.signal.aborted) setError(true) })
    return () => controller.abort()
  }, [days, mode])
  return <div className="performance">
    <div className="perf-head"><h2>Decision performance</h2>
      <select aria-label="Review window" value={days} onChange={e=>setDays(e.target.value)}>
        {['30','90','365','366'].map(n=><option key={n} value={n}>{n} days</option>)}
      </select>
      <select aria-label="Data mode" value={mode} onChange={e=>setMode(e.target.value)}>
        <option value="">All modes</option><option value="live">Live</option>
        <option value="historical">Historical</option><option value="legacy">Legacy</option>
      </select>
    </div>
    {error ? <p role="alert">Could not read the case records.</p> : !board ? <p>Loading…</p> : <>
      <div className="perf-counts">{[['Runs',board.runs],['Unique opportunities',board.opportunities],['Scored',board.scored]].map(([label,value])=>
        <div key={label}><span>{label}</span><strong>{value}</strong></div>)}</div>
      <p>Earliest run per ticker and decision date. Returns measure the underlying security from its reference close. They exclude position sizing, execution and costs. Range coverage uses only matching forecast horizons.</p>
      {board.skipped > 0 && <p role="alert">{board.skipped} unreadable cases excluded.</p>}
      {!board.scored && <p>No recorded outcomes for this window.</p>}
      {(Object.keys(groups) as (keyof typeof groups)[]).map(key=>board[key].length > 0 &&
        <section key={key}><h3>{groups[key]}</h3>
          <table><thead><tr><th>Group</th><th>Cases</th><th>Return</th><th>Excess</th><th>Beat index</th><th>In range</th></tr></thead>
          <tbody>{board[key].map(r=><tr key={r.label}><td>{r.label.replace(/_/g,' ')}</td>
            <td>{r.n}</td><td>{pct(r.mean_return)}</td>
            <td style={{color:r.mean_excess >= 0 ? '#5eead4':'#fda4af'}}>{pct(r.mean_excess)}</td>
            <td>{pct(r.beat_pct)}</td><td>{pct(r.coverage_pct)}</td></tr>)}</tbody></table>
        </section>)}
      {board.diagnostics.runs > 0 && <section>
        <h3>Run quality and timing</h3>
        <p>All {board.diagnostics.runs} recorded runs in this mode · {board.diagnostics.flagged} with warnings · {board.diagnostics.fallbacks} without a typed decision</p>
        <table><thead><tr><th>Step</th><th>Calls</th><th>Mean seconds</th><th>Mean tokens</th></tr></thead>
        <tbody>{board.diagnostics.steps.map(s=><tr key={s.name}><td>{s.name}</td><td>{s.calls}</td><td>{s.seconds}</td><td>{s.tokens ?? '—'}</td></tr>)}</tbody></table>
      </section>}
    </>}
  </div>
}
