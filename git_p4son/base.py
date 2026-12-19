"""The base a change starts from, as -b gives it or the backend finds it."""

from typing import Literal

from .git import branch_name
from .jobs import Result, job, ok, workspace


@job('Resolving base')
def resolve_base(given: str | None, default: Literal['nearest', 'parent'],
                 check: bool) -> Result[tuple[str, str | None]]:
    """The base as the backend resolves it, jj to a commit and git a branch to its full ref, and as given, which new
    records; without one, default's: the nearest base below the change, always checked, or the change's parent. The
    check, as check asks for a given base: below the change, and on the sync branch or above it."""
    backend = workspace().backend
    note = ''
    if given is None and default == 'nearest':
        given, check = backend.implicit_base(), True
        note = f' (nearest {backend.words.branch} below)'
    base: str = backend.resolve_base(given)
    if check:
        assert given is not None
        backend.check_base(base, given)
    resolved = branch_name(base)
    shown = resolved if given in (None, resolved) else f'{given} -> {resolved}'
    return ok(f'{shown}{note}', (base, given), base=base, given=given)
