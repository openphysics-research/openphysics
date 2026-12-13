"""LaTeX capability package.

Public surface unchanged from the prior single-file layout
(``openphysics.capabilities.latex.*``), split into:

- :mod:`version`           — engine detection + the compile/scaffold surface.
- :mod:`log_check`         — parser for pdflatex / xelatex / lualatex logs.

The equation-number probe itself lives in
:mod:`openphysics.capabilities.literature.latex` (it compiles a paper's source
tree); this package owns the compile/log surface.
"""

from .log_check import is_clean, parse_log
from .version import (
    LatexCapability,
    LatexConfig,
    _SUPPORTED_LATEX_ENGINES,
)


__all__ = [
    "LatexCapability",
    "LatexConfig",
    "_SUPPORTED_LATEX_ENGINES",
    "is_clean",
    "parse_log",
]
