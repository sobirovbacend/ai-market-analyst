"""Finding the same garment in competitors' photos, and a trial that measures how well it works.

A local model turns a photo into a vector; similar garments have vectors that point the same way.
Nothing leaves this computer and no Claude calls are made. A similarity is only a proposal: two
garments can look the same and differ in fabric, so a person decides.
"""

from __future__ import annotations

import hashlib
import html
import os
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

import numpy as np
from PIL import Image
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from .config import Settings
from .db import Post, PostImage, Source
from .images import ImageRejected, ImageStore, read_picture

# Marqo fashionSigLIP (Apache-2.0), image part, 8-bit. The revision and checksum are fixed.
MODEL_URL = ("https://huggingface.co/Marqo/marqo-fashionSigLIP/resolve/"
             "c56244cc94f92419e8369fa71efdaf403b124ce8/onnx/vision_model_int8.onnx")
MODEL_SHA256 = "dae6e934667af50590c3d0ca69c7b14edc71f4df1b4f670e5ba6bc623495b691"
MODEL_FILE = "fashion-siglip-int8.onnx"
SIDE = 224
TOP = 5
PICTURES = (".jpg", ".jpeg", ".png", ".webp")

Embed = Callable[[Image.Image], np.ndarray]


class ModelError(RuntimeError):
    pass


def ensure_model(settings: Settings, url: str = MODEL_URL, sha256: str = MODEL_SHA256) -> Path:
    """The model file, downloaded once and checked."""
    target = settings.data_dir / "models" / MODEL_FILE
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".part")
    digest = hashlib.sha256()
    try:
        with urllib.request.urlopen(url, timeout=60) as reply, open(partial, "wb") as handle:
            while block := reply.read(1 << 20):
                digest.update(block)
                handle.write(block)
        if digest.hexdigest() != sha256:
            raise ModelError("the downloaded model has a wrong checksum")
        os.replace(partial, target)
    except OSError as exc:
        raise ModelError(f"the model was not downloaded: {type(exc).__name__}") from None
    finally:
        partial.unlink(missing_ok=True)
    return target


def prepare(image: Image.Image) -> np.ndarray:
    """The input the model was trained on: 224x224, values from -1 to 1."""
    small = image.convert("RGB").resize((SIDE, SIDE), Image.Resampling.BICUBIC)
    return (np.asarray(small, dtype=np.float32) / 127.5 - 1).transpose(2, 0, 1)[None]


class Embedder:
    def __init__(self, model: Path) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        options.enable_cpu_mem_arena = False  # slower, but memory is given back after every photo
        options.enable_mem_pattern = False
        self._session = ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
        self._input = self._session.get_inputs()[0].name
        names = [output.name for output in self._session.get_outputs()]
        self._output = next((name for name in ("image_embeds", "pooler_output") if name in names), names[-1])

    def __call__(self, image: Image.Image) -> np.ndarray:
        vector = self._session.run([self._output], {self._input: prepare(image)})[0].reshape(-1)
        return vector / np.linalg.norm(vector)


# --- comparing ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Garment:
    name: str
    files: list[str]  # names in the ImageStore


@dataclass(frozen=True)
class Found:
    post: Post
    file: str
    score: float  # cosine similarity, 1 = the same picture


def embed_files(embed: Embed, store: ImageStore, files: Iterable[str],
                progress: Callable[[int], None] = lambda done: None) -> dict[str, np.ndarray]:
    vectors: dict[str, np.ndarray] = {}
    for file in files:
        if file not in vectors:
            with Image.open(store.path(file)) as image:
                vectors[file] = embed(image)
            progress(len(vectors))
    return vectors


def most_similar(garment: Garment, photos: list[PostImage], vectors: dict[str, np.ndarray], top: int = TOP) -> list[Found]:
    """The posts with the most similar photo, best first. A reposted picture is shown once."""
    if not photos or not garment.files:
        return []
    ours = np.stack([vectors[file] for file in garment.files])
    theirs = np.stack([vectors[photo.file] for photo in photos])
    scores = (theirs @ ours.T).max(axis=1)
    result: list[Found] = []
    posts, pictures = set(), set()
    for index in np.argsort(-scores, kind="stable"):
        photo = photos[index]
        picture = photo.duplicate_of or photo.id
        if photo.post_id in posts or picture in pictures:
            continue
        posts.add(photo.post_id)
        pictures.add(picture)
        result.append(Found(photo.post, photo.file, float(scores[index])))
        if len(result) == top:
            break
    return result


def ready_photos(session: Session) -> list[PostImage]:
    return list(session.scalars(
        select(PostImage).where(PostImage.status == "ready").order_by(PostImage.id)
        .options(joinedload(PostImage.post).joinedload(Post.source).joinedload(Source.competitor))))


def read_garments(folder: Path, store: ImageStore) -> tuple[list[Garment], list[str]]:
    """Every subfolder is one garment with its photos; a photo directly in the folder is a garment too."""
    groups: dict[str, list[Path]] = {}
    for path in sorted(folder.rglob("*")):
        if path.is_file() and path.suffix.lower() in PICTURES:
            parts = path.relative_to(folder).parts
            groups.setdefault(parts[0] if len(parts) > 1 else path.stem, []).append(path)
    garments, refused = [], []
    for name, paths in groups.items():
        files = []
        for path in paths:
            try:
                picture = read_picture(path.read_bytes())
            except (ImageRejected, OSError) as exc:
                refused.append(f"{path.name}: {exc}")
                continue
            store.save(picture)
            files.append(picture.file)
        if files:
            garments.append(Garment(name, files))
    return garments, refused


# --- the trial ------------------------------------------------------------------------------


def trial_settings(settings: Settings, days: int) -> Settings:
    """A separate database and photo folder, so a trial never mixes with the real products."""
    folder = settings.data_dir / "trial"
    return replace(settings, data_dir=folder, image_days=days, max_channels=15, database_url=f"sqlite:///{(folder / 'trial.db').as_posix()}")


_PAGE = """<!doctype html><html lang="uz"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Rasm bo'yicha topish sinovi</title><style>
body{font:16px/1.5 system-ui,sans-serif;margin:0 auto;max-width:76rem;padding:1.5rem;color:#1b2440;background:#f5f7fa}
section{background:#fff;border:1px solid #d6dce7;border-radius:6px;padding:1rem;margin:1rem 0}
.row{display:flex;gap:1rem;overflow-x:auto}.item{flex:0 0 11rem;font-size:.875rem}
.item img{width:11rem;height:14rem;object-fit:contain;background:#eef1f6;border-radius:6px}
.ours{border-right:3px solid #ffd23f;padding-right:1rem}p{margin:.35rem 0;overflow-wrap:anywhere}
button{font:inherit;padding:.4rem .7rem;border:1px solid #596481;border-radius:6px;background:#fff;color:inherit;cursor:pointer}
button[aria-pressed=true]{background:#2747a8;color:#fff}#sum{position:sticky;top:0;background:#ffd23f;padding:.75rem 1rem;font-weight:600}
</style><h1>Rasm bo'yicha topish sinovi</h1>
<p>Chapda sizning kiyimingiz, o'ngda dastur topgan eng o'xshash postlar. Aynan shu kiyim bo'lsa, "Bir xil" ni bosing.
Birortasi ham mos kelmasa, "Hech biri emas" ni bosing.</p>
<p id="sum" aria-live="polite"></p>
"""
_SCRIPT = """<script>
const sections=[...document.querySelectorAll('section')];
function count(){let done=0,first=0,any=0;
 for(const s of sections){const on=[...s.querySelectorAll('.same')].map(b=>b.getAttribute('aria-pressed')==='true');
  const none=s.querySelector('.none').getAttribute('aria-pressed')==='true';
  if(on.includes(true)||none)done++;if(on[0])first++;if(on.includes(true))any++;}
 document.getElementById('sum').textContent=`Tekshirildi: ${done} / ${sections.length}. Topildi: ${any} ta, shundan birinchi o'rinda: ${first} ta.`;}
document.addEventListener('click',e=>{const b=e.target.closest('button');if(!b)return;
 const on=b.getAttribute('aria-pressed')!=='true';b.setAttribute('aria-pressed',on);
 if(on){const s=b.closest('section');
  s.querySelectorAll(b.classList.contains('none')?'.same':'.none').forEach(x=>x.setAttribute('aria-pressed',false));}
 count();});count();</script></html>"""


def trial_page(results: list[tuple[Garment, list[Found]]], store: ImageStore) -> str:
    def picture(file: str, label: str) -> str:
        path = store.path(file, small=True).relative_to(store.folder.parent).as_posix()
        return f'<img src="{html.escape(path)}" alt="{html.escape(label)}" loading="lazy">'

    parts = [_PAGE]
    for garment, found in results:
        parts.append(f'<section><h2>{html.escape(garment.name)}</h2><div class="row"><div class="item ours">'
                     f'{picture(garment.files[0], garment.name)}<p><b>Bizniki</b></p></div>')
        for item in found:
            text = " ".join(item.post.text.split())
            shop = item.post.source.competitor.name
            parts.append(
                f'<div class="item">{picture(item.file, shop)}<p><b>{html.escape(shop)}</b>, o\'xshashlik {item.score * 100:.0f}</p>'
                f'<p>{html.escape(text[:160]) or "matnsiz post"}</p>'
                f'<p><a href="{html.escape(item.post.url)}" target="_blank" rel="noreferrer">Asl post</a></p>'
                '<button class="same" aria-pressed="false">Bir xil</button></div>')
        parts.append('</div><p><button class="none" aria-pressed="false">Hech biri emas</button></p></section>')
    return "".join(parts) + _SCRIPT


async def photo_trial(service: Any, embed: Embed, folder: Path, channels: list[str], *, days: int = 14,
                      photos: int = 300, say: Callable[[str], None] = print) -> Optional[Path]:
    """Read the named public channels, compare their photos with ours and write a page for a person to judge."""
    from .service import AddError

    garments, refused = read_garments(folder, service.images)
    for line in refused:
        say(f"O'tkazib yuborildi: {line}")
    if not garments:
        say(f"Bu papkada rasm topilmadi: {folder}")
        return None
    say(f"Bizning kiyimlar: {len(garments)} ta")
    for link in channels:
        try:
            source, added = await service.add_channel(link, "", days=days)
            say(f"@{source.handle}: {added} ta yangi post")
        except AddError as exc:
            say(f"{link}: {exc}")
    say("Rasmlar yuklanmoqda, bir necha daqiqa kuting...")
    await service.fetch_images(photos)
    with service.db.session() as session:
        found = ready_photos(session)
        if not found:
            say("Kanallardan rasm olinmadi.")
            return None
        say(f"Kanallardagi rasmlar: {len(found)} ta. Solishtirilmoqda...")
        files = [file for garment in garments for file in garment.files] + [photo.file for photo in found]
        vectors = embed_files(embed, service.images, files,
                              lambda done: say(f"  {done} ta rasm tayyor") if done % 50 == 0 else None)
        results = [(garment, most_similar(garment, found, vectors)) for garment in garments]
        page = trial_page(results, service.images)
    target = service.settings.data_dir / "natija.html"
    target.write_text(page, encoding="utf-8")
    return target
