# -*- coding: utf-8 -*-
"""Alternative X fetch backends that plug into the ``XFetchBackend`` seam.

Each module here implements the structural Protocol defined in
``agent_reach.x_fetch`` (``fetch_handle`` / ``fetch_article_text`` / ``preflight``)
and returns the project's own ``AccountResult`` / ``Post`` domain objects — never
upstream-shaped data. Backends register themselves with ``x_fetch._BACKENDS`` and
are selected via the ``x_backend`` config key.

Backends in this package may require optional dependencies (e.g. ``twscrape`` via
the ``native-x`` extra); they are imported lazily so the default install stays a
pure glue layer.
"""
