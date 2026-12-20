import { useEffect, useState } from 'react'

type Stats = {
  n: number; directional_n: number; hit_rate_pct: number | null
  return_pct: number | null; excess_return_pct: number | null
  net_return_pct: number | null; drawdown_pct: number | null
  sector_excess_pct: number | null; position_n: number
}
type Checked = { total: number; scored: number; overall: Stats; by_rating: Record<string, Stats> }
type Results = { total: number; eligible: number; scored: number; repeats: number; blocked: number; overall: Stats; method_checked?: Checked }
  & Record<`by_${string}`, Record<string, Stats>>
function pct(n: number | null) { return n == null ? '—' : n.toFixed(2) + '%' }

export default function Performance() {
  const [days, setDays] = useState(30)
  const [mode, setMode] = useState('prospective')
  const [group, setGroup] = useState('rating')
  const [data, setData] = useState<Results | null>(null)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    const controller = new AbortController()
    setFailed(false)
    setData(null)
    fetch(`/api/performance?days=${days}&mode=${mode}`, {signal:controller.signal})
      .then(r => { if(!r.ok) throw Error(); return r.json() })
      .then(d => { if(!controller.signal.aborted) setData(d) })
      .catch(() => { if(!controller.signal.aborted) setFailed(true) })
    return () => controller.abort()
  }, [days, mode])
  const rows = data?.[`by_${group}`] ?? {}
  return <section className="card performance">
    <h2>Recommendation performance</h2>
    <div className="filters">
      <label>Sample <select value={mode} onChange={e => setMode(e.target.value)}>
        <option value="prospective">Prospective</option><option value="historical">Historical</option>
      </select></label>
      <label>Horizon <select value={days} onChange={e => setDays(Number(e.target.value))}>
        {[7,30,90,180,365].map(n => <option key={n} value={n}>{n} days</option>)}
      </select></label>
      <label>Group by <select value={group} onChange={e => setGroup(e.target.value)}>
        {['rating','sector','industry','method','model','confidence','agent','baseline'].map(g =>
          <option key={g} value={g}>{g}</option>)}
      </select></label>
    </div>
    {failed ? <p role="alert">Unable to load the outcome ledger.</p> : !data ? <p>Loading…</p> : <>
      <p>{data.total} recorded · {data.blocked} ineligible · {data.repeats} repeats · {data.eligible} first eligible · {data.scored} scored</p>
      {!data.scored ? <p>No matched outcomes yet for this sample and horizon.</p> :
       <div style={{overflowX:'auto'}}><table><thead><tr>
         {['Group','Cases','Directional','Hit rate','Return','Excess','Sector excess','Drawdown','Positions','Net'].map(h => <th key={h}>{h}</th>)}
       </tr></thead><tbody>{Object.entries({'Overall':data.overall,...rows}).map(([label,r]) =>
         <tr key={label}><th>{label}</th><td>{r.n}</td><td>{r.directional_n}</td>
          <td>{pct(r.hit_rate_pct)}</td><td>{pct(r.return_pct)}</td><td>{pct(r.excess_return_pct)}</td>
          <td>{pct(r.sector_excess_pct)}</td><td>{pct(r.drawdown_pct)}</td><td>{r.position_n}</td><td>{pct(r.net_return_pct)}</td></tr>)}
       </tbody></table></div>}
      {!!data.method_checked?.scored && <>
        <h3>Ratings checked by the method, not cleared for trading</h3>
        <div style={{overflowX:'auto'}}><table><thead><tr>
          {['Rating','Cases','Hit rate','Return','Excess'].map(h => <th key={h}>{h}</th>)}
        </tr></thead><tbody>{Object.entries(data.method_checked.by_rating).map(([label,r]) =>
          <tr key={label}><th>{label}</th><td>{r.n}</td><td>{pct(r.hit_rate_pct)}</td>
           <td>{pct(r.return_pct)}</td><td>{pct(r.excess_return_pct)}</td></tr>)}
        </tbody></table></div>
        <p>Kept apart from eligible results. These ratings were never approved for trading.</p>
      </>}
      {data.scored > 0 && !Object.keys(rows).length && <p>No explicit {group} observations for this selection.</p>}
      <p>Returns and drawdowns are averages. A hit means the direction of excess return matched the call. Hold has no direction. Net includes only modelled positions with known costs.</p>
      <p>Agent comparisons describe explicit views on the same cases. They cannot establish which agent caused a result. A dash means insufficient evidence.</p>
    </>}
  </section>
}
