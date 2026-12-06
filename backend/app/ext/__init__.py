"""capi-languages extension package (ROADMAP §3.2).

Everything we add to the Capi Languages fork lives under ``app.ext`` so that upstream
merges stay cheap (ROADMAP §3.1, rule 1).  The package is mounted into the
FastAPI application by a single call to :func:`app.ext.api.mount_ext`.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
