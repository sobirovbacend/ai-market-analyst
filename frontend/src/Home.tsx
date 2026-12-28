import { useCallback, useEffect, useState } from "react";
import { api, type ApiError, type Change, type Overview } from "./api";
import { RIVAL_TABS } from "./Offers";
import { percentText, PostLink, Tabs, when } from "./ui";

const REFRESH_MS = 60_000;
const SUMMARY: [kind: string, text: string][] = [
  ["cheaper", "ta mahsulotda raqobatchi bizdan arzon"],
  ["price_change", "ta narx o'zgardi"],
  ["new_product", "ta yangi mahsulot chiqdi"],
  ["promo", "ta yangi aksiya boshlandi"],
];

function ChangeRow({ change }: { change: Change }) {
  return (
    <li className="change">
      <div className="change-text">
        <h3>{change.title}{change.competitor && <span className="competitor"> {change.competitor}</span>}</h3>
        {change.details.map((line, index) => <p key={index}>{line}</p>)}
        <p className="meta">
          <time dateTime={change.created_at}>{when(change.created_at)}</time>
          {change.url && <PostLink url={change.url} />}
        </p>
      </div>
      {change.percent !== null && <span className="price-tag">{percentText(change.percent)}</span>}
    </li>
  );
}

export function Home() {
  const [data, setData] = useState<Overview | null>(null);
  const [error, setError] = useState("");

  const load = useCallback(() => {
    api<Overview>("/overview")
      .then((fresh) => { setData(fresh); setError(""); })
      .catch((exc: ApiError) => setError(exc.message));
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, REFRESH_MS);
    return () => clearInterval(timer);
  }, [load]);

  const news = data ? SUMMARY.filter(([kind]) => data.today[kind] > 0) : [];
  const heading = news.length ? "Bugungi o'zgarishlar"
    : data?.checked_today ? "Bugun hali o'zgarish yo'q" : "Bugun kanallar hali tekshirilmagan";

  return (
    <>
        {error && (
          <p className="error" role="alert">{error} <button className="link-button" onClick={load}>Qayta urinish</button></p>
        )}
        {!data && !error && <p role="status">Yuklanmoqda...</p>}
        {data && (
          <>
            <section className="today">
              <h1>{heading}</h1>
              <Tabs items={RIVAL_TABS} current="yangiliklar" />
              {!data.checked_today && <p>Yangi ma'lumot dastur to'liq ishga tushganda (run buyrug'i) yig'iladi.</p>}
              {news.length > 0 && (
                <ul>{news.map(([kind, text]) => <li key={kind}><b>{data.today[kind]}</b> {text}</li>)}</ul>
              )}
            </section>
            <div className="columns">
              <section>
                <h2>So'nggi yangiliklar</h2>
                {data.changes.length ? (
                  <ul className="changes">
                    {data.changes.map((c) => <ChangeRow key={c.id} change={c} />)}
                  </ul>
                ) : (
                  <p>Hali yangilik yo'q. Kanallar tekshirilgach, topilgan o'zgarishlar shu yerda chiqadi.</p>
                )}
              </section>
              <aside>
                <h2>Tizim holati</h2>
                <dl>
                  <div><dt>Oxirgi tekshiruv</dt><dd>{when(data.last_poll_at)}</dd></div>
                  <div><dt>Mahsulotlarimiz</dt><dd>{data.own_products} ta</dd></div>
                  <div><dt>Kuzatilayotgan kanallar</dt><dd>{data.channels} ta</dd></div>
                  {data.channels_with_errors > 0 && (
                    <div className="attention"><dt>Xatosi bor kanallar</dt><dd>{data.channels_with_errors} ta</dd></div>
                  )}
                  <div><dt>Tasdiqlash kutayotganlar</dt><dd><a href="#/tasdiqlash">{data.pending_matches + data.pending_prices} ta</a></dd></div>
                  <div><dt>Navbatdagi postlar</dt><dd>{data.queued_posts} ta</dd></div>
                  {data.pending_images > 0 && <div><dt>Yuklanadigan rasmlar</dt><dd>{data.pending_images} ta</dd></div>}
                  <div><dt>Bugungi Claude chaqiruvlari</dt><dd>{data.claude.used} / {data.claude.limit}</dd></div>
                  {data.claude.paused_until && (
                    <div className="attention"><dt>Claude limiti tugagan, davom etadi</dt><dd>{when(data.claude.paused_until)}</dd></div>
                  )}
                </dl>
              </aside>
            </div>
          </>
        )}
    </>
  );
}
