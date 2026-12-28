"""PNG charts for weekly and monthly reports (one light theme, one axis per chart)."""

from __future__ import annotations

import io
from collections import defaultdict
from datetime import datetime
from typing import Optional

import matplotlib

matplotlib.use("Agg")

import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.ticker import FuncFormatter, MaxNLocator  # noqa: E402
from sqlalchemy import select  # noqa: E402
from sqlalchemy.orm import Session, joinedload  # noqa: E402

from .config import Settings  # noqa: E402
from .db import Offer, OwnPrice, OwnProduct, ProductMatch  # noqa: E402
from .detect import representative  # noqa: E402
from .quality import differences, usable_offers  # noqa: E402
from .reports import active_sources, channel_stats, post_type_views  # noqa: E402

# Colour-blind-safe order. Blue is always "us"; competitors keep their colour by id.
OWN_COLOR = "#257de0"
COMPETITOR_COLORS = ("#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647")
INK, MUTED, GRID, AXIS = "#191919", "#666666", "#e7e7e7", "#c2c2c2"
MAX_PRODUCTS = 4
MAX_LINES = 4


def _style(ax) -> None:
    ax.spines[["top", "right", "left"]].set_visible(False)
    ax.spines["bottom"].set_color(AXIS)
    ax.tick_params(colors=MUTED, labelsize=9, length=0)
    ax.set_axisbelow(True)


def _png(fig) -> bytes:
    buffer = io.BytesIO()
    fig.savefig(buffer, format="png", dpi=150, facecolor="white", bbox_inches="tight")
    plt.close(fig)
    return buffer.getvalue()


def _thousands(value: float, _pos: object = None) -> str:
    return f"{value:,.0f}".replace(",", " ")


def _bars(ax, labels: list[str], values: list[float], colors: list[str], title: str) -> None:
    positions = range(len(labels))
    ax.barh(positions, values, color=colors, height=0.55)
    ax.set_yticks(positions, labels)
    ax.invert_yaxis()
    ax.xaxis.set_visible(False)
    ax.spines["bottom"].set_visible(False)
    ax.set_title(title, loc="left", fontsize=11, color=INK, pad=10)
    ax.margins(x=0.18)
    for position, value in zip(positions, values):
        ax.annotate(_thousands(value), (value, position), xytext=(5, 0), textcoords="offset points",
                    va="center", fontsize=9, color=INK)


def activity_chart(session: Session, start: datetime, end: datetime) -> Optional[bytes]:
    rows = [(source, channel_stats(session, source.id, start, end)) for source in active_sources(session)]
    if not any(stats.posts for _, stats in rows):
        return None
    labels = [(s.competitor.name + (" (biz)" if s.competitor.is_own else ""))[:28] for s, _ in rows]
    colors = [OWN_COLOR if s.competitor.is_own else COMPETITOR_COLORS[0] for s, _ in rows]
    fig, axes = plt.subplots(1, 2, figsize=(9, 1.6 + 0.45 * len(rows)), sharey=True)
    for ax in axes:
        _style(ax)
    _bars(axes[0], labels, [stats.posts for _, stats in rows], colors, "Postlar soni")
    _bars(axes[1], labels, [stats.average_views for _, stats in rows], colors, "O'rtacha ko'rishlar")
    axes[1].tick_params(labelleft=False)
    if axes[0].yaxis_inverted() is False:  # a shared axis is inverted twice
        axes[0].invert_yaxis()
    fig.tight_layout(w_pad=3)
    return _png(fig)


def post_type_chart(session: Session, start: datetime, end: datetime) -> Optional[bytes]:
    data = sorted(post_type_views(session, start, end).items(), key=lambda item: -item[1][1])
    if len(data) < 2:
        return None
    fig, ax = plt.subplots(figsize=(7, 1.4 + 0.45 * len(data)))
    _style(ax)
    _bars(ax, [f"{name} ({count} ta post)" for name, (count, _, _) in data], [row[1] for _, row in data],
          [COMPETITOR_COLORS[0]] * len(data), "Qaysi post turi ko'proq ko'rilmoqda (o'rtacha ko'rishlar)")
    return _png(fig)


def _price_lines(session: Session, own: OwnProduct, start: datetime, end: datetime):
    keys = session.scalars(select(ProductMatch.competitor_product_key).join(OwnProduct).where(
        OwnProduct.product_key == own.product_key, ProductMatch.confirmed.is_(True))).all()
    offers = session.scalars(
        select(Offer).where(usable_offers(), Offer.product_key.in_(keys), Offer.price.is_not(None),
                            Offer.currency == own.currency, Offer.observed_at < end)
        .options(joinedload(Offer.competitor)).order_by(Offer.observed_at, Offer.id)
    ).all()
    points: dict[int, dict[tuple, list[Offer]]] = defaultdict(lambda: defaultdict(list))
    names: dict[int, str] = {}
    for offer in offers:
        if not offer.competitor.is_own and not offer.price_from and not differences(own, offer):
            points[offer.competitor_id][(offer.observed_at, offer.post_id)].append(offer)
            names[offer.competitor_id] = offer.competitor.name
    lines = {}
    for competitor_id, observations in points.items():
        series = [(when, representative(group).price) for (when, _), group in observations.items()]
        lines[competitor_id] = (names[competitor_id], _clip(series, start, end))
    history = [(row.since, row.price) for row in session.scalars(
        select(OwnPrice).where(OwnPrice.own_product_id == own.id, OwnPrice.currency == own.currency,
                               OwnPrice.since < end).order_by(OwnPrice.since))]
    return _clip(history, start, end), lines


def _clip(series: list[tuple[datetime, float]], start: datetime, end: datetime) -> list[tuple[datetime, float]]:
    """A price holds until the next observation, so carry the last one into the period."""
    before = [point for point in series if point[0] < start]
    inside = [point for point in series if point[0] >= start]
    if before:
        inside.insert(0, (start, before[-1][1]))
    if inside:
        inside.append((end, inside[-1][1]))
    return inside


def price_chart(session: Session, settings: Settings, start: datetime, end: datetime) -> Optional[bytes]:
    products = session.scalars(
        select(OwnProduct).where(OwnProduct.archived.is_(False)).order_by(OwnProduct.id)
    ).all()
    charts = []
    for own in products:
        history, lines = _price_lines(session, own, start, end)
        if lines:
            charts.append((own, history, lines))
    # Products with the most price movement first.
    charts.sort(key=lambda c: -sum(len({p for _, p in series}) for _, series in c[2].values()))
    charts = charts[:MAX_PRODUCTS]
    if not charts:
        return None
    competitor_ids = sorted({cid for _, _, lines in charts for cid in lines})
    colors = {cid: COMPETITOR_COLORS[i] for i, cid in enumerate(competitor_ids[:MAX_LINES])}
    fig, axes = plt.subplots(len(charts), 1, figsize=(8, 2.7 * len(charts) + 0.5), squeeze=False, sharex=True)
    handles = {}
    for ax, (own, history, lines) in zip(axes[:, 0], charts):
        _style(ax)
        ax.grid(axis="y", color=GRID, linewidth=0.8)
        unit = {"UZS": "so'm", "USD": "$", "RUB": "₽"}[own.currency]
        ax.set_title(f"{own.name}, {unit}", loc="left", fontsize=11, color=INK, pad=8)
        ax.yaxis.set_major_formatter(FuncFormatter(_thousands))
        ax.yaxis.set_major_locator(MaxNLocator(4))
        drawn = [("Biz", history, OWN_COLOR)] if history else []
        drawn += [(name, series, colors[cid]) for cid, (name, series) in sorted(lines.items()) if cid in colors]
        for name, series, color in drawn:
            handles[name], = ax.step([p[0] for p in series], [p[1] for p in series], where="post",
                                     color=color, linewidth=2, label=name)
        ax.margins(y=0.2)
    bottom = axes[-1, 0]
    bottom.set_xlim(start, end)
    bottom.xaxis.set_major_locator(mdates.AutoDateLocator(maxticks=8, tz=settings.tz))
    bottom.xaxis.set_major_formatter(mdates.DateFormatter("%d.%m", tz=settings.tz))
    fig.legend(handles.values(), handles.keys(), loc="upper left", bbox_to_anchor=(0.06, 1.03),
               ncols=5, frameon=False, fontsize=9, labelcolor=MUTED)
    fig.tight_layout()
    return _png(fig)


def report_charts(session: Session, settings: Settings, kind: str, start: datetime, end: datetime) -> list[tuple[str, bytes]]:
    """(caption, PNG) pairs; charts without data are left out."""
    if kind == "daily":
        return []
    candidates = [
        ("Narxlar dinamikasi: biz va raqobatchilar", price_chart(session, settings, start, end)),
        ("Raqobatchilar faolligi", activity_chart(session, start, end)),
        ("Post turlari bo'yicha ko'rishlar", post_type_chart(session, start, end)),
    ]
    return [(caption, image) for caption, image in candidates if image]
