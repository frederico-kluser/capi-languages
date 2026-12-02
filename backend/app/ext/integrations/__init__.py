"""External integrations of the extension (ROADMAP §3.2, §6.3).

Each integration owns one subpackage and is mounted by its own task:
``anki/`` (T7.3), ``episode/`` (T7.4) and ``dossier/`` (T7.5).  This module only
marks the namespace: it holds no logic, so the subpackages never import each
other and a merge never conflicts here.
"""

from __future__ import annotations

__all__: list[str] = []
