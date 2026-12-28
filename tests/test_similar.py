"""Finding a garment by its photo. The model itself is replaced by a tiny colour vector."""

from __future__ import annotations

import hashlib

import numpy as np
import pytest
from PIL import Image
from sqlalchemy import func, select

from analyst.db import Source
from analyst.similar import SIDE, ModelError, ensure_model, photo_trial, prepare, trial_settings

from .conftest import channel, msg
from .test_images import drawing, encoded


def colours(image: Image.Image) -> np.ndarray:
    vector = np.asarray(image.convert("RGB").resize((4, 4)), dtype=np.float64).reshape(-1) - 127
    return vector / np.linalg.norm(vector)


def test_the_input_of_the_model():
    data = prepare(Image.new("RGB", (50, 90), (255, 0, 0)))
    assert data.shape == (1, 3, SIDE, SIDE) and data.dtype == np.float32
    assert (data[0, 0].min(), data[0, 1].max()) == (1, -1)


def test_only_the_expected_model_file_is_accepted(world, tmp_path):
    source = tmp_path / "model.bin"
    source.write_bytes(b"model")
    with pytest.raises(ModelError, match="checksum"):
        ensure_model(world.settings, source.as_uri(), "0" * 64)
    folder = world.settings.data_dir / "models"
    assert list(folder.iterdir()) == []
    target = ensure_model(world.settings, source.as_uri(), hashlib.sha256(b"model").hexdigest())
    assert target.read_bytes() == b"model" and ensure_model(world.settings, "http://unused.invalid") == target
    target.unlink()
    with pytest.raises(ModelError, match="not downloaded"):
        ensure_model(world.settings, (tmp_path / "none").as_uri())


def test_a_trial_never_touches_the_real_data(world):
    trial = trial_settings(world.settings, 7)
    assert trial.data_dir == world.settings.data_dir / "trial" and trial.image_days == 7
    assert trial.database_url != world.settings.database_url and "trial.db" in trial.database_url


@pytest.fixture
def garments(tmp_path):
    folder = tmp_path / "kiyimlar"
    (folder / "Gulli ko'ylak").mkdir(parents=True)
    (folder / "Gulli ko'ylak" / "1.jpg").write_bytes(encoded(drawing(1)))
    (folder / "Gulli ko'ylak" / "broken.jpg").write_bytes(b"not a picture")
    (folder / "Kofta.png").write_bytes(encoded(drawing(2), "PNG"))
    return folder


async def test_the_same_garment_comes_first(world, garments):
    world.telegram.add(channel(cid=5, username="lola_moda"), [
        msg(1, "<script>alert(1)</script> 280 000", photo=1),
        msg(2, "Boshqa kiyim", photo=1), msg(3, "<script>alert(2)</script> Yana o'sha rasm", photo=1)])
    world.telegram.photos = {1: encoded(drawing(1).resize((500, 375)), quality=60), 2: encoded(drawing(9)),
                             3: encoded(drawing(1).resize((400, 300)), quality=50)}
    lines: list[str] = []
    page = await photo_trial(world.service, colours, garments, ["@lola_moda", "@yoq_kanal"], say=lines.append)
    text = page.read_text(encoding="utf-8")
    first = text.split("<section>")[1]
    assert first.count('class="same"') == 2  # the reposted picture is shown once
    assert first.index("Boshqa kiyim") > max(first.find("280 000"), first.find("Yana o"))
    assert "<script>alert" not in text and "&lt;script&gt;alert" in text
    assert any("broken.jpg" in line for line in lines) and any("@yoq_kanal" in line for line in lines)
    assert not world.llm.calls
    for path in text.split('src="')[1:]:
        assert (page.parent / path.split('"')[0]).exists()
    with world.db.session() as session:
        assert session.scalar(select(func.count()).select_from(Source)) == 1


async def test_an_empty_folder_reads_no_channel(world, tmp_path):
    assert await photo_trial(world.service, colours, tmp_path / "none", ["@lola_moda"], say=lambda line: None) is None
    assert world.telegram.resolved == []
