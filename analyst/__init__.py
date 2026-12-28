"""AI market analyst: competitor monitoring (stage 1: public Telegram channels)."""

import os

# numpy reserves memory for every CPU core at import; nothing here needs more than one thread.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
