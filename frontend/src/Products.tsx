import { useEffect, useState, type FormEvent } from "react";
import { api, sendFile, type Market, type Product } from "./api";
import { ATTRIBUTES, CONDITIONS, money, Status, Table, useAction, useLoad } from "./ui";

type Row = Product & { market: Market; image: number | null };
type List = { items: Row[]; total: number; page: number; size: number; categories: string[] };

function difference(gap: number, currency: string): string {
  const rounded = Math.round(gap * 100) / 100;
  return rounded === 0 ? "teng" : `${money(Math.abs(rounded), currency)} ${rounded > 0 ? "qimmatman" : "arzonman"}`;
}

export function Products() {
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("");
  const [archived, setArchived] = useState(false);
  const [page, setPage] = useState(1);
  useEffect(() => {
    const timer = setTimeout(() => { setQuery(text); setPage(1); }, 300);
    return () => clearTimeout(timer);
  }, [text]);
  const params = new URLSearchParams({ q: query, category, archived: String(archived), page: String(page) });
  const { data, error, reload } = useLoad<List>(`/products?${params}`);
  const filtered = Boolean(query || category || archived);

  return (
    <>
      <div className="title-row">
        <h1>Mahsulotlarim</h1>
        <a className="button" href="#/mahsulotlar/yangi">Mahsulot qo'shish</a>
        <a className="button quiet" href="#/mahsulotlar/fayl">Excel yuklash</a>
      </div>
      <div className="filters">
        <label>Qidirish<input type="search" value={text} onChange={(e) => setText(e.target.value)} /></label>
        <label>Kategoriya
          <select value={category} onChange={(e) => { setCategory(e.target.value); setPage(1); }}>
            <option value="">Hammasi</option>
            {(data?.categories ?? (category ? [category] : [])).map((name) => <option key={name}>{name}</option>)}
          </select>
        </label>
        <label className="check"><input type="checkbox" checked={archived}
          onChange={(e) => { setArchived(e.target.checked); setPage(1); }} /> Arxivdagilar</label>
      </div>
      <Status error={error} loading={!data} retry={reload} />
      {data && data.total === 0 && (
        <p>{filtered ? "Bu shartga mos mahsulot topilmadi." : "Hali mahsulot yo'q. Bittasini qo'shing yoki Excel fayl yuklang."}</p>
      )}
      {data && data.total > 0 && (
        <Table label="Mahsulotlar" head={["Mahsulot", "Holati", "Mening narxim", "Eng arzon raqobatchi", "Farqi"]}>
          {data.items.map((row) => (
            <tr key={row.id}>
              <th scope="row">
                <div className="with-photo">
                  {row.image ? <img src={`/api/images/own/${row.image}?small=true`} alt="" loading="lazy" /> : <span className="no-photo">rasm yo'q</span>}
                  <div><a href={`#/mahsulotlar/${row.id}`}>{row.name}</a><small>{row.category}</small></div>
                </div>
              </th>
              <td>{CONDITIONS[row.condition]}</td>
              <td className="number">{money(row.price, row.currency)}</td>
              <td className="number">{row.market.low !== null ? money(row.market.low, row.currency) : ""}</td>
              <td>{row.market.low !== null && row.price !== null ? difference(row.price - row.market.low, row.currency)
                : row.missing.length ? <span className="muted">{row.missing.map((m) => ATTRIBUTES[m]).join(" va ")} ko'rsatilmagan</span>
                : <span className="muted">raqobatchida topilmadi</span>}</td>
            </tr>
          ))}
        </Table>
      )}
      {data && data.total > data.size && (
        <p className="pager">
          <button className="button quiet" disabled={page === 1} onClick={() => setPage(page - 1)}>Oldingi</button>
          {page} / {Math.ceil(data.total / data.size)}
          <button className="button quiet" disabled={page * data.size >= data.total} onClick={() => setPage(page + 1)}>Keyingi</button>
        </p>
      )}
    </>
  );
}

export function ProductForm({ id }: { id?: number }) {
  return id ? <EditForm id={id} /> : <Form />;
}

function EditForm({ id }: { id: number }) {
  const { data, error, reload } = useLoad<{ product: Product }>(`/products/${id}`);
  return data ? <Form product={data.product} /> : <Status error={error} loading retry={reload} />;
}

function Form({ product }: { product?: Product }) {
  const action = useAction();
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const body = Object.fromEntries(new FormData(event.currentTarget));
    void action.run(async () => {
      const saved = await api<Product>(product ? `/products/${product.id}` : "/products", product ? "PUT" : "POST", body);
      window.location.hash = `#/mahsulotlar/${saved.id}`;
    });
  }
  return (
    <>
      <h1>{product ? "Mahsulotni tahrirlash" : "Yangi mahsulot"}</h1>
      <form className="form" onSubmit={submit}>
        <label className="wide">Nomi va modeli
          <input name="name" required maxLength={200} defaultValue={product?.name} placeholder="iPhone 13 Pro 128GB" />
          <small>Nomi o'zgarsa, tasdiqlangan mosliklar qayta so'raladi.</small></label>
        <label>Kategoriya<input name="category" required maxLength={100} defaultValue={product?.category} placeholder="smartfon" /></label>
        <label>Xotira<input name="storage" maxLength={20} defaultValue={product?.storage.toUpperCase()} placeholder="128GB" /></label>
        <label>Narx<input name="price" required inputMode="decimal" maxLength={50} defaultValue={product?.price ?? ""} /></label>
        <label>Valyuta
          <select name="currency" required defaultValue={product?.currency ?? ""}>
            <option value="" disabled>Tanlang</option>
            <option value="UZS">so'm (UZS)</option><option value="USD">dollar (USD)</option><option value="RUB">rubl (RUB)</option>
          </select></label>
        <label>Holati
          <select name="condition" defaultValue={product?.condition ?? ""}>
            <option value="">Ko'rsatilmagan</option><option value="new">Yangi</option><option value="used">Ishlatilgan</option>
          </select>
          <small>Holatsiz narx raqobatchilar bilan solishtirilmaydi.</small></label>
        <label>Rangi<input name="color" maxLength={100} defaultValue={product?.color} /></label>
        <label>Tannarx (ixtiyoriy)<input name="cost" inputMode="decimal" maxLength={50} defaultValue={product?.cost ?? ""} />
          <small>Narx bilan bir valyutada.</small></label>
        <label>Havola (ixtiyoriy)<input name="url" type="url" maxLength={500} defaultValue={product?.url} /></label>
        {action.error && <p className="error wide" role="alert">{action.error}</p>}
        <p className="wide actions">
          <button className="button" disabled={action.busy}>{action.busy ? "Saqlanmoqda..." : "Saqlash"}</button>
          <a href={product ? `#/mahsulotlar/${product.id}` : "#/mahsulotlar"}>Bekor qilish</a>
        </p>
      </form>
    </>
  );
}

type Plan = {
  counts: Record<"add" | "update" | "same" | "error", number>; total: number;
  rows: { line: number; action: string; name: string; price: number | null; currency: string; changes: string[]; errors: string[]; warnings: string[] }[];
};
const ACTIONS: Record<string, string> = { add: "yangi", update: "yangilanadi", same: "o'zgarmaydi", error: "yuklanmaydi" };

export function ProductImport() {
  const [file, setFile] = useState<File | null>(null);
  const [plan, setPlan] = useState<Plan | null>(null);
  const [done, setDone] = useState("");
  const action = useAction();

  function choose(chosen: File | null) {
    setFile(chosen);
    setPlan(null);
    setDone("");
    if (chosen) void action.run(async () => setPlan(await sendFile<Plan>("/import/preview", chosen)));
  }
  const save = () => action.run(async () => {
    const result = await sendFile<{ added: number; updated: number; skipped: number }>("/import", file!);
    setDone(`${result.added} ta qo'shildi, ${result.updated} ta yangilandi yoki o'zgarmadi, ${result.skipped} ta o'tkazib yuborildi.`);
    setPlan(null);
  });
  const usable = plan ? plan.counts.add + plan.counts.update : 0;

  return (
    <>
      <h1>Excel yuklash</h1>
      <div className="prose">
        <p>Birinchi qatorda ustun nomlari bo'lsin: nomi, kategoriya, narx, valyuta, xotira, holat, rang, tannarx, havola.
          Birinchi to'rttasi majburiy. Xotira va holat bo'lmasa, narx solishtirilmaydi.</p>
        <p>Avval nima o'zgarishini ko'rasiz, keyin saqlaysiz.</p>
      </div>
      <label className="file">Fayl (.xlsx yoki .csv, 5 MB gacha)
        <input type="file" accept=".xlsx,.csv" disabled={action.busy} onChange={(e) => choose(e.target.files?.[0] ?? null)} /></label>
      {action.busy && <p role="status">{plan ? "Saqlanmoqda..." : "Tekshirilmoqda..."}</p>}
      {action.error && <p className="error" role="alert">{action.error}</p>}
      {done && <p role="status"><b>Yuklandi.</b> {done} <a href="#/mahsulotlar">Mahsulotlarni ko'rish</a></p>}
      {plan && (
        <section>
          <h2>{plan.counts.add} ta yangi, {plan.counts.update} ta yangilanadi, {plan.counts.same} ta o'zgarmaydi, {plan.counts.error} ta xato</h2>
          <p className="actions">
            <button className="button" disabled={action.busy || !usable} onClick={save}>{usable} ta mahsulotni saqlash</button>
          </p>
          <Table label="Fayldagi qatorlar" head={["Qator", "Mahsulot", "Narx", "Natija", "Izoh"]}>
            {plan.rows.map((row) => (
              <tr key={row.line}>
                <td>{row.line}</td><th scope="row">{row.name || "nomsiz"}</th>
                <td className="number">{row.price === null ? "" : money(row.price, row.currency)}</td>
                <td className={row.action === "error" ? "error" : ""}>{ACTIONS[row.action]}</td>
                <td>{[...row.errors, ...row.changes, ...row.warnings].map((line, i) => <div key={i}>{line}</div>)}</td>
              </tr>
            ))}
          </Table>
          {plan.total > plan.rows.length && <p className="muted">Birinchi {plan.rows.length} ta qator ko'rsatildi, jami {plan.total} ta.</p>}
        </section>
      )}
    </>
  );
}
