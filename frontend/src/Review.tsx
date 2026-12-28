import { useState, type FormEvent } from "react";
import { api, type OfferRow } from "./api";
import { CONDITIONS, money, Photos, PostLink, Status, useAction, useLoad, when } from "./ui";

type Pair = { id: number; own_id: number; own: string; theirs: string; url: string | null; similarity: number; method: string; same: boolean };
type PairWithPhotos = Pair & { own_images: number[]; their_images: number[] };
type Price = OfferRow & { reason: string; text: string; images: number[] };
type Decided = OfferRow & { decision: string; old_price: number; old_currency: string | null };
type Data = { matches: PairWithPhotos[]; prices: Price[]; decided_matches: Pair[]; decided_prices: Decided[] };

export function Review() {
  const { data, error, reload } = useLoad<Data>("/review");
  const action = useAction();
  const decide = (path: string, body: object) => action.run(async () => {
    try {
      await api(`/review/${path}`, "POST", body);
    } finally {
      window.dispatchEvent(new Event("review-changed"));
      reload();
    }
  });
  if (!data) return <Status error={error} loading retry={reload} />;
  const empty = !data.matches.length && !data.prices.length;

  return (
    <>
      <div>
        <h1>Tasdiqlash</h1>
        <p className="muted">Bu yerdagi mosliklar va narxlar siz tasdiqlamaguningizcha hech qaysi hisobga kirmaydi.</p>
        {(action.error || error) && <p className="error" role="alert">{action.error || error}</p>}
        {empty && <p>Hozir tasdiqlaydigan narsa yo'q.</p>}
      </div>
      {data.matches.length > 0 && (
        <section>
          <h2>Bu bir xil mahsulotmi? ({data.matches.length})</h2>
          <ul className="cards">
            {data.matches.map((pair) => (
              <li key={pair.id}>
                <div className="pair">
                  <div><small>Bizniki</small><a href={`#/mahsulotlar/${pair.own_id}`}>{pair.own}</a>
                    {pair.own_images.length ? <Photos kind="own" ids={pair.own_images} label={pair.own} /> : <small>rasm yuklanmagan</small>}</div>
                  <div><small>Raqobatchida</small>{pair.url ? <PostLink url={pair.url}>{pair.theirs}</PostLink> : pair.theirs}
                    {pair.their_images.length ? <Photos kind="post" ids={pair.their_images} label={pair.theirs} /> : <small>rasm hali yuklab olinmagan</small>}</div>
                </div>
                <p className="muted">Nomlar o'xshashligi {pair.similarity}%{pair.method === "ai" && ", AI taxmini"}</p>
                <p className="actions">
                  <button className="button" disabled={action.busy} onClick={() => decide(`matches/${pair.id}`, { decision: "same" })}>Bir xil</button>
                  <button className="button quiet" disabled={action.busy} onClick={() => decide(`matches/${pair.id}`, { decision: "different" })}>Boshqa mahsulot</button>
                </p>
              </li>
            ))}
          </ul>
        </section>
      )}
      {data.prices.length > 0 && (
        <section>
          <h2>Narx to'g'rimi? ({data.prices.length})</h2>
          <ul className="cards">
            {data.prices.map((price) => <PriceCard key={price.id} price={price} busy={action.busy} decide={(body) => decide(`prices/${price.id}`, body)} />)}
          </ul>
        </section>
      )}
      {(data.decided_matches.length > 0 || data.decided_prices.length > 0) && (
        <section>
          <h2>Oxirgi qarorlar</h2>
          <ul className="plain-list">
            {data.decided_matches.map((pair) => (
              <li key={`m${pair.id}`}>
                <span>{pair.own} va {pair.theirs}: {pair.same ? "bir xil" : "boshqa mahsulot"}</span>
                <button className="link-button" disabled={action.busy} onClick={() => decide(`matches/${pair.id}`, { decision: "undo" })}>Bekor qilish</button>
              </li>
            ))}
            {data.decided_prices.map((price) => (
              <li key={`p${price.id}`}>
                <span>{price.name}, {price.competitor}: {money(price.old_price, price.old_currency)}{" "}
                  {price.decision === "fix" ? `o'rniga ${money(price.price, price.currency)}` : price.decision === "correct" ? "to'g'ri" : "noto'g'ri"}</span>
                <button className="link-button" disabled={action.busy} onClick={() => decide(`prices/${price.id}`, { decision: "undo" })}>Bekor qilish</button>
              </li>
            ))}
          </ul>
        </section>
      )}
    </>
  );
}

function PriceCard({ price, busy, decide }: { price: Price; busy: boolean; decide: (body: object) => void }) {
  const [fixing, setFixing] = useState(false);
  function fix(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    decide({ decision: "fix", price: Number(String(form.get("price")).replace(/\s/g, "").replace(",", ".")), currency: form.get("currency") });
  }
  return (
    <li>
      <p><b>{price.name}</b>, {CONDITIONS[price.condition]}: <b>{money(price.price, price.currency)}</b></p>
      <p className="muted">{price.competitor}, {when(price.observed_at)}. Sababi: {price.reason}. <PostLink url={price.url} /></p>
      <Photos kind="post" ids={price.images} label={price.name} />
      <details><summary>Post matni</summary><p className="post-text">{price.text}</p></details>
      {fixing ? (
        <form className="actions" onSubmit={fix}>
          <label>To'g'ri narx<input name="price" required inputMode="decimal" pattern="[\d\s]+([.,]\d+)?" title="Faqat raqam" autoFocus /></label>
          <label>Valyuta<select name="currency" defaultValue={price.currency ?? "USD"}><option>USD</option><option>UZS</option><option>RUB</option></select></label>
          <button className="button" disabled={busy}>Saqlash</button>
          <button type="button" className="link-button" onClick={() => setFixing(false)}>Bekor qilish</button>
        </form>
      ) : (
        <p className="actions">
          {price.currency && <button className="button" disabled={busy} onClick={() => decide({ decision: "correct" })}>To'g'ri</button>}
          <button className="button quiet" disabled={busy} onClick={() => decide({ decision: "wrong" })}>Noto'g'ri</button>
          <button className="button quiet" disabled={busy} onClick={() => setFixing(true)}>Narxni tuzatish</button>
        </p>
      )}
    </li>
  );
}
