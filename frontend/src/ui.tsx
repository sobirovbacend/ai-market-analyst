import { useCallback, useEffect, useState, type ReactNode } from "react";
import { api, timeZone, type ApiError, type Market, type Rules } from "./api";

export const CONDITIONS: Record<string, string> = { new: "yangi", used: "ishlatilgan", "": "holati noma'lum" };
export const ATTRIBUTES: Record<string, string> = { storage: "xotira", condition: "holat" };

export function when(iso: string | null, withTime = true): string {
  if (!iso) return "hali bo'lmagan";
  const parts = new Intl.DateTimeFormat("en-GB", {
    day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit", timeZone,
  }).formatToParts(new Date(iso));
  const get = (type: string) => parts.find((p) => p.type === type)?.value;
  const day = `${get("day")}.${get("month")}.${get("year")}`;
  return withTime ? `${day} ${get("hour")}:${get("minute")}` : day;
}

export function money(amount: number | null, currency: string | null): string {
  if (amount === null) return "yo'q";
  const text = (Math.round(amount * 100) / 100).toString().replace(/\B(?<!\.\d*)(?=(\d{3})+(?!\d))/g, "\u00a0");
  if (currency === "USD") return `$${text}`;
  return `${text}\u00a0${currency === "UZS" ? "so'm" : currency === "RUB" ? "₽" : "(valyutasi noma'lum)"}`;
}

export function percentText(value: number): string {
  const sign = value > 0 ? "+" : value < 0 ? "−" : "";
  return `${sign}${Math.abs(value).toFixed(1).replace(".0", "")}%`;
}

/** Colour is never the only sign: the words say which side we are on. */
export function position(percent: number): string {
  if (percent === 0) return "bozorning o'rta narxi bilan teng";
  return `bozorning o'rta narxidan ${Math.abs(percent).toFixed(1).replace(".0", "")}% ${percent > 0 ? "qimmat" : "arzon"}`;
}

export function shortage(market: Market, rules?: Rules): string {
  const need = rules ? ` Kamida ${rules.min_prices} ta narx va ${rules.min_competitors} ta raqobatchi kerak.` : "";
  return `Ma'lumot yetarli emas: ${market.count} ta narx, ${market.competitors} ta raqobatchi.${need}`;
}

export function PostLink({ url, children = "Asl post" }: { url: string; children?: ReactNode }) {
  return <a href={url} target="_blank" rel="noreferrer">{children}</a>;
}

/** Small pictures that open in full size. */
export function Photos({ kind, ids, label, max = 4 }: { kind: "own" | "post"; ids: number[]; label: string; max?: number }) {
  if (!ids.length) return null;
  return (
    <span className="photos">
      {ids.slice(0, max).map((id, i) => (
        <a key={id} href={`/api/images/${kind}/${id}`} target="_blank" rel="noreferrer">
          <img src={`/api/images/${kind}/${id}?small=true`} alt={`${label}, ${i + 1}-rasm`} loading="lazy" />
        </a>
      ))}
      {ids.length > max && <span className="muted">yana {ids.length - max} ta</span>}
    </span>
  );
}

export function useLoad<T>(path: string, refreshMs = 0) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  const [turn, setTurn] = useState(0);
  const reload = useCallback(() => setTurn((n) => n + 1), []);
  useEffect(() => setData(null), [path]);
  useEffect(() => {
    let current = true;
    api<T>(path)
      .then((fresh) => { if (current) { setData(fresh); setError(""); } })
      .catch((exc: ApiError) => { if (current) setError(exc.message); });
    return () => { current = false; };
  }, [path, turn]);
  useEffect(() => {
    if (!refreshMs) return;
    const timer = setInterval(reload, refreshMs);
    return () => clearInterval(timer);
  }, [refreshMs, reload]);
  return { data, error, reload };
}

export function Status({ error, loading, retry }: { error: string; loading: boolean; retry: () => void }) {
  if (error) return <p className="error" role="alert">{error} <button className="link-button" onClick={retry}>Qayta urinish</button></p>;
  return loading ? <p role="status">Yuklanmoqda...</p> : null;
}

/** Runs one action at a time and shows its error next to the button. */
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function run(work: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      await work();
    } catch (exc) {
      setError((exc as ApiError).message);
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, run };
}

/** Pages that belong together. */
export function Tabs({ items, current }: { items: [path: string, name: string][]; current: string }) {
  return (
    <nav className="tabs" aria-label="Bo'limlar">
      {items.map(([path, name]) => <a key={path} href={`#/${path}`} aria-current={path === current ? "page" : undefined}>{name}</a>)}
    </nav>
  );
}

export function Table({ head, children, label }: { head: ReactNode[]; children: ReactNode; label: string }) {
  return (
    <div className="table-scroll" role="region" aria-label={label} tabIndex={0}>
      <table>
        <thead><tr>{head.map((cell, i) => <th key={i} scope="col">{cell}</th>)}</tr></thead>
        <tbody>{children}</tbody>
      </table>
    </div>
  );
}
