import { useState, type CSSProperties } from "react";
import type { Market, ProductDetail, Rules } from "./api";
import { PriceChart } from "./PriceChart";
import { ATTRIBUTES, CONDITIONS, money, percentText, PostLink, Status, Table, Tabs, useLoad, when } from "./ui";
import { REPORT_TABS } from "./Reports";

type Position = { id: number; name: string; condition: string; price: number | null; currency: string; market: Market };
type Waiting = Position & { reason: "missing" | "no_match" | "few_prices"; missing: string[] };
type Compared = Position & {
  price: number; gap: number; percent_from_low: number;
  prices: { id: number; amount: number; percent: number; competitor: string; url: string; observed_at: string }[];
};
type Model = { name: string; posts: number; ours: boolean; low: number | null; high: number | null; currency: string | null };
type Day = { day: string; posts: number };
type Data = {
  compared: Compared[]; compared_total: number; cheapest_total: number; daily_posts: Day[]; waiting: Waiting[]; period_days: number; rules: Rules;
  assortment: {
    missing: { name: string; competitors: string[]; posts: number; url: string; price: number | null; currency: string | null; condition: string; observed_at: string }[];
    models: { items: Model[]; total: number; since: string | null }; missing_total: number; only_ours: { id: number; name: string }[]; colors: { color: string; posts: number; competitors: number }[];
  };
  activity: { id: number; name: string; is_own: boolean; posts: number; average_views: number | null; promo_posts: number }[];
  top_posts: { competitor: string; views: number; url: string; text: string; published_at: string }[];
  quality: {
    prices: number; confirmed: number; review: number; rejected: number; stale: number; no_condition: number; no_storage: number;
    matches_decided: number; match_percent: number | null; incomplete: { id: number; name: string; missing: string[] }[]; incomplete_total: number;
    no_photo: { id: number; name: string }[]; no_photo_total: number;
  };
};

function why(row: Waiting) {
  if (row.reason === "missing") return `${row.missing.map((m) => ATTRIBUTES[m]).join(" va ")} ko'rsatilmagan`;
  if (row.reason === "no_match") return "raqobatchida tasdiqlangan mosi yo'q";
  return "holati bir xil va yangi narx topilmadi";
}

/** "$24 qimmat": the words carry the side, not the colour. */
function gapText(row: Compared): string {
  if (row.gap === 0) return "eng arzon narx bilan teng";
  return `eng arzonidan ${money(Math.abs(row.gap), row.currency)} ${row.gap > 0 ? "qimmat" : "arzon"}`;
}

const share = (percent: number) => (percent === 0 ? "eng arzoni" : `eng arzonidan ${percentText(percent)}`);
const side = (at: number) => (at < 30 ? "to-right" : at > 70 ? "to-left" : "");
const shortDay = (day: string) => `${day.slice(8)}.${day.slice(5, 7)}`;

/** One row per product on a shared axis: 0 is the cheapest competitor, dots are competitors, the tag is us. */
function PriceMap({ rows }: { rows: Compared[] }) {
  const all = rows.flatMap((row) => [row.percent_from_low, ...row.prices.map((price) => price.percent)]);
  const lowest = Math.min(...all), highest = Math.max(...all, 5);
  const step = [5, 10, 20, 25, 50, 100, 250, 500, 1000].find((n) => (highest - lowest) / n <= 5) ?? 5000;
  const from = Math.floor(lowest / step) * step, to = Math.ceil(highest / step) * step;
  const at = (percent: number) => ((percent - from) / (to - from)) * 100;
  const ticks = Array.from({ length: Math.round((to - from) / step) + 1 }, (_, i) => from + i * step);
  return (
    <figure className="chart price-map">
      <ul className="legend"><li><i className="our-mark" />Bizning narx</li><li><i className="dot s0" />Raqobatchi narxi</li></ul>
      <ul className="map-rows">
        {rows.map((row) => (
          <li key={row.id}>
            <div className="map-name"><a href={`#/mahsulotlar/${row.id}`}>{row.name}</a><small>{CONDITIONS[row.condition]}</small></div>
            <div className="track">
              {ticks.map((tick) => <i key={tick} className={tick === 0 ? "rule zero" : "rule"} style={{ left: `${at(tick)}%` }} />)}
              {row.prices.map((price) => (
                <a key={price.id} className="map-dot" style={{ left: `${at(price.percent)}%` }} href={price.url} target="_blank" rel="noreferrer"
                  aria-label={`${price.competitor}, ${money(price.amount, row.currency)}, ${when(price.observed_at, false)}`}>
                  <i className="dot s0" />
                  <span className={`tip ${side(at(price.percent))}`}><b>{money(price.amount, row.currency)}</b>
                    <span>{share(price.percent)}</span><span>{price.competitor}, {when(price.observed_at, false)}</span></span>
                </a>
              ))}
              <span className="map-ours" style={{ left: `${at(row.percent_from_low)}%` }}><i className="our-mark" /></span>
            </div>
            <div className="map-value"><b>{money(row.price, row.currency)}</b><small>{gapText(row)}</small></div>
          </li>
        ))}
        <li className="map-axis" aria-hidden="true">
          <div className="track">
            {ticks.map((tick) => <span key={tick} style={{ left: `${at(tick)}%` }}>{percentText(tick)}</span>)}
          </div>
        </li>
      </ul>
      <figcaption>0% bu eng arzon raqobatchi. O'ngga qancha uzoq bo'lsa, shuncha qimmat. Nuqtani bossangiz, asl post ochiladi.</figcaption>
    </figure>
  );
}

function PriceHistory({ rows }: { rows: Compared[] }) {
  const richest = rows.reduce((best, row) => (row.prices.length > best.prices.length ? row : best));
  const [chosen, setChosen] = useState(richest.id);
  const id = rows.some((row) => row.id === chosen) ? chosen : richest.id;
  const { data, error, reload } = useLoad<ProductDetail>(`/products/${id}`);
  return (
    <section>
      <h2>Narxlar kunma-kun</h2>
      <div className="filters">
        <label>Mahsulot
          <select value={id} onChange={(event) => setChosen(Number(event.target.value))}>
            {rows.map((row) => <option key={row.id} value={row.id}>{row.name}, {CONDITIONS[row.condition]}</option>)}
          </select>
        </label>
      </div>
      <div className="history">{data ? <PriceChart data={data} /> : <Status error={error} loading retry={reload} />}</div>
    </section>
  );
}

function Models({ models }: { models: Data["assortment"]["models"] }) {
  const most = models.items[0].posts;
  return (
    <figure className="chart">
      <ul className="bars">
        {models.items.map((row) => (
          <li key={row.name}>
            <div><b>{row.name}</b><small>{row.ours ? "bizda bor" : "bizda yo'q"}{row.low !== null
              && `, ${money(row.low, row.currency)}${row.high !== row.low ? ` dan ${money(row.high, row.currency)} gacha` : ""}`}</small></div>
            <div className="bar-line"><i className="s0" style={{ "--size": row.posts / most } as CSSProperties} /><span>{row.posts}</span></div>
          </li>
        ))}
      </ul>
      <figcaption>E'lonlar soni. Jami {models.total} xil model, ko'p uchragan {models.items.length} tasi ko'rsatildi.</figcaption>
    </figure>
  );
}

function DailyPosts({ days }: { days: Day[] }) {
  const most = Math.max(...days.map((day) => day.posts));
  const peak = days.findIndex((day) => day.posts === most);
  const total = days.reduce((sum, day) => sum + day.posts, 0);
  return (
    <figure className="chart">
      <div className="days" role="img" aria-label={`Kunlik postlar soni: jami ${total} ta, eng ko'pi ${shortDay(days[peak].day)} kuni ${most} ta.`}>
        {days.map((day, i) => (
          <div key={day.day} className="day">
            {i === peak && <b>{day.posts}</b>}
            <i className="s0" style={{ height: `${(day.posts / most) * 9}rem` }} />
            <span className={`tip ${side((i / days.length) * 100)}`}><b>{day.posts} ta post</b><span>{shortDay(day.day)}</span></span>
          </div>
        ))}
      </div>
      <div className="day-axis" aria-hidden="true">{[0, 10, 20, days.length - 1].map((i) => <span key={i}>{shortDay(days[i].day)}</span>)}</div>
      <figcaption>Barcha raqobatchi kanallari birga.</figcaption>
    </figure>
  );
}

export function Analytics() {
  const { data, error, reload } = useLoad<Data>("/analytics");
  if (!data) return <Status error={error} loading retry={reload} />;
  const { compared, assortment, activity, quality, rules } = data;
  const waiting = data.waiting.filter((row) => !compared.some((other) => other.id === row.id));
  const dearer = data.compared_total - data.cheapest_total;
  return (
    <>
      <div className="title-row">
        <h1>Analitika</h1>
        <a className="button quiet" href="/api/export.xlsx" download>Excelga yuklab olish</a>
      </div>
      <Tabs items={REPORT_TABS} current="analitika" />

      {data.compared_total > 0 && (
        <p className="lead">{dearer === 0
          ? `Solishtirilgan ${data.compared_total} ta mahsulotning hammasida siz eng arzonsiz.`
          : <>Solishtirilgan {data.compared_total} ta mahsulotdan {dearer} tasida eng arzoni siz emas. <a href="#/">Narxni o'zgartirish</a></>}</p>
      )}

      <section>
        <h2>Narximiz raqobatchilar orasida qayerda</h2>
        {compared.length === 0
          ? <p>Hali solishtirilgan narx yo'q. <a href="#/">Narxlar</a> sahifasidagi savollarga javob bering, keyin grafik shu yerda chiqadi.</p>
          : (
            <>
              <PriceMap rows={compared} />
              <details>
                <summary>Raqamlar jadvali</summary>
                <Table label="Narxlar jadvali" head={["Mahsulot", "Bizning narx", "Eng arzon", "O'rta narx", "Eng qimmat", "Asos"]}>
                  {compared.map((row) => (
                    <tr key={row.id}>
                      <th scope="row"><a href={`#/mahsulotlar/${row.id}`}>{row.name}</a><small>{CONDITIONS[row.condition]}</small></th>
                      <td className="number">{money(row.price, row.currency)}</td>
                      <td className="number">{money(row.prices[0].amount, row.currency)}</td>
                      <td className="number">{row.market.enough ? money(row.market.median, row.currency) : "ma'lumot kam"}</td>
                      <td className="number">{money(row.prices[row.prices.length - 1].amount, row.currency)}</td>
                      <td>{row.market.count} ta narx, {row.market.competitors} ta raqobatchi</td>
                    </tr>
                  ))}
                </Table>
                <p className="muted">O'rta narx kamida {rules.min_competitors} ta raqobatchidan {rules.min_prices} ta narx bo'lganda chiqadi.</p>
              </details>
            </>
          )}
        {waiting.length > 0 && (
          <details>
            <summary>Solishtirib bo'lmagan mahsulotlar ({waiting.length})</summary>
            <ul className="plain-list">
              {waiting.map((row) => <li key={row.id}><a href={`#/mahsulotlar/${row.id}`}>{row.name}</a><span className="muted">{why(row)}</span></li>)}
            </ul>
          </details>
        )}
      </section>

      {compared.length > 0 && <PriceHistory rows={compared} />}

      {assortment.models.items.length > 0 && (
        <section>
          <h2>Raqobatchilar nimani ko'p sotyapti</h2>
          <p className="muted">{when(assortment.models.since, false)} dan beri chiqqan e'lonlar bo'yicha, hamma xotira hajmlari birga.</p>
          <Models models={assortment.models} />
        </section>
      )}

      <section>
        <h2>Raqobatchilarda bor, bizda yo'q</h2>
        <p className="muted">So'nggi {data.period_days} kunlik e'lonlar bo'yicha, jami {assortment.missing_total} ta.
          {assortment.missing_total > assortment.missing.length && ` Birinchi ${assortment.missing.length} tasi ko'rsatildi.`}</p>
        {assortment.missing.length > 0 && (
          <Table label="Bizda yo'q mahsulotlar" head={["Mahsulot", "Raqobatchilar", "E'lonlar", "Oxirgi narx", "Sana", "Manba"]}>
            {assortment.missing.map((row) => (
              <tr key={row.name + row.url}>
                <th scope="row">{row.name}</th><td>{row.competitors.join(", ")}</td><td className="number">{row.posts}</td>
                <td className="number">{row.price === null ? "narxi yozilmagan yoki eskirgan" : <>{money(row.price, row.currency)}<small>{CONDITIONS[row.condition]}</small></>}</td>
                <td className="number">{when(row.observed_at, false)}</td><td><PostLink url={row.url} /></td>
              </tr>
            ))}
          </Table>
        )}
        {assortment.only_ours.length > 0 && (
          <details>
            <summary>Bizda bor, raqobatchilarda topilmagan ({assortment.only_ours.length})</summary>
            <ul className="plain-list">{assortment.only_ours.map((row) => <li key={row.id}><a href={`#/mahsulotlar/${row.id}`}>{row.name}</a></li>)}</ul>
          </details>
        )}
        {assortment.colors.length > 0 && (
          <details>
            <summary>E'lonlarda uchragan ranglar</summary>
            <ul className="plain-list">{assortment.colors.map((row) => <li key={row.color}><span>{row.color}</span><span className="muted">{row.posts} ta e'lon, {row.competitors} ta raqobatchi</span></li>)}</ul>
          </details>
        )}
      </section>

      <section>
        <h2>Kanallar faolligi</h2>
        <p className="muted">So'nggi {data.period_days} kun. Ko'rishlar soni e'tiborni bildiradi, sotuvni emas.</p>
        {data.daily_posts.some((day) => day.posts > 0) && <DailyPosts days={data.daily_posts} />}
        {activity.length === 0 ? <p>Hali kanal yo'q.</p> : (
          <Table label="Kanallar faolligi" head={["Kanal", "Postlar", "O'rtacha ko'rish", "Aksiyali postlar"]}>
            {activity.map((row) => (
              <tr key={row.id}>
                <th scope="row">{row.name}{row.is_own && <small>bizning kanal</small>}</th><td className="number">{row.posts}</td>
                <td className="number">{row.average_views ?? "yo'q"}</td><td className="number">{row.promo_posts}</td>
              </tr>
            ))}
          </Table>
        )}
        {data.top_posts.length > 0 && (
          <>
            <h3>Eng ko'p ko'rilgan postlar</h3>
            <ul className="plain-list">
              {data.top_posts.map((post) => (
                <li key={post.url}><span><b>{post.views}</b> ko'rish, {post.competitor}: {post.text || "matnsiz post"}</span><PostLink url={post.url} /></li>
              ))}
            </ul>
          </>
        )}
      </section>

      <section>
        <h2>Ma'lumot sifati</h2>
        <p className="muted">So'nggi {data.period_days} kunda topilgan {quality.prices} ta raqobatchi narxi.</p>
        <dl className="narrow">
          <div><dt>Tasdiqlangan</dt><dd>{quality.confirmed}</dd></div>
          <div><dt>Tekshirilmoqda</dt><dd>{quality.review > 0 ? <a href="#/tasdiqlash">{quality.review}</a> : 0}</dd></div>
          <div><dt>Noto'g'ri deb topilgan</dt><dd>{quality.rejected}</dd></div>
          <div><dt>Tasdiqlangan, lekin {rules.stale_days} kundan eski</dt><dd>{quality.stale}</dd></div>
          <div><dt>Tasdiqlangan, lekin holati yozilmagan</dt><dd>{quality.no_condition}</dd></div>
          <div><dt>Tasdiqlangan, lekin xotirasi yozilmagan</dt><dd>{quality.no_storage}</dd></div>
          <div><dt>Taklif qilingan mosliklarning to'g'ri chiqqani</dt>
            <dd>{quality.match_percent === null ? "hali qaror yo'q" : `${quality.match_percent}% (${quality.matches_decided} ta qaror)`}</dd></div>
        </dl>
        {quality.no_photo_total > 0 && (
          <details>
            <summary>Rasmi yo'q mahsulotlarimiz ({quality.no_photo_total})</summary>
            <ul className="plain-list">{quality.no_photo.map((row) => <li key={row.id}><a href={`#/mahsulotlar/${row.id}`}>{row.name}</a></li>)}</ul>
          </details>
        )}
        {quality.incomplete_total > 0 && (
          <>
            <h3>To'ldirish kerak bo'lgan mahsulotlarimiz ({quality.incomplete_total})</h3>
            <ul className="plain-list">
              {quality.incomplete.map((row) => (
                <li key={row.id}><a href={`#/mahsulotlar/${row.id}/tahrir`}>{row.name}</a><span className="muted">{row.missing.map((m) => ATTRIBUTES[m]).join(", ")}</span></li>
              ))}
            </ul>
          </>
        )}
      </section>
    </>
  );
}
