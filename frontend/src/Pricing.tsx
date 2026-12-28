import { useEffect, useState, type FormEvent } from "react";
import { api, type Overview, type PriceRow, type Product } from "./api";
import { CONDITIONS, money, PostLink, Status, useAction, useLoad, when } from "./ui";

type Group = { status: string; total: number; items: (PriceRow & { image: number | null })[] };
type Board = { total: number; groups: Group[] };
type Notice = { text: string; undo?: () => Promise<unknown> };

const HEADINGS: Record<string, [title: string, hint: string]> = {
  expensive: ["Siz eng arzon emassiz", "Tavsiya narx eng arzon raqobatchidan biroz past. Ishlatilgan telefonda avval narxni bosib e'lonni oching: holati siznikiga o'xshaydimi?"],
  question: ["Sizdan javob kerak", "Javob bersangiz, narxi darrov solishtiriladi."],
  cheapest: ["Siz eng arzonsiz", "Hozircha hech narsa qilish shart emas."],
  none: ["Solishtiradigan narx yo'q", "Kanallarda mos e'lon chiqsa, o'zi yuqoriga ko'tariladi."],
};
const LADDER = 5;

function headline(count: Record<string, number>, total: number): string {
  if (!total) return "Mahsulotlaringizni qo'shing";
  if (count.expensive) return `${count.expensive} ta mahsulotda eng arzoni siz emas`;
  if (count.question) return `${count.question} ta mahsulot javobingizni kutyapti`;
  if (count.cheapest) return "Solishtirilgan mahsulotlarda eng arzoni siz";
  return "Hali solishtiradigan narx yo'q";
}

export function Pricing() {
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const [notice, setNotice] = useState<Notice | null>(null);
  const action = useAction();
  const { data, error, reload } = useLoad<Board>(`/pricing?${new URLSearchParams({ q: query })}`, 60_000);
  const { data: state } = useLoad<Overview>("/overview", 60_000);
  useEffect(() => {
    const timer = setTimeout(() => setQuery(text.trim()), 300);
    return () => clearTimeout(timer);
  }, [text]);
  const changed = (next: Notice) => { setNotice(next); reload(); };
  const count = Object.fromEntries((data?.groups ?? []).map((group) => [group.status, group.total]));

  return (
    <>
      <div>
        <h1>{data && !query ? headline(count, data.total) : "Narxlar"}</h1>
        {state && <p className="muted">{state.channels} ta kanal kuzatilyapti. Oxirgi tekshiruv: {when(state.last_poll_at)}.</p>}
      </div>
      {(data?.total || query) ? (
        <div className="filters"><label>Mahsulot qidirish<input type="search" value={text} onChange={(e) => setText(e.target.value)} /></label></div>
      ) : null}
      <div role="status" className="notice-line">
        {notice && <p>{notice.text} {notice.undo && (
          <button className="link-button" disabled={action.busy}
            onClick={() => action.run(async () => { await notice.undo!(); changed({ text: "Qaytarildi." }); })}>Qaytarish</button>)}</p>}
      </div>
      {action.error && <p className="error" role="alert">{action.error}</p>}
      <Status error={error} loading={!data} retry={reload} />
      {data && data.total === 0 && (query ? <p>Bunday mahsulot topilmadi.</p> : (
        <div className="prose">
          <p>Sotayotgan mahsulotlaringizni kiriting. Dastur ularni raqobatchi kanallaridagi narxlar bilan solishtirib, qancha qo'yishni taklif qiladi.</p>
          <p className="actions"><a className="button" href="#/mahsulotlar/yangi">Mahsulot qo'shish</a><a className="button quiet" href="#/mahsulotlar/fayl">Excel yuklash</a></p>
        </div>
      ))}
      {data?.groups.filter((group) => group.total > 0).map((group) => (
        <section key={group.status}>
          <h2>{HEADINGS[group.status][0]} ({group.total})</h2>
          <p className="muted">{HEADINGS[group.status][1]}</p>
          <ul className="board">
            {group.items.map((row) => (
              <li key={row.product.id}>
                <a className="board-name" href={`#/mahsulotlar/${row.product.id}`}>
                  {row.image ? <img src={`/api/images/own/${row.image}?small=true`} alt="" loading="lazy" /> : <span className="no-photo">rasm yo'q</span>}
                  <span><b>{row.product.name}</b><small>{CONDITIONS[row.product.condition]}</small></span>
                </a>
                <PriceAdvice row={row} changed={changed} />
              </li>
            ))}
          </ul>
          {group.total > group.items.length && <p className="muted">Birinchi {group.items.length} tasi ko'rsatildi. Qolganini qidiruvdan toping.</p>}
        </section>
      ))}
    </>
  );
}

/** Everybody's price in order, ours among them: the place in the row is the answer. */
function Ladder({ row }: { row: PriceRow }) {
  const { product, prices } = row;
  const own = product.price;
  const before = own === null ? prices.length : prices.filter((item) => item.converted! < own).length;
  const start = prices.slice(0, LADDER);
  const rest = prices.length - start.length;
  const steps = start.map((item) => (
    <li key={item.id}>
      <PostLink url={item.url}>{money(item.converted, product.currency)}</PostLink>
      <small>{item.competitor}{item.rate ? `, ${money(item.price, item.currency)}` : ""}</small>
    </li>
  ));
  if (own !== null) {
    steps.splice(Math.min(before, start.length), 0,
      <li key="own" className="ours"><span className="price-tag">{money(own, product.currency)}</span><small>siz</small></li>);
  }
  const more = rest > 0 && <li key="more"><small>yana {rest} ta narx</small></li>;
  if (more) steps.splice(own !== null && before > start.length ? start.length : steps.length, 0, more);
  return <ol className="ladder" aria-label="Narxlar arzonidan qimmatiga qarab">{steps}</ol>;
}

export function PriceAdvice({ row, changed }: { row: PriceRow; changed: (notice: Notice) => void }) {
  const { product, advice } = row;
  const [editing, setEditing] = useState(false);
  const action = useAction();
  const show = (amount: number | null) => money(amount, product.currency);
  const url = `/products/${product.id}`;

  const save = (values: { price?: string; cost?: string; condition?: string }, text: (saved: Product) => string) => action.run(async () => {
    const saved = await api<Product>(url, "PATCH", values);
    setEditing(false);
    const back: Record<string, string> = {};
    if (values.price !== undefined && product.price !== null) back.price = String(product.price);
    if (values.cost !== undefined) back.cost = product.cost === null ? "" : String(product.cost);
    changed({ text: text(saved), undo: Object.keys(back).length ? () => api(url, "PATCH", back) : undefined });
  });
  const setPrice = (price: number) => save({ price: String(price) }, () =>
    `${product.name}: narx ${show(product.price)} edi, ${show(price)} bo'ldi. Do'koningiz va kanalingizda ham almashtirishni unutmang.`);
  const answer = (id: number, same: boolean, name: string) => action.run(async () => {
    await api(`/review/matches/${id}`, "POST", { decision: same ? "same" : "different" });
    window.dispatchEvent(new Event("review-changed"));
    changed({
      text: same ? `${product.name}: «${name}» bilan solishtiriladi.` : `«${name}» boshqa mahsulot deb belgilandi.`,
      undo: async () => { await api(`/review/matches/${id}`, "POST", { decision: "undo" }); window.dispatchEvent(new Event("review-changed")); },
    });
  });
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    void save({ price: String(form.get("price")), cost: String(form.get("cost")) }, (saved) => `${product.name}: narx ${show(saved.price)}, tannarx ${show(saved.cost)} qilib saqlandi.`);
  }

  return (
    <div className="advice">
      <div className="advice-text">
        {advice && (
          <>
            <p className="lead">{product.price === null ? "Narxingiz kiritilmagan"
              : advice.status === "cheapest" ? "Sizdan arzoni yo'q"
              : advice.gap === 0 ? "Eng arzon raqobatchi bilan narxingiz teng"
              : `Eng arzon raqobatchidan ${show(advice.gap)} qimmatsiz`}</p>
            <Ladder row={row} />
            {row.competitors === 1 && <p className="muted">Hozircha bitta do'kon narxiga asoslangan.</p>}
          </>
        )}
        {row.status === "question" && product.missing.includes("condition") && (
          <>
            <p className="lead">Sotayotganingiz yangimi yoki ishlatilganmi?</p>
            {row.found > 0 && <p className="muted">Kanallarda shu modelning {row.found} ta narxi topilgan.</p>}
            <p className="actions">
              {[["new", "Yangi"], ["used", "Ishlatilgan"]].map(([value, name]) => (
                <button key={value} className="button" disabled={action.busy}
                  onClick={() => save({ condition: value }, () => `${product.name}: holati «${name.toLowerCase()}» qilib saqlandi.`)}>{name}</button>
              ))}
            </p>
          </>
        )}
        {row.status === "question" && product.missing.includes("storage") && (
          <p className="lead">Xotirasi necha GB? <a href={`#/mahsulotlar/${product.id}/tahrir`}>Kiritish</a></p>
        )}
        {row.status === "question" && row.pending.map((pair) => (
          <div key={pair.id} className="ask">
            <p className="lead">Raqobatchidagi {pair.url ? <PostLink url={pair.url}>{pair.name}</PostLink> : pair.name} shu mahsulotmi?</p>
            <p className="actions">
              <button className="button" disabled={action.busy} onClick={() => answer(pair.id, true, pair.name)}>Ha, shu</button>
              <button className="button quiet" disabled={action.busy} onClick={() => answer(pair.id, false, pair.name)}>Yo'q, boshqa</button>
            </p>
          </div>
        ))}
        {row.status === "none" && (
          <>
            {row.skipped ? (
              <p>Kanalda <PostLink url={row.skipped.url}>{money(row.skipped.price, row.skipped.currency)}</PostLink> narx bor,
                lekin solishtirib bo'lmaydi: {row.skipped.reasons.join(", ")}.</p>
            ) : row.rejected.length === 0 && <p>Kuzatilayotgan kanallarda bu mahsulot topilmadi. <a href="#/kanallar">Boshqa kanal qo'shish</a></p>}
            {row.rejected.map((pair) => (
              <p key={pair.id}>Raqobatchidagi {pair.url ? <PostLink url={pair.url}>{pair.name}</PostLink> : pair.name} uchun «boshqa mahsulot» deb javob bergansiz.{" "}
                <button className="link-button" disabled={action.busy} onClick={() => answer(pair.id, true, pair.name)}>Yo'q, bu shu mahsulot</button></p>
            ))}
          </>
        )}
        {action.error && <p className="error" role="alert">{action.error}</p>}
      </div>

      <div className="advice-action">
        {editing ? (
          <form onSubmit={submit}>
            <label>Narx, {product.currency}<input name="price" required inputMode="decimal" maxLength={50} defaultValue={product.price ?? ""} autoFocus /></label>
            <label>Tannarx, {product.currency}<input name="cost" inputMode="decimal" maxLength={50} defaultValue={product.cost ?? ""} placeholder="ixtiyoriy" /></label>
            <p className="actions"><button className="button" disabled={action.busy}>Saqlash</button>
              <button type="button" className="link-button" onClick={() => setEditing(false)}>Bekor qilish</button></p>
          </form>
        ) : (
          <>
            {advice?.status === "expensive" && advice.suggested !== null && (
              <>
                <p><small>Tavsiya narx</small><b className="suggested">{show(advice.suggested)}</b></p>
                <p className="muted">{advice.suggested_profit !== null ? `Shunda foyda ${show(advice.suggested_profit)}.` : "Tannarx kiritilmagan, zarar bo'lmasligini tekshiring."}</p>
                <button className="button" disabled={action.busy} onClick={() => setPrice(advice.suggested!)}>{show(advice.suggested)} qilish</button>
              </>
            )}
            {advice?.loss && <p>Raqobatchidan arzon qilsangiz, foyda qolmaydi: tannarxingiz {show(product.cost)}.</p>}
            {advice?.status === "cheapest" && advice.suggested !== null && (
              <>
                <p>Narxni {show(advice.suggested)} gacha ko'tarsangiz ham eng arzoni bo'lib qolasiz.</p>
                <button className="button quiet" disabled={action.busy} onClick={() => setPrice(advice.suggested!)}>{show(advice.suggested)} qilish</button>
              </>
            )}
            {!advice && <p><small>Sizning narxingiz</small><b>{show(product.price)}</b></p>}
            {row.profit !== null && <p className="muted">Hozirgi foyda: {show(row.profit)}</p>}
            <button className="link-button" onClick={() => setEditing(true)}>Narx va tannarxni kiritish</button>
          </>
        )}
      </div>
    </div>
  );
}
