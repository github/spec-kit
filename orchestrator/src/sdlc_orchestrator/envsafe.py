"""The process environment every subprocess gets, with per-environment secrets removed.

Secrets for a deployment environment may be supplied as ``SDLC_<ENV>_<NAME>``
(see ``delivery.secrets``). Only commands run *for that environment* may see
them, under their plain names. Agents, validators, quality checks, builds and
Spec Kit itself get this scrubbed copy instead of ``os.environ``.
"""

from __future__ import annotations

import os
import re
from typing import Mapping

from .registry import ENVIRONMENTS

SCOPED = re.compile(r"^SDLC_(%s)_" % "|".join(e.upper() for e in ENVIRONMENTS))


def safe_environ(extra: Mapping[str, str] | None = None) -> dict[str, str]:
    base = {k: v for k, v in os.environ.items() if not SCOPED.match(k.upper())}
    return {**base, **(extra or {})}
