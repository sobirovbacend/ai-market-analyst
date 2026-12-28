import { useLayoutEffect, useRef, useState } from "react";
import type { ProductDetail } from "./api";
import { money, when } from "./ui";

type Point = { x: number; y: number; time: number; amount: number; name: string; slot: number; url?: string; original: string };
const HEIGHT = 300;
const PAD = { top: 16, right: 16, bottom: 32, left: 84 };

function ticks(low: number, high: number): number[] {
  const rough = (high - low) / 4;
  const base = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((n) => n * base).find((n) => n >= rough)!;
  const result = [];
  for (let value = Math.ceil(low / step) * step; value <= high; value += step) result.push(value);
  return result;
}

/** Our price as a step line, every competitor price as a dot on the day it was posted. */
export function PriceChart({ data }: { data: ProductDetail }) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(720);
  const [active, setActive] = useState<Point | null>(null);
  useLayoutEffect(() => {
    const element = box.current!;
    const observer = new ResizeObserver(() => setWidth(Math.max(280, element.clientWidth)));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  const { currency } = data.product;
  const seen = data.listings.filter((item) => item.historic);
  const own = data.own_history.filter((row) => row.currency === currency);
  // The colour belongs to the competitor: the oldest ids keep the first three slots.
  const ids = [...new Set(seen.map((item) => item.competitor_id))].sort((a, b) => a - b);
  const names = new Map(seen.map((item) => [item.competitor_id, item.competitor]));

  const now = Date.now();
  const times = seen.map((item) => Date.parse(item.observed_at));
  const start = Math.min(...(times.length ? times : own.map((row) => Date.parse(row.since))), now - 7 * 86_400_000);
  const amounts = [...seen.map((item) => item.converted!), ...own.map((row) => row.price)];
  let low = Math.min(...amounts), high = Math.max(...amounts);
  const space = (high - low || high * 0.1) * 0.1;
  low = Math.max(0, low - space);
  high += space;
  const x = (time: number) => PAD.left + ((Math.max(time, start) - start) / (now - start)) * (width - PAD.left - PAD.right);
  const y = (amount: number) => PAD.top + ((high - amount) / (high - low)) * (HEIGHT - PAD.top - PAD.bottom);

  const points: Point[] = seen.map((item) => {
    const time = Date.parse(item.observed_at);
    return { time, amount: item.converted!, x: x(time), y: y(item.converted!), name: item.competitor, url: item.url,
      slot: Math.min(ids.indexOf(item.competitor_id), 3), original: item.rate ? money(item.price, item.currency) : "" };
  });
  const path = own.map((row, i) => `${i ? `H${x(Date.parse(row.since))}V` : `M${x(Date.parse(row.since))} `}${y(row.price)}`).join("")
    + (own.length ? `H${x(now)}` : "");
  const days = width < 480 ? 3 : 5;

  return (
    <figure className="chart" ref={box}>
      <ul className="legend">
        {own.length > 0 && <li><i className="own-line" />Bizning narx</li>}
        {ids.slice(0, 3).map((id, i) => <li key={id}><i className={`dot s${i}`} />{names.get(id)}</li>)}
        {ids.length > 3 && <li><i className="dot s3" />Boshqa raqobatchilar</li>}
      </ul>
      <svg width={width} height={HEIGHT} role="img" aria-label={`Narxlar tarixi: ${seen.length} ta raqobatchi narxi. Aniq qiymatlar pastdagi jadvalda.`}
        onMouseLeave={() => setActive(null)}>
        {ticks(low, high).map((value) => (
          <g key={value}>
            <line className="grid" x1={PAD.left} x2={width - PAD.right} y1={y(value)} y2={y(value)} />
            <text x={PAD.left - 8} y={y(value) + 4} textAnchor="end">{money(value, currency)}</text>
          </g>
        ))}
        {Array.from({ length: days }, (_, i) => {
          const time = start + ((now - start) * i) / (days - 1);
          return <text key={i} x={x(time)} y={HEIGHT - 10} textAnchor={i === 0 ? "start" : i === days - 1 ? "end" : "middle"}>
            {when(new Date(time).toISOString(), false).slice(0, 5)}</text>;
        })}
        <path className="own-line" d={path} />
        {points.map((point, i) => (
          <a key={i} href={point.url} target="_blank" rel="noreferrer" onMouseEnter={() => setActive(point)}
            onFocus={() => setActive(point)} onBlur={() => setActive(null)}
            aria-label={`${point.name}, ${money(point.amount, currency)}, ${when(new Date(point.time).toISOString(), false)}`}>
            <circle className="hit" cx={point.x} cy={point.y} r={14} />
            <circle className={`dot s${point.slot}`} cx={point.x} cy={point.y} r={active === point ? 7 : 5} />
          </a>
        ))}
      </svg>
      {active && (
        <div className="tooltip" style={{ left: Math.min(Math.max(active.x, 90), width - 90), top: active.y }}>
          <b>{money(active.amount, currency)}</b>{active.original && <span>e'londa {active.original}</span>}
          <span>{active.name}</span><span>{when(new Date(active.time).toISOString())}</span>
        </div>
      )}
      <figcaption>Nuqtani bossangiz, asl post ochiladi.</figcaption>
    </figure>
  );
}
