"""Jobs: a step of a command that holds its own logic, with a title and a result, and may start jobs of its own.

A job is anything callable that returns a Result, run by run_job: a function made one with @job, a Job class, or a
lambda given to run_job.

A job either runs commands (a leaf) or starts jobs (a composite); strict mode, which the tests run in, refuses one
that does both. Jobs find the workspace they run against with workspace(), which in_workspace sets for a subtree.
A job asks a question with ask(), which the answers given_answers holds answer, or else the question's default under
taking_defaults, or else the frontend."""

import contextlib
import contextvars
import functools
import inspect
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Generic, Literal, ParamSpec, TypeVar, overload

from . import events
from .common import CommandError, RunError
from .log import log
from .questions import Question
from .report import Item

if TYPE_CHECKING:
    from .backend import Backend

T = TypeVar('T')
T_co = TypeVar('T_co', covariant=True)
P = ParamSpec('P')
Status = Literal['ok', 'warn']


@dataclass(frozen=True)
class Result(Generic[T_co]):
    """How a job ended: its status line, the value it hands its caller, and data for the frontends that read it.

    report items are shown where the job ends, before its status line, and in the run's report; report() shows one at
    once."""
    status: Status
    message: str
    value: T_co
    data: dict[str, Any] = field(default_factory=dict)
    report: Sequence[Item] = ()


@overload
def ok(message: str, value: None = None, *, report: Sequence[Item] = (),
       **data: Any) -> Result[None]: ...


@overload
def ok(message: str, value: T, *, report: Sequence[Item] = (),
       **data: Any) -> Result[T]: ...


def ok(message: str, value: Any = None, *, report: Sequence[Item] = (),
       **data: Any) -> Result[Any]:
    """An [ok] result."""
    return Result('ok', message, value, data, report)


@overload
def warn(message: str, value: None = None, *, report: Sequence[Item] = (),
         **data: Any) -> Result[None]: ...


@overload
def warn(message: str, value: T, *, report: Sequence[Item] = (),
         **data: Any) -> Result[T]: ...


def warn(message: str, value: Any = None, *, report: Sequence[Item] = (),
         **data: Any) -> Result[Any]:
    """A [warn] result."""
    return Result('warn', message, value, data, report)


def show(item: Item) -> None:
    """Show item at once, under the running job."""
    log.tree.emit('item', log.quiet_mode, item=item.data(), report=False)


def report(item: Item) -> None:
    """Show item at once, under the running job, and again in the run's report under the job's title."""
    log.tree.emit('item', log.quiet_mode, item=item.data(), report=True)


E = TypeVar('E', bound=BaseException)


def attach(error: E, *items: Item) -> E:
    """Add items to the report of error, under the job running now: the one raising it, as in
    raise attach(CommandError(...), Files(...)), or one it passes through, which then raises it again."""
    here = events.current.get()
    attached: list[tuple[int, dict[str, Any]]
                   ] = getattr(error, '_p4son_items', [])
    _set(error, '_p4son_items', [
         *attached, *((here.id if here else 0, item.data()) for item in items)])
    return error


def run_job(title: str, body: Callable[[], Result[T]], *, root: bool = False) -> T:
    """Run body as a job under the current one, returning the value of its result; root marks the command's own job.

    An exception is a failure of the job it is raised in, which reports it; each job it passes through ends as failed
    without, and adds to it with add_note, not a new error, as strict mode refuses one raised from it."""
    tree = log.tree
    node = tree.start_job(title, log.quiet_mode, root=root)
    token = events.current.set(node)
    try:
        result = body()
    except BaseException as error:
        events.current.reset(token)
        origin = _origin(error)
        if origin is None:
            if _origin(error.__cause__) is not None:
                tree.violation(node, f'Job "{title}" raised a new error for a failure a job it started reported; '
                               'add a note to it instead', log.quiet_mode)
            _mark(error, node)
            data: dict[str, Any] = {'origin': True,
                                    'error_type': type(error).__name__}
            mine = [item for owner, item in getattr(
                error, '_p4son_items', []) if owner == node.id]
            if mine:
                data['items'] = mine
        else:
            data = {'origin': False, 'failed_in': origin}
        if root:
            # The run's report of the failure, which cli.main then leaves.
            data['failure'] = failure_report(error)
            _set(error, '_p4son_reported', True)
        tree.end_job(node, 'error', str(error)
                     if origin is None else '', log.quiet_mode, **data)
        raise
    events.current.reset(token)
    items = {'report': [item.data() for item in result.report]
             } if result.report else {}
    tree.end_job(node, result.status, result.message,
                 log.quiet_mode, **result.data, **items)
    return result.value


def _origin(error: BaseException | None) -> int | None:
    """The id of the job error was raised in, None for an error no job has seen."""
    return getattr(error, '_p4son_failed_in', None)


def _mark(error: BaseException, node: events.Node) -> None:
    _set(error, '_p4son_failed_in', node.id)
    _set(error, '_p4son_stack', [(job.id, job.title) for job in node.chain])


def _set(error: BaseException, name: str, value: Any) -> None:
    try:
        setattr(error, name, value)
    except AttributeError:
        pass


def failure_report(error: BaseException) -> dict[str, Any]:
    """What the run reports of a failure: the job stack, outermost first, down to the job it was raised in, each with
    the items it attached, the error, the notes the jobs it passed through added, such as how to resume, and items
    attached outside the stack."""
    if isinstance(error, KeyboardInterrupt):
        lines = ['Operation cancelled by user']
    elif isinstance(error, RunError):
        lines = [*error.stderr,
                 f'Process failed with return code {error.returncode}']
    else:
        lines = str(error).splitlines() or [type(error).__name__]
    attached: list[tuple[int, dict[str, Any]]
                   ] = getattr(error, '_p4son_items', [])
    stack: list[tuple[int, str]] = getattr(error, '_p4son_stack', [])
    on_stack = {job for job, _ in stack}
    return {'stack': [{'job': job, 'title': title, 'items': [item for owner, item in attached if owner == job]}
                      for job, title in stack],
            'items': [item for owner, item in attached if owner not in on_stack],
            'error': lines, 'advice': getattr(error, '__notes__', [])}


def reported(error: BaseException) -> bool:
    """Whether the root job reported error, which then needs no more."""
    return bool(getattr(error, '_p4son_reported', False))


def job(title: str) -> Callable[[Callable[P, Result[T]]], Callable[P, T]]:
    """Make a function a job: calling it runs it under the current job and returns its result's value.

    title is a format string of the function's arguments, such as 'Checking CL {changelist}' or '{self.title}'."""
    def decorate(body: Callable[P, Result[T]]) -> Callable[P, T]:
        signature = inspect.signature(body)

        @functools.wraps(body)
        def run(*args: P.args, **kwargs: P.kwargs) -> T:
            bound = signature.bind(*args, **kwargs)
            bound.apply_defaults()
            return run_job(title.format(**bound.arguments), lambda: body(*args, **kwargs))
        return run
    return decorate


class Job(Generic[T]):
    """A job as a class, typically a dataclass of its options: calling it runs run() under the current job and returns
    its result's value."""

    if TYPE_CHECKING:
        # A field, class attribute or property; at run time a property here would be a dataclass field's default.
        @property
        def title(self) -> str: ...

    def run(self) -> Result[T]:
        raise NotImplementedError

    def __call__(self) -> T:
        return run_job(self.title, self.run)


@dataclass(frozen=True)
class Workspace:
    """What a command's jobs run against: the workspace's folder and the backend open on it."""
    dir: str
    backend: 'Backend'


_workspace: contextvars.ContextVar[Workspace | None] = contextvars.ContextVar(
    'git_p4son_workspace', default=None)


def workspace() -> Workspace:
    """The workspace the current job runs against.

    Raises RuntimeError outside in_workspace."""
    found = _workspace.get()
    if found is None:
        raise RuntimeError('No workspace: run the job in in_workspace')
    return found


@contextlib.contextmanager
def in_workspace(found: Workspace) -> Iterator[Workspace]:
    """Run the block's jobs against found, which the current job records for the log."""
    log.tree.emit('workspace', log.quiet_mode, dir=found.dir,
                  backend=type(found.backend).__name__)
    token = _workspace.set(found)
    try:
        yield found
    finally:
        _workspace.reset(token)


_given: contextvars.ContextVar[dict[str, str]] = contextvars.ContextVar(
    'git_p4son_answers', default={})


@contextlib.contextmanager
def given_answers(answers: dict[str, str]) -> Iterator[None]:
    """Answer the block's questions from answers, by question key, before asking the frontend."""
    token = _given.set({**_given.get(), **answers})
    try:
        yield
    finally:
        _given.reset(token)


_defaults: contextvars.ContextVar[bool] = contextvars.ContextVar(
    'git_p4son_defaults', default=False)


@contextlib.contextmanager
def taking_defaults(on: bool = True) -> Iterator[None]:
    """Answer the block's questions not answered up front with their defaults, without asking the frontend."""
    token = _defaults.set(on)
    try:
        yield
    finally:
        _defaults.reset(token)


def answer_given(key: str) -> bool:
    """Whether the question key names is answered up front."""
    return key in _given.get()


def asks_frontend(key: str) -> bool:
    """Whether ask() would ask the frontend the question key names, as neither an answer given nor its default does."""
    return not answer_given(key) and not _defaults.get()


def ask(question: Question) -> str | None:
    """The option chosen for question: the answer given for its key, else its default when taking defaults, else the
    frontend's; None when none answers it, as at the end of input, or for a frontend that cannot ask.

    Raises CommandError for a given answer that is not one of the options."""
    log.tree.emit('question', log.quiet_mode, **question.data())
    given = _given.get().get(question.key)
    if given is not None:
        answer = question.match(given)
        if answer is None:
            raise CommandError(f'{question.key}={given} is not an answer to "{question.text}". Answer one of: '
                               f'{", ".join(question.options)}')
        source = 'given'
    elif not asks_frontend(question.key):
        answer = question.default
        source = 'default' if answer is not None else 'none'
    else:
        answer = log.answer(question)
        source = 'frontend' if answer is not None else 'none'
    log.tree.emit('answer', log.quiet_mode, key=question.key,
                  text=question.text, answer=answer, source=source)
    return answer
