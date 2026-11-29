"""The event stream: every piece of output as a typed event in a tree of jobs, sent to each sink in order."""

import contextvars
import itertools
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

Shape = Literal['leaf', 'composite']


@dataclass(frozen=True)
class Event:
    """One thing that happened: kind, the job it belongs to (its own id for job_start/job_end), and its payload."""
    kind: str
    job: int
    parent: int | None
    depth: int
    quiet: bool
    time: float
    data: dict[str, Any] = field(default_factory=dict)


class Sink(Protocol):
    def handle(self, event: Event) -> None: ...


@dataclass(eq=False)
class Node:
    """A job in the tree; legacy nodes are the steps log.heading opens for code not yet written as jobs."""
    id: int
    parent: 'Node | None'
    title: str
    depth: int
    legacy: bool
    root: bool = False
    shape: Shape | None = None
    open_legacy: 'Node | None' = None

    @property
    def chain(self) -> list['Node']:
        """The jobs from below the root down to this one, leaving out legacy steps."""
        node: Node | None = self
        nodes = []
        while node is not None and node.depth >= 0 and not node.root:
            if not node.legacy:
                nodes.append(node)
            node = node.parent
        return nodes[::-1]


class JobShapeError(AssertionError):
    """A job broke a rule of the tree, which strict mode refuses: it both ran a command and started a job, or raised
    a new error for a failure a job it started reported."""


# The job running in this context; None outside any job, where the tree's top node stands in.
current: contextvars.ContextVar[Node | None] = contextvars.ContextVar(
    'git_p4son_job', default=None)


class Tree:
    """Keeps the tree of jobs and sends each event, stamped with its place in the tree, to every sink."""

    def __init__(self, sinks: list[Sink]) -> None:
        self.sinks = sinks
        # A run records a broken rule; the tests set strict, to raise it.
        self.strict = False
        self._lock = threading.RLock()
        self._ids = itertools.count(1)
        self._start = time.monotonic()
        self._top = Node(0, None, '', -1, legacy=False)

    def _here(self) -> Node:
        return current.get() or self._top

    def _target(self) -> Node:
        """The node an event lands in: the open legacy step of the current job, else the job itself."""
        here = self._here()
        return here.open_legacy or here

    def _send(self, kind: str, node: Node, quiet: bool, **data: Any) -> None:
        event = Event(kind, node.id, node.parent.id if node.parent else None, node.depth, quiet,
                      round(time.monotonic() - self._start, 4), data)
        with self._lock:
            for sink in self.sinks:
                sink.handle(event)

    def _shape(self, node: Node, shape: Shape, quiet: bool) -> None:
        """Record what node does, refusing in strict mode, or reporting, a job that both runs commands and jobs."""
        if node is self._top or node.legacy:
            return
        if node.shape is None:
            node.shape = shape
        elif node.shape != shape:
            self.violation(node, f'Job "{node.title}" is a {node.shape} and also '
                           f'{"runs a command" if shape == "leaf" else "starts a job"}', quiet)

    def violation(self, node: Node, message: str, quiet: bool) -> None:
        """Refuse, in strict mode, or report a job that broke a rule of the tree."""
        if self.strict:
            raise JobShapeError(message)
        self._send('violation', node, quiet, text=message)

    def depth(self) -> int:
        """The depth of the open step, where the next event goes."""
        return self._target().depth

    def emit(self, kind: str, quiet: bool, **data: Any) -> None:
        """Send an event to the open step; a command marks the job that runs it as a leaf."""
        target = self._target()
        if kind == 'command':
            self._shape(target, 'leaf', quiet)
        self._send(kind, target, quiet, **data)

    def annotate(self, kind: str, quiet: bool, **data: Any) -> None:
        """Send an event about the current job itself, such as its context, past any legacy step open in it."""
        self._send(kind, self._here(), quiet, **data)

    def start_job(self, title: str, quiet: bool, legacy: bool = False, root: bool = False) -> Node:
        """Open a job under the current one, closing the legacy step open there first; root marks the command's own
        job, which a frontend may show as the run rather than a step."""
        parent = self._here()
        self._close_legacy(parent, quiet)
        self._shape(parent, 'composite', quiet)
        node = Node(next(self._ids), parent if parent is not self._top else None,
                    title, parent.depth + 1, legacy, root)
        self._send('job_start', node, quiet, title=title,
                   legacy=legacy, **({'root': True} if root else {}))
        if legacy:
            parent.open_legacy = node
        return node

    def end_job(self, node: Node, status: str | None, message: str, quiet: bool, **data: Any) -> None:
        """Close a job with its result, after the legacy step still open in it."""
        self._close_legacy(node, quiet)
        self._send('job_end', node, quiet, status=status,
                   message=message, **data)

    def heading(self, title: str, quiet: bool) -> None:
        """Open a legacy step, as log.heading does for code not yet written as jobs."""
        self.start_job(title, quiet, legacy=True)

    def _close_legacy(self, node: Node, quiet: bool) -> None:
        if node.open_legacy is not None:
            legacy, node.open_legacy = node.open_legacy, None
            self._send('job_end', legacy, quiet, status=None, message='')

    def finish(self) -> None:
        """Close the legacy step open at the top, at the end of the run."""
        self._close_legacy(self._top, False)
