import { useEffect, useRef } from "react";
import { api, type Job } from "./api";
import { PostLink, Status, Tabs, useAction, useLoad, when } from "./ui";

type Item = { id: number; kind: string; title: string; period_start: string; period_end: string; created_at: string };
type List = { items: Item[]; total: number; can_create: boolean; jobs: Record<string, Job> };
type Block = { type: "heading" | "item" | "text"; text: string; note?: string; url?: string };
type Report = Item & { sections: { kind: "facts" | "ai" | "unconfirmed"; title: string; blocks: Block[] }[] };
const KINDS: [kind: string, name: string][] = [["daily", "Kunlik"], ["weekly", "Haftalik"], ["monthly", "Oylik"]];

export const REPORT_TABS: [path: string, name: string][] = [["hisobotlar", "Hisobotlar"], ["analitika", "Analitika"]];

export function Reports() {
  const { data, error, reload } = useLoad<List>("/reports", 4000);
  const action = useAction();
  const waitingFor = useRef("");
  useEffect(() => {
    const job = data?.jobs[waitingFor.current];
    if (job?.state === "done") {
      waitingFor.current = "";
      window.location.hash = `#/hisobotlar/${job.message}`;
    }
  }, [data]);
  if (!data) return <Status error={error} loading retry={reload} />;
  const running = Object.values(data.jobs).some((job) => job?.state === "running");
  const failed = Object.values(data.jobs).find((job) => job?.state === "failed");
  const create = (kind: string) => action.run(async () => {
    await api("/reports", "POST", { kind });
    waitingFor.current = kind;
    reload();
  });
  return (
    <>
      <div>
        <h1>Hisobotlar</h1>
        <Tabs items={REPORT_TABS} current="hisobotlar" />
        {data.can_create ? (
          <>
            <p className="muted">Yangi hisobot Claude limitidan bitta chaqiruv oladi. Claude ishlamasa, faktlar baribir chiqadi.</p>
            <p className="actions">
              {KINDS.map(([kind, name]) => <button key={kind} className="button quiet" disabled={running || action.busy} onClick={() => create(kind)}>{name} hisobot yaratish</button>)}
            </p>
          </>
        ) : <p>Hozir faqat sayt ishlayapti. Yangi hisobot uchun dasturni to'liq ishga tushiring: python -m analyst run</p>}
        {running && <p role="status">Hisobot tayyorlanmoqda...</p>}
        {!running && failed && <p className="error" role="alert">{failed.message}</p>}
        {(action.error || error) && <p className="error" role="alert">{action.error || error}</p>}
      </div>
      {data.items.length === 0 ? <p>Hali hisobot yo'q.</p> : (
        <ul className="plain-list">
          {data.items.map((item) => (
            <li key={item.id}>
              <a href={`#/hisobotlar/${item.id}`}>{item.title}, {when(item.period_start, false)} – {when(item.period_end, false)}</a>
              <span className="muted">yaratilgan {when(item.created_at)}</span>
            </li>
          ))}
        </ul>
      )}
      {data.total > data.items.length && <p className="muted">Oxirgi {data.items.length} ta ko'rsatildi, jami {data.total} ta.</p>}
    </>
  );
}

export function ReportPage({ id }: { id: number }) {
  const { data, error, reload } = useLoad<Report>(`/reports/${id}`);
  if (!data) return <Status error={error} loading retry={reload} />;
  return (
    <>
      <div>
        <p><a href="#/hisobotlar">Hisobotlar</a></p>
        <h1>{data.title}</h1>
        <p className="muted">{when(data.period_start)} – {when(data.period_end)}</p>
      </div>
      {data.sections.map((section, i) => (
        <section key={i} className={`report ${section.kind}`}>
          <h2>{section.title}</h2>
          {section.kind === "ai" && <p className="muted">Bular fakt emas, Claude'ning taxmini. Qaror qilishdan oldin asosini tekshiring.</p>}
          {section.blocks.map((block, j) => block.type === "heading" ? <h3 key={j}>{block.text}</h3> : (
            <div key={j} className={block.type === "item" ? "fact" : ""}>
              <p>{block.text}</p>
              {block.note && <p className="muted">{block.note}</p>}
              {block.url && <PostLink url={block.url} />}
            </div>
          ))}
        </section>
      ))}
    </>
  );
}
