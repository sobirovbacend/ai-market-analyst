import { useState } from "react";
import { api, sendFile, type ApiError, type Photo, type Product } from "./api";
import { useAction } from "./ui";

const ANGLES: [value: string, name: string][] = [["", "Tomoni ko'rsatilmagan"], ["front", "Old tomoni"], ["back", "Orqa tomoni"], ["side", "Yon tomoni"], ["other", "Boshqa"]];
const LIMIT = 10 * 1024 * 1024;

export function ProductPhotos({ product, photos, reload }: { product: Product; photos: Photo[]; reload: () => void }) {
  const action = useAction();
  const [progress, setProgress] = useState("");
  const [problems, setProblems] = useState<string[]>([]);

  const upload = (files: File[]) => action.run(async () => {
    const failed: string[] = [];
    for (const [index, file] of files.entries()) {
      setProgress(`Yuklanmoqda: ${index + 1} / ${files.length}`);
      try {
        if (file.size > LIMIT) throw new Error("Rasm juda katta (10 MB gacha bo'lsin).");
        await sendFile(`/products/${product.id}/images`, file);
      } catch (exc) {
        failed.push(`${file.name}: ${(exc as ApiError).message}`);
      }
    }
    setProgress("");
    setProblems(failed);
    reload();
  });
  const change = (photo: Photo, values: Partial<Photo>) => action.run(async () => {
    await api(`/images/own/${photo.id}`, "PUT", { angle: photo.angle, color: photo.color, ...values });
    reload();
  });
  const remove = (photo: Photo) => action.run(async () => {
    if (!window.confirm("Bu rasm o'chirilsinmi? Uni qaytarib bo'lmaydi.")) return;
    await api(`/images/own/${photo.id}`, "DELETE");
    reload();
  });

  return (
    <section>
      <h2>Rasmlar</h2>
      <p className="muted">{photos.length === 0 && "Hali rasm yo'q. "}Old, orqa va yon tomonidan 3–5 ta aniq rasm yuklang. JPEG, PNG yoki WebP, har biri 10 MB gacha.</p>
      <label className="file">Rasm tanlash
        <input type="file" multiple accept="image/jpeg,image/png,image/webp" disabled={action.busy}
          onChange={(e) => { const files = [...(e.target.files ?? [])]; e.target.value = ""; if (files.length) void upload(files); }} /></label>
      {progress && <p role="status">{progress}</p>}
      {(action.error || problems.length > 0) && (
        <div className="error" role="alert">{action.error}{problems.map((line) => <p key={line}>{line}</p>)}</div>
      )}
      {photos.length > 0 && (
        <ul className="gallery">
          {photos.map((photo, i) => (
            <li key={photo.id}>
              <a href={`/api/images/own/${photo.id}`} target="_blank" rel="noreferrer">
                <img src={`/api/images/own/${photo.id}?small=true`} alt={`${product.name}, ${i + 1}-rasm`} loading="lazy" /></a>
              <select aria-label={`${i + 1}-rasm tomoni`} value={photo.angle} disabled={action.busy} onChange={(e) => change(photo, { angle: e.target.value })}>
                {ANGLES.map(([value, name]) => <option key={value} value={value}>{name}</option>)}
              </select>
              <input key={photo.color} aria-label={`${i + 1}-rasmdagi rang`} placeholder="Rangi" maxLength={100} defaultValue={photo.color}
                onBlur={(e) => { if (e.target.value !== photo.color) void change(photo, { color: e.target.value }); }} />
              {photo.small && <small>Rasm kichik ({photo.width}×{photo.height}), kattarog'ini yuklagan yaxshi.</small>}
              <button className="link-button" disabled={action.busy} onClick={() => remove(photo)} aria-label={`${i + 1}-rasmni o'chirish`}>O'chirish</button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
