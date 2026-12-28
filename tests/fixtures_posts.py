"""Realistic channel posts in Uzbek (Latin, Cyrillic) and Russian: text, name, expected price, currency, from."""

POSTS = [
    ("🔥 Samsung Galaxy A55 128GB\nNarxi: 1 200 000 so'm\n📞 +998 90 123 45 67", "Samsung Galaxy A55 128GB", 1_200_000, "UZS", False),
    ("Artel kir yuvish mashinasi 7 kg, narxi atigi 1.2 mln!", "Artel kir yuvish mashinasi 7 kg", 1_200_000, "UZS", False),
    ("Смартфон Redmi Note 13\nЦена: 990 000 сум", "Redmi Note 13", 990_000, "UZS", False),
    ("Самсунг Галакси А35 — 12 000 000 UZS", "Самсунг Галакси А35", 12_000_000, "UZS", False),
    ("AirPods Pro 2 $120 only today", "AirPods Pro 2", 120, "USD", False),
    ("Наушники JBL Tune 120$ в наличии", "Наушники JBL Tune", 120, "USD", False),
    ("Платья от 450 000 сум, новая коллекция", "Платья", 450_000, "UZS", True),
    ("Кўйлаклар 350 минг сўмдан бошлаб", "Кўйлаклар", 350_000, "UZS", True),
    ("Krossovka Nike — 450 000 so‘mdan boshlab", "Krossovka Nike", 450_000, "UZS", True),
    ("Кир совуни 25 тыс. сум", "Кир совуни", 25_000, "UZS", False),
    ("Muzlatgich Artel HD 345: 1 mln 200 ming so'm", "Muzlatgich Artel HD 345", 1_200_000, "UZS", False),
]
