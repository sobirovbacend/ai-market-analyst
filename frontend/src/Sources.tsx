import { type FormEvent } from "react";
import { api, type Job } from "./api";
import { RIVAL_TABS } from "./Offers";
import { PostLink, Status, Table, Tabs, useAction, useLoad, when } from "./ui";

type Source = {
  id: number; name: string; is_own: boolean; handle: string; url: string; active: boolean; error: string | null;
  last_polled_at: string | null; posts: number; last_post_at: string | null;
};
type Data = { items: Source[]; limit: number; can_add: boolean; job: Job };

export function Sources() {
  const { data, error, reload } = useLoad<Data>("/sources", 5000);
  const action = useAction();
  if (!data) return <Status error={error} loading retry={reload} />;
  const running = data.job?.state === "running";

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const element = event.currentTarget;
    const form = new FormData(element);
    void action.run(async () => {
      await api("/sources", "POST", { link: form.get("link"), name: form.get("name"), own: form.get("own") === "on" });
      element.reset();
      reload();
    });
  }
  const setActive = (source: Source) => action.run(async () => {
    await api(`/sources/${source.id}/active`, "POST", { active: !source.active });
    reload();
  });

  return (
    <>
      <div>
        <h1>Kuzatilayotgan kanallar</h1>
        <Tabs items={RIVAL_TABS} current="kanallar" />
        <p className="muted">Faqat ochiq Telegram kanallari o'qiladi. Kanalga a'zo bo'linmaydi va hech narsa yozilmaydi.</p>
      </div>
      <section>
        <h2>Kanal qo'shish</h2>
        {data.can_add ? (
          <form className="form" onSubmit={add}>
            <label>Havola yoki @nom<input name="link" required maxLength={200} placeholder="https://t.me/kanal" /></label>
            <label>Do'kon nomi (ixtiyoriy)<input name="name" maxLength={200} /></label>
            <label className="check wide"><input type="checkbox" name="own" /> Bu bizning kanalimiz</label>
            <p className="wide actions"><button className="button" disabled={action.busy || running}>{running ? "Qo'shilmoqda..." : "Qo'shish"}</button></p>
          </form>
        ) : <p>Hozir faqat sayt ishlayapti. Kanal qo'shish uchun dasturni to'liq ishga tushiring: python -m analyst run</p>}
        {data.job && !running && <p className={data.job.state === "failed" ? "error" : ""} role="status">{data.job.message}</p>}
        {(action.error || error) && <p className="error" role="alert">{action.error || error}</p>}
      </section>
      <section>
        <h2>Kanallar: {data.items.filter((s) => s.active).length} tasi kuzatilyapti, eng ko'pi {data.limit} ta</h2>
        {data.items.length === 0 ? <p>Hali kanal yo'q.</p> : (
          <Table label="Kanallar" head={["Do'kon", "Kanal", "Postlar", "Oxirgi post", "Oxirgi tekshiruv", "Holati", ""]}>
            {data.items.map((source) => (
              <tr key={source.id}>
                <th scope="row">{source.name}{source.is_own && <small>bizning kanal</small>}</th>
                <td><PostLink url={source.url}>@{source.handle}</PostLink></td>
                <td className="number">{source.posts}</td>
                <td className="number">{source.last_post_at ? when(source.last_post_at) : "yo'q"}</td>
                <td className="number">{when(source.last_polled_at)}</td>
                <td className={source.active && source.error ? "error" : ""}>{!source.active ? "to'xtatilgan" : source.error ? `xato: ${source.error}` : "kuzatilyapti"}</td>
                <td><button className="link-button" disabled={action.busy} onClick={() => setActive(source)}
                  aria-label={`${source.name}: ${source.active ? "to'xtatish" : "davom ettirish"}`}>{source.active ? "To'xtatish" : "Davom ettirish"}</button></td>
              </tr>
            ))}
          </Table>
        )}
      </section>
    </>
  );
}
