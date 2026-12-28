import { useEffect, useState } from "react";
import type { OfferRow } from "./api";
import { CONDITIONS, money, Photos, PostLink, Status, Table, Tabs, useLoad, when } from "./ui";

type Offer = OfferRow & { images: number[]; own: { id: number; name: string; price: number | null; currency: string } | null };
type Data = { items: Offer[]; total: number; page: number; size: number; days: number };

export const RIVAL_TABS: [path: string, name: string][] = [["raqobatchilar", "Narxlari"], ["yangiliklar", "O'zgarishlar"], ["kanallar", "Kanallar"]];

export function Offers() {
  const [text, setText] = useState("");
  const [query, setQuery] = useState("");
  const [condition, setCondition] = useState("");
  const [page, setPage] = useState(1);
  useEffect(() => {
    const timer = setTimeout(() => { setQuery(text.trim()); setPage(1); }, 300);
    return () => clearTimeout(timer);
  }, [text]);
  const { data, error, reload } = useLoad<Data>(`/offers?${new URLSearchParams({ q: query, condition, page: String(page) })}`);

  return (
    <>
      <div>
        <h1>Raqobatchilar qanchaga sotyapti</h1>
        <Tabs items={RIVAL_TABS} current="raqobatchilar" />
      </div>
      <div className="filters">
        <label>Mahsulot qidirish<input type="search" value={text} placeholder="iPhone 15" onChange={(e) => setText(e.target.value)} /></label>
        <label>Holati
          <select value={condition} onChange={(e) => { setCondition(e.target.value); setPage(1); }}>
            <option value="">Hammasi</option><option value="new">Yangi</option><option value="used">Ishlatilgan</option>
          </select></label>
      </div>
      <Status error={error} loading={!data} retry={reload} />
      {data && data.total === 0 && <p>{query || condition ? "Bu shartga mos narx topilmadi."
        : <>Oxirgi {data.days} kunda narx topilmadi. <a href="#/kanallar">Kanal qo'shing</a></>}</p>}
      {data && data.total > 0 && (
        <div>
          <p className="muted">Oxirgi {data.days} kunda {data.total} ta narx, yangisi birinchi.</p>
          <Table label="Raqobatchi narxlari" head={["Mahsulot", "Narxi", "Holati", "Do'kon", "E'lon", "Bizda"]}>
            {data.items.map((item) => (
              <tr key={item.id}>
                <th scope="row">{item.name}{item.color && <small>{item.color}</small>}<Photos kind="post" ids={item.images} label={item.name} max={2} /></th>
                <td className="number"><b>{money(item.price, item.currency)}</b>{item.price_from && " dan"}</td>
                <td>{CONDITIONS[item.condition]}</td>
                <td>{item.competitor}</td>
                <td className="number"><PostLink url={item.url}>{when(item.observed_at, false)}</PostLink></td>
                <td className="number">{item.own ? <a href={`#/mahsulotlar/${item.own.id}`}>{money(item.own.price, item.own.currency)}</a> : <span className="muted">yo'q</span>}</td>
              </tr>
            ))}
          </Table>
        </div>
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
