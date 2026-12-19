import { useEffect, useRef, useState } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
import './Analysis.css'

function fixMarkdown(md: string): string {
  const lines = md.split('\n')
  const out: string[] = []

  for (let i = 0; i < lines.length; i++) {
    let line = lines[i]
    let trimmed = line.trim()

    // Convert tab-separated rows to GFM pipe tables (LLMs sometimes use TSV)
    if (!trimmed.startsWith('|') && trimmed.includes('\t')) {
      const parts = trimmed.split('\t').map(s => s.trim())
      if (parts.length >= 2) {
        line = '| ' + parts.join(' | ') + ' |'
        trimmed = line.trim()
      }
    }

    const isTableRow = trimmed.startsWith('|') && trimmed.split('|').length > 2
    const isSepRow = isTableRow && /^[\|\-\s:]+$/.test(trimmed)

    // Fix missing closing pipe on table rows
    if (isTableRow && !trimmed.endsWith('|')) {
      line = line.trimEnd() + ' |'
    }

    out.push(line)

    // Inject missing separator row after table header (first row of a table)
    if (isTableRow && !isSepRow) {
      const prevLine = (out[out.length - 2] ?? '').trim()
      const prevIsTableRow = prevLine.startsWith('|') && prevLine.split('|').length > 2
      const nextLine = lines[i + 1] ?? ''
      const nextTrimmed = nextLine.trim()
      // Skip blank lines when looking for the separator
      const nextContent = nextTrimmed || (lines[i + 2] ?? '').trim()
      const nextIsSep = nextContent.startsWith('|') && /^[\|\-\s:]+$/.test(nextContent)

      if (!prevIsTableRow && !nextIsSep) {
        const cols = line.trim().split('|').length - 2
        if (cols > 0) out.push('|' + ' --- |'.repeat(cols))
      }
    }
  }

  return out.join('\n')
}

const AGENT_PIPELINE = [
  'Market Analyst',
  'Social Analyst',
  'News Analyst',
  'Fundamentals Analyst',
  'Bull Researcher',
  'Bear Researcher',
  'Research Manager',
  'Trader',
  'Aggressive Analyst',
  'Conservative Analyst',
  'Neutral Analyst',
  'Portfolio Manager',
  'Report Critic',
]

type AgentStatus = 'pending' | 'in_progress' | 'completed'

interface ReportSection {
  section: string
  title: string
  content: string
}

interface Stats {
  tokens_in?: number
  tokens_out?: number
  total_cost?: number
  llm_calls?: number
}

function fmt(seconds: number): string {
  const m = Math.floor(seconds / 60)
  const s = seconds % 60
  return `${m}:${s.toString().padStart(2, '0')}`
}

export default function Analysis() {
  // Local calendar date: toISOString() is UTC, which is already "tomorrow" on a
  // US evening and the server refuses future dates.
  const now = new Date()
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
  const [ticker, setTicker] = useState('')
  const [date, setDate] = useState(today)
  const [running, setRunning] = useState(false)
  const [done, setDone] = useState(false)
  const [statuses, setStatuses] = useState<Record<string, AgentStatus>>({})
  const [sections, setSections] = useState<ReportSection[]>([])
  const [stats, setStats] = useState<Stats | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [elapsed, setElapsed] = useState(0)
  const [evaluation, setEvaluation] = useState<{ verdict: string; new_rules: number } | null>(null)
  const [savedPath, setSavedPath] = useState<string | null>(null)
  // How the run ended, for the status label and the printed header.
  const [outcome, setOutcome] = useState<{ kind: 'complete' | 'failed' | 'stopped'; decision?: string } | null>(null)
  const [runId, setRunId] = useState('')
  const [stopping, setStopping] = useState(false)
  const [details, setDetails] = useState<string[]>([])
  const [recordId, setRecordId] = useState('')
  const [entry, setEntry] = useState('')
  const [recorded, setRecorded] = useState(false)
  const [eligible, setEligible] = useState(false)
  const timerRef = useRef<ReturnType<typeof setInterval> | null>(null)
  const runLabel = useRef('')

  const stopTimer = () => {
    if (timerRef.current) { clearInterval(timerRef.current); timerRef.current = null }
  }

  useEffect(() => () => stopTimer(), [])

  const handleEvent = (ev: Record<string, unknown>) => {
    const t = ev.type as string
    if (t === 'agent_status') {
      setStatuses(prev => ({ ...prev, [ev.agent as string]: ev.status as AgentStatus }))
    } else if (t === 'report_section') {
      setSections(prev => {
        if (prev.some(s => s.section === ev.section)) return prev
        const item = {
          section: ev.section as string,
          title: ev.title as string,
          content: ev.content as string,
        }
        return item.section === 'summary' ? [item, ...prev] : [...prev, item]
      })
    } else if (t === 'stats') {
      setStats(ev as unknown as Stats)
    } else if (t === 'error') {
      setError(ev.message as string)
    } else if (t === 'evaluation') {
      setEvaluation({ verdict: ev.verdict as string, new_rules: ev.new_rules as number })
    } else if (t === 'report_saved') {
      setSavedPath(ev.path as string)
    }
  }

  const start = async () => {
    if (!ticker.trim()) { setError('Enter a ticker symbol'); return }
    const sym = ticker.trim().toUpperCase()
    if (running) return
    setStopping(false); setRunId(''); setRecordId(''); setEntry(''); setDetails([])
    setRecorded(false); setEligible(false)
    setError(null); setSections([]); setStatuses({}); setStats(null)
    setEvaluation(null); setSavedPath(null); setOutcome(null)
    setDone(false); setElapsed(0); setRunning(true)
    runLabel.current = `${sym} — ${date}`
    timerRef.current = setInterval(() => setElapsed(e => e + 1), 1000)


    try {
      const res = await fetch('/api/analyze', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ticker: sym, date }),
      })
      if (!res.ok) throw new Error(await res.text() || res.statusText)

      const token = res.headers.get('X-Run-ID')
      if (!token) throw new Error('Missing run identity')
      setRunId(token)
      const reader = res.body!.getReader()
      const decoder = new TextDecoder()
      let buf = ''

      while (true) {
        const { done: streamDone, value } = await reader.read()
        if (streamDone) throw new Error('Analysis stream closed without a result')
        buf += decoder.decode(value, { stream: true })
        const lines = buf.split('\n')
        buf = lines.pop() ?? ''
        for (const line of lines) {
          if (!line.startsWith('data: ')) continue
          const ev = JSON.parse(line.slice(6)) as Record<string, unknown>
          if (ev.run_id !== token) throw new Error('Run identity changed')
          handleEvent(ev)
          if (ev.type === 'complete' || ev.type === 'error' || ev.type === 'stopped') {
            setOutcome({ kind: ev.type === 'error' ? 'failed' : ev.type, decision: ev.decision as string | undefined })
            setRecordId(String(ev.record_id || token))
            setDetails(Array.isArray(ev.reasons) ? ev.reasons.map(String) : [])
            setEntry(String(ev.entry_status || 'insufficient'))
            setRecorded(ev.recorded === true)
            setEligible(ev.type === 'complete' && ev.eligibility === 'eligible')
            setDone(true)
            return
          }
        }
      }
    } catch (e: unknown) {
      setError(String(e))
      setOutcome({ kind: 'failed' })
      setDone(true)
    } finally {
      stopTimer(); setRunning(false)
    }
  }

  const stop = async () => {
    if (!runId || stopping) return
    setStopping(true)
    try {
      const response = await fetch(`/api/stop?run_id=${encodeURIComponent(runId)}`, { method: 'POST' })
      if (!response.ok) throw new Error('Stop request was not accepted. Waiting for final status.')
    } catch (e) {
      setError(String(e))
      setStopping(false)
    }
  }

  const activeAgent = AGENT_PIPELINE.find(a => statuses[a] === 'in_progress')
  const completedCount = AGENT_PIPELINE.filter(a => statuses[a] === 'completed').length

  return (
    <div className="analysis">
      {/* Controls */}
      <div className="card analysis-form no-print">
        <div className="form-row">
          <div className="field">
            <label>Ticker</label>
            <input
              type="text"
              placeholder="AAPL"
              value={ticker}
              onChange={e => setTicker(e.target.value.toUpperCase())}
              disabled={running}
              onKeyDown={e => { if (e.key === 'Enter') start() }}
            />
          </div>
          <div className="field">
            <label>Analysis Date</label>
            <input type="date" value={date} max={today}
              onChange={e => setDate(e.target.value)} disabled={running} />
          </div>
          <div className="form-actions">
            {!running
              ? <button className="primary" onClick={start}>Run Analysis</button>
              : <button className="stop-btn" onClick={stop} disabled={!runId || stopping}>
                  {stopping ? 'Stopping…' : 'Stop'}
                </button>
            }
            {sections.length > 0 && (
              <button className="print-btn" onClick={() => {
                const prev = document.title
                document.title = `TradingAgents - ${runLabel.current}`
                window.print()
                document.title = prev
              }}>
                Print Report
              </button>
            )}
          </div>
        </div>
        {error && <div className="err-msg" style={{ marginTop: '0.75rem' }}>{error}</div>}
      </div>

      {/* Status panel */}
      {(running || done) && (
        <div className="card status-panel no-print">
          <div className="status-header">
            <div className="status-left">
              {running && <span className="spinner" />}
              <span className="status-label">
                {running
                  ? (activeAgent ? activeAgent : 'Starting…')
                  : outcome?.kind === 'failed' ? 'Failed — see the error above'
                  : outcome?.kind === 'stopped' ? 'Stopped — this report is incomplete'
                  : `${eligible ? 'Analysis finished' : 'Review required'} — ${completedCount} agents`}
              </span>
            </div>
            <div className="status-right">
              <span className="timer">{fmt(elapsed)}</span>
              {stats?.total_cost == null ? <span>Cost unavailable</span> : (
                <span className="cost">${Number(stats.total_cost).toFixed(4)}</span>
              )}
            </div>
          </div>

          <div className="agent-pipeline">
            {AGENT_PIPELINE.map(agent => {
              const status = statuses[agent] ?? 'pending'
              return (
                <div key={agent} className={`agent-chip status-${status}`}>
                  <span className="agent-dot" />
                  <span>{agent}</span>
                </div>
              )
            })}
          </div>

          {stats && (
            <div className="stats-bar">
              <span>LLM calls: {stats.llm_calls ?? 0}</span>
              <span>Tokens in: {(stats.tokens_in ?? 0).toLocaleString()}</span>
              <span>Tokens out: {(stats.tokens_out ?? 0).toLocaleString()}</span>
            </div>
          )}

          {(evaluation || savedPath) && (
            <div className="run-notices">
              {evaluation && (
                <div>
                  Report Critic: <strong>{evaluation.verdict}</strong>
                  {evaluation.new_rules > 0
                    ? <> · {evaluation.new_rules} new rule suggestion{evaluation.new_rules === 1 ? '' : 's'} — review under Policies → Pending Review</>
                    : ' · no new rule suggestions'}
                </div>
              )}
              {savedPath && <div>Report saved: {savedPath.split(/[\\/]/).pop()}</div>}
            </div>
          )}
        </div>
      )}

      {(running || done) && (
        <section className="card run-banner" aria-live="polite">
          <strong>{runLabel.current}</strong>
          <div>Run {recordId || runId || 'pending'}</div>
          {runLabel.current !== `${ticker.trim().toUpperCase()} — ${date}` &&
            <p className="err-msg">The inputs changed. These results still belong to {runLabel.current}.</p>}
          <h2>{running ? 'Research in progress · no decision' :
            outcome?.kind === 'complete' ? outcome.decision :
            'Incomplete · manual review required'}</h2>
          {done && <p>Entry {entry || 'unconfirmed'} · Record {recorded ? 'saved' : 'unconfirmed'}</p>}
          {details.map((detail, i) => <p key={i}>{detail}</p>)}
        </section>
      )}

      {/* Print header — only visible when printing */}
      {sections.length > 0 && (
        <div className="print-header print-only">
          <h1 className="print-title">{runLabel.current}</h1>
          <p className="print-meta">Generated {new Date().toLocaleString()} · Duration {fmt(elapsed)}</p>
          <p className="print-meta">
            {outcome?.kind === 'complete'
              ? `Decision: ${outcome.decision ?? 'not read'} (the saved PDF lists any missing sections)`
              : outcome?.kind === 'failed' ? 'Incomplete — the run failed'
              : outcome?.kind === 'stopped' ? 'Incomplete — the run was stopped'
              : 'Incomplete — the run is still in progress'}
          </p>
          <hr />
        </div>
      )}

      {/* Progressive report sections */}
      <div className="sections-list">
        {sections.map(sec => (
          <div key={sec.section} className="card report-section">
            <div className="section-title">{sec.title}</div>
            <div className="section-content">
              <ReactMarkdown skipHtml disallowedElements={['img']} remarkPlugins={[remarkGfm]}>{fixMarkdown(sec.content)}</ReactMarkdown>
            </div>
          </div>
        ))}
      </div>


    </div>
  )
}
