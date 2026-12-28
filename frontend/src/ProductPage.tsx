import { useState } from "react";
import { api, type Listing, type PriceRow, type ProductDetail } from "./api";
import { PriceChart } from "./PriceChart";
import { PriceAdvice } from "./Pricing";
import { ProductPhotos } from "./ProductPhotos";
import { CONDITIONS, money, percentText, Photos, position, PostLink, Status, Table, useAction, useLoad, when } from "./ui";

function Prices({ items, currency, reasons = false }: { items: Listing[]; currency: string; reasons?: boolean }) {
  return (
    <Table label="Raqobatchi narxlari" head={["Do'kon", "Narx", "Holati", "E'lon", ...(reasons ? ["Nega hisobga kirmadi"] : ["Rangi"])]}>
      {items.map((item) => (
        <tr key={item.id} className={reasons ? "unused" : ""}>
          <th scope="row">{item.competitor}<small>{item.name}</small><Photos kind="post" ids={item.images} label={item.name} max={2} /></th>
          <td className="number"><b>{money(item.rate ? item.converted : item.price, item.rate ? currency : item.currency)}</b>{item.price_from && " dan"}
            {item.rate && <small>{money(item.price, item.currency)}, kurs {when(item.rate_date, false)}</small>}</td>
          <td>{CONDITIONS[item.condition]}</td>
          <td className="number"><PostLink url={item.url}>{when(item.observed_at, false)}</PostLink></td>
          <td>{reasons ? item.reasons.join(", ") : item.color}</td>
        </tr>
      ))}
    </Table>
  );
}

export function ProductPage({ id }: { id: number }) {
  const { data, error, reload } = useLoad<ProductDetail>(`/products/${id}`);
  const pricing = useLoad<PriceRow>(`/pricing/${id}`);
  const [notice, setNotice] = useState<{ text: string; undo?: () => Promise<unknown> } | null>(null);
  const action = useAction();
  if (!data) return <Status error={error} loading retry={reload} />;
  const { product, market, listings, trend } = data;
  const used = listings.filter((item) => item.used).sort((a, b) => a.converted! - b.converted!);
  const unused = listings.filter((item) => !item.used);
  const changed = (next: typeof notice) => { setNotice(next); reload(); pricing.reload(); };
  const archive = () => action.run(async () => {
    await api(`/products/${id}/archive`, "POST", { archived: !product.archived });
    reload();
  });
  const undo = (match: number) => action.run(async () => {
    await api(`/review/matches/${match}`, "POST", { decision: "undo" });
    window.dispatchEvent(new Event("review-changed"));
    reload();
    pricing.reload();
  });

  return (
    <>
      <div>
        <p><a href="#/">Narxlar</a></p>
        <div className="title-row">
          <h1>{product.name}</h1>
          <a className="button quiet" href={`#/mahsulotlar/${id}/tahrir`}>Tahrirlash</a>
          <button className="button quiet" disabled={action.busy} onClick={archive}>{product.archived ? "Arxivdan qaytarish" : "Arxivlash"}</button>
        </div>
        <p className="muted">{[product.category, CONDITIONS[product.condition], product.color].filter(Boolean).join(", ")}
          {product.archived && ". Arxivda: solishtiruvlarda qatnashmaydi."}</p>
        {action.error && <p className="error" role="alert">{action.error}</p>}
        <Status error={error} loading={false} retry={reload} />
      </div>

      {notice && <p role="status" className="notice-line">{notice.text} {notice.undo && (
        <button className="link-button" disabled={action.busy}
          onClick={() => action.run(async () => { await notice.undo!(); changed({ text: "Qaytarildi." }); })}>Qaytarish</button>)}</p>}
      {!product.archived && (
        <section className="board single">
          <Status error={pricing.error} loading={!pricing.data} retry={pricing.reload} />
          {pricing.data && <PriceAdvice row={pricing.data} changed={changed} />}
        </section>
      )}

      <section>
        <h2>Raqobatchi narxlari</h2>
        {listings.length === 0 ? (
          <p>{data.matches.some((m) => m.confirmed) ? "So'nggi olti oyda narx topilmagan."
            : <>Hali tasdiqlangan moslik yo'q. Topilgan juftliklar <a href="#/tasdiqlash">Tasdiqlash</a> sahifasida chiqadi.</>}</p>
        ) : (
          <>
            {used.length > 0 ? <Prices items={used} currency={product.currency} /> : <p>Hozir solishtirsa bo'ladigan narx yo'q.</p>}
            {market.enough && market.percent !== null && <p>Narxingiz {position(market.percent)}: o'rta narx {money(market.median, product.currency)}.</p>}
            {trend && <p>Bozor narxi {trend.days} kunda {percentText(trend.percent)} o'zgardi.</p>}
            {unused.length > 0 && (
              <details><summary>Hisobga kirmagan narxlar ({unused.length}) va sababi</summary><Prices items={unused} currency={product.currency} reasons /></details>
            )}
          </>
        )}
      </section>

      <ProductPhotos product={product} photos={data.images} reload={reload} />

      {(listings.some((item) => item.historic) || data.own_history.length > 1) && (
        <section><h2>Narxlar tarixi</h2><PriceChart data={data} /></section>
      )}

      {data.matches.length > 0 && (
        <section>
          <h2>Raqobatchilardagi nomlari</h2>
          <ul className="plain-list">
            {data.matches.map((match) => (
              <li key={match.id}>
                <span>{match.url ? <PostLink url={match.url}>{match.name}</PostLink> : match.name}</span>
                {match.confirmed
                  ? <button className="link-button" disabled={action.busy} onClick={() => undo(match.id)}>Tasdiqni bekor qilish</button>
                  : <a href="#/tasdiqlash">tasdiqlash kutilmoqda</a>}
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}
