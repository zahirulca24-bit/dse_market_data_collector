import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';

type Quote = { symbol: string; sector: string; ltp: number; change: number; volume: number; updatedAt: string; high: number; low: number; ycp: number };
type DailyBar = { time: string; close: number | null };

const number = new Intl.NumberFormat('en-BD', { maximumFractionDigits: 2 });
const dhaka = new Intl.DateTimeFormat('en-GB', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Dhaka' });

async function publicGet<T>(path: string, signal: AbortSignal): Promise<T> {
  const response = await fetch(path, { signal, credentials: 'omit', cache: 'no-store' });
  if (!response.ok) throw new Error('Market data unavailable');
  return response.json() as Promise<T>;
}

function DailyChart({ bars, symbol }: { bars: DailyBar[]; symbol: string }) {
  const points = bars.filter((b): b is { time: string; close: number } =>
    /^\d{4}-\d{2}-\d{2}$/.test(b.time) && typeof b.close === 'number' && Number.isFinite(b.close) && b.close > 0
  ).sort((a, b) => a.time.localeCompare(b.time)).slice(-60);
  if (points.length < 2) return <p>No archived daily chart is available for {symbol}.</p>;
  const prices = points.map(p => p.close);
  const min = Math.min(...prices), max = Math.max(...prices);
  const y = (price: number) => min === max ? 100 : 172 - 142 * ((price - min) / (max - min));
  const polyline = points.map((p, i) => `${45 + 528 * i / (points.length - 1)},${y(p.close)}`).join(' ');
  const first = points[0], last = points[points.length - 1];
  return (
    <figure>
      <svg viewBox="0 0 610 210" className="w-full" role="img" aria-label={`${symbol} archived daily closing prices`}>
        <path d="M45 30H573 M45 172H573" stroke="currentColor" opacity="0.2" />
        <polyline points={polyline} fill="none" stroke="#168254" strokeWidth="2.5" strokeLinejoin="round" />
        <text x="4" y="30" fontSize="11" fill="currentColor">{number.format(max)}</text>
        <text x="4" y="173" fontSize="11" fill="currentColor">{number.format(min)}</text>
        <text x="45" y="198" fontSize="11" fill="currentColor">{first.time}</text>
        <text x="573" y="198" fontSize="11" fill="currentColor" textAnchor="end">{last.time}</text>
      </svg>
      <figcaption className="text-sm text-muted-foreground">
        Last archived close: ৳{number.format(last.close)} on {last.time}. {points.length} recorded sessions; missing dates are not filled in.
      </figcaption>
    </figure>
  );
}

export default function PublicMarketDashboard() {
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState('');
  const [sector, setSector] = useState('');
  const market = useQuery({
    queryKey: ['public-market-quotes'],
    queryFn: ({ signal }) => publicGet<Quote[]>('/api/market/stocks', signal),
    refetchInterval: 120_000,
  });
  const quotes = market.data ?? [];
  const symbol = selected || quotes[0]?.symbol || '';
  const active = quotes.find(q => q.symbol === symbol);
  const sectors = [...new Set(quotes.map(q => q.sector).filter(Boolean))].sort();
  const chart = useQuery({
    queryKey: ['public-archive-chart', symbol],
    queryFn: ({ signal }) => publicGet<DailyBar[]>(`/api/market/stocks/${encodeURIComponent(symbol)}/daily-history?archive_only=true`, signal),
    enabled: Boolean(symbol),
    staleTime: 120_000,
  });
  const visible = useMemo(() => {
    const q = search.trim().toLowerCase();
    return quotes.filter(row =>
      (!sector || row.sector === sector) &&
      (!q || row.symbol.toLowerCase().includes(q) || row.sector.toLowerCase().includes(q))
    );
  }, [quotes, search, sector]);
  const stamps = quotes.map(q => Date.parse(q.updatedAt)).filter(Number.isFinite);
  const captured = stamps.length ? dhaka.format(Math.max(...stamps)) : null;

  return (
    <main className="min-h-screen bg-background text-foreground">
      <div className="mx-auto max-w-6xl px-4 py-8 sm:px-8">
        <header className="mb-7 flex flex-wrap items-start justify-between gap-4">
          <div>
            <p className="text-sm font-medium text-muted-foreground">Dhaka Stock Exchange · Public view</p>
            <h1 className="mt-1 text-3xl font-semibold tracking-tight">DSE Market Dashboard</h1>
            <p className="mt-2 text-sm text-muted-foreground">
              {captured ? `Last quote snapshot collected: ${captured} (Dhaka). Not a trade timestamp.` : 'Quote snapshot time unavailable.'}
            </p>
          </div>
        </header>
        <p className="mb-4 text-sm text-muted-foreground">{quotes.length} quoted symbols · {sectors.length} sectors</p>
        <div className="grid gap-5 lg:grid-cols-[1fr_1fr]">
          <section aria-labelledby="public-quotes" className="min-w-0 rounded-xl border border-border bg-card p-4">
            <h2 id="public-quotes" className="mb-3 text-lg font-semibold">Market prices</h2>
            <label className="mb-3 block text-sm">Find a symbol or sector
              <input type="search" value={search} onChange={e => setSearch(e.target.value)}
                placeholder="e.g. GP" className="mt-1 block w-full rounded-md border border-border bg-background px-3 py-2" />
            </label>
            <label className="mb-3 block text-sm">Sector
              <select value={sector} onChange={e => setSector(e.target.value)}
                className="mt-1 block w-full rounded-md border border-border bg-background px-3 py-2">
                <option value="">All sectors</option>
                {sectors.map(value => <option key={value}>{value}</option>)}
              </select>
            </label>
            {market.isPending && <p role="status">Loading prices…</p>}
            {market.isError && <p role="alert">Prices could not be refreshed. <button type="button" onClick={() => void market.refetch()} className="underline">Retry</button></p>}
            {!market.isPending && !market.isError && !visible.length && <p>No matching prices.</p>}
            {visible.length > 0 && <div className="max-h-[29rem] overflow-auto">
              <table className="w-full text-sm tabular-nums">
                <thead className="sticky top-0 bg-card text-muted-foreground"><tr>
                  <th scope="col" className="px-2 py-2 text-left">Symbol</th>
                  <th scope="col" className="px-2 py-2 text-right">Price (৳)</th>
                  <th scope="col" className="px-2 py-2 text-right">Change</th>
                  <th scope="col" className="px-2 py-2 text-right">Volume</th>
                </tr></thead>
                <tbody>{visible.map(row => <tr key={row.symbol} className="border-t border-border">
                  <th scope="row" className="p-2 text-left"><button type="button" onClick={() => setSelected(row.symbol)}
                    aria-pressed={symbol === row.symbol} className="font-semibold text-primary underline-offset-2 hover:underline">{row.symbol}</button>
                    <span className="block text-xs font-normal text-muted-foreground">{row.sector}</span></th>
                  <td className="p-2 text-right">{row.ltp > 0 ? number.format(row.ltp) : '—'}</td>
                  <td className="p-2 text-right">{row.change > 0 ? '+' : ''}{number.format(row.change)}</td>
                  <td className="p-2 text-right">{number.format(row.volume)}</td>
                </tr>)}</tbody>
              </table>
            </div>}
          </section>
          <section aria-labelledby="public-chart" className="min-w-0 rounded-xl border border-border bg-card p-4">
            <h2 id="public-chart" className="text-lg font-semibold">{symbol ? `${symbol} · Daily close` : 'Daily close chart'}</h2>
            {active && <dl className="my-4 grid grid-cols-2 gap-2 text-sm tabular-nums sm:grid-cols-4">
              {[["Last price", active.ltp], ["High", active.high], ["Low", active.low], ["Previous close", active.ycp]].map(([label, value]) =>
                <div key={label} className="rounded-md bg-muted/50 p-2">
                  <dt className="text-xs text-muted-foreground">{label}</dt>
                  <dd className="mt-1 font-medium">{typeof value === 'number' && value > 0 ? `৳${number.format(value)}` : '—'}</dd>
                </div>)}
            </dl>}
            <p className="mb-4 text-sm text-muted-foreground">Recorded DSE day-end archive only.</p>
            {!symbol ? <p>Select a symbol to view its chart.</p> : chart.isPending ? <p role="status">Loading chart…</p> :
              chart.isError ? <p role="alert">Archived chart unavailable. <button type="button" onClick={() => void chart.refetch()} className="underline">Retry</button></p> :
                <DailyChart bars={chart.data} symbol={symbol} />}
          </section>
        </div>
      </div>
    </main>
  );
}
