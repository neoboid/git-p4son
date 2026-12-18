"""The base a change starts from, as -b gives it or the backend finds it."""

from .git import branch_name
from .jobs import Result, job, ok, workspace


@job('Resolving base')
def resolve_base(given: str | None, implicit: bool) -> Result[tuple[str, str | None]]:
    """The base as the backend resolves it, jj to a commit and git a branch to its full ref, and as given, which new
    records and update checks for; an implicit base is the backend's, below the change, and checked here."""
    backend = workspace().backend
    note = ''
    if given is None and implicit:
        given = backend.implicit_base()
        note = f' (nearest {backend.words.branch} below)'
    base: str = backend.resolve_base(given)
    # update checks the base it takes from the alias's record, once it has read it.
    if implicit:
        assert given is not None
        backend.check_base(base, given)
    resolved = branch_name(base)
    shown = resolved if given in (None, resolved) else f'{given} -> {resolved}'
    return ok(f'{shown}{note}', (base, given), base=base, given=given)
