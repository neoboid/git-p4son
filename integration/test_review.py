"""Scenarios for review tools: Swarm, and a configured tool's command run after each shelve, as by review."""

import json

from integration.harness import Workspace

DEPOT = '//depot/proj'
MAIN = {'src/main.c': 'int main() { return 3; }\n'}
HELPER = {'src/helper.c': 'int helper() { return 4; }\n'}


def _start(workspace: Workspace, exit_code: int = 0, ask: bool = False) -> None:
    """Start at deletes, configure the review tool rec, a recorder given each $(name) the README lists and one
    environment variable, and commit an edit of main.c."""
    workspace.start_at(workspace.changes['deletes'])
    workspace.env['REVIEW_TOKEN'] = 'a token'
    command = [*workspace.recorder('rec', exit_code, ask), '$(changelist)', '$(workspace)', '$(user)', '$(p4port)',
               '$(REVIEW_TOKEN)']
    workspace.write_config(f'[review-tool.rec]\ncommand = {json.dumps(command)}\n'
                           'new = ["create"]\nupdate = ["update"]\n')
    workspace.commit('Make main return 3', write=MAIN)


def _runs(workspace: Workspace) -> list[list[str]]:
    return [run['argv'] for run in workspace.recorded('rec')]


def _argv(workspace: Workspace, change: int, action: str) -> list[str]:
    env = workspace.env
    return [str(change), env['P4CLIENT'], env['P4USER'], env['P4PORT'], 'a token', action]


def test_new_review_runs_the_tool_to_create_the_review_and_update_shelve_to_update_it(workspace: Workspace) -> None:
    _start(workspace)

    workspace.p4son('new', '--review-tool', 'rec',
                    '-m', 'Rework main', 'feature')

    [change] = workspace.pending()
    assert workspace.shelved(change) == [f'{DEPOT}/src/main.c']
    assert '#review' not in workspace.description(change)
    [created] = workspace.recorded('rec')
    assert created['argv'] == _argv(workspace, change, 'create')
    assert created['cwd'] == str(workspace.dir)

    workspace.commit('Add a helper', write=HELPER)
    workspace.p4son('update', '--shelve', 'feature')

    assert workspace.shelved(change) == [
        f'{DEPOT}/src/helper.c', f'{DEPOT}/src/main.c']
    assert _runs(workspace) == [_argv(
        workspace, change, 'create'), _argv(workspace, change, 'update')]


def test_new_review_goes_to_swarm_with_a_review_keyword_and_stays_when_the_default_changes(
        workspace: Workspace) -> None:
    _start(workspace)

    workspace.p4son('new', '--review', '-m', 'Rework main', 'feature')

    [change] = workspace.pending()
    assert '#review' in workspace.description(change)
    assert workspace.shelved(change) == [f'{DEPOT}/src/main.c']
    assert _runs(workspace) == []

    # The alias records Swarm by name, so a default set later doesn't move the review to another tool.
    workspace.p4son('review-tool', 'default', 'rec')
    workspace.commit('Add a helper', write=HELPER)
    workspace.p4son('update', '--shelve', 'feature')

    assert workspace.shelved(change) == [
        f'{DEPOT}/src/helper.c', f'{DEPOT}/src/main.c']
    assert _runs(workspace) == []


def test_new_review_runs_the_default_tool_in_place_of_swarm(workspace: Workspace) -> None:
    _start(workspace)
    workspace.p4son('review-tool', 'default', 'rec')

    workspace.p4son('new', '--review', '-m', 'Rework main', 'feature')

    [change] = workspace.pending()
    assert '#review' not in workspace.description(change)
    assert _runs(workspace) == [_argv(workspace, change, 'create')]


def test_review_shelves_each_commit_and_runs_the_tool_after_each_shelve(workspace: Workspace) -> None:
    _start(workspace)
    workspace.p4son('review-tool', 'default', 'rec')
    workspace.commit('Add a helper', write=HELPER)

    workspace.p4son('review', '-m', 'Rework main', 'feature')

    [change] = workspace.pending()
    assert workspace.opened(change) == {
        f'{DEPOT}/src/helper.c': 'add', f'{DEPOT}/src/main.c': 'edit'}
    assert workspace.shelved(change) == [
        f'{DEPOT}/src/helper.c', f'{DEPOT}/src/main.c']
    assert _runs(workspace) == [_argv(
        workspace, change, 'create'), _argv(workspace, change, 'update')]


def test_a_failing_tool_fails_new_and_update_shelve_creates_the_review_once_it_works(workspace: Workspace) -> None:
    _start(workspace, exit_code=1)

    failed = workspace.p4son('new', '--review-tool',
                             'rec', '-m', 'Rework main', 'feature', check=False)

    assert failed.failure is not None
    assert failed.failure['stack'][-1]['title'] == 'Running review tool rec'
    [change] = workspace.pending()
    assert workspace.shelved(change) == [f'{DEPOT}/src/main.c']
    assert _runs(workspace) == [_argv(workspace, change, 'create')]

    workspace.recorder('rec')
    workspace.p4son('update', '--shelve', 'feature')

    assert _runs(workspace) == [_argv(workspace, change, 'create')] * 2


def test_a_tool_that_asks_reads_the_terminal_but_gets_no_input_with_json_output(workspace: Workspace) -> None:
    _start(workspace, ask=True)

    workspace.p4son('new', '--review-tool', 'rec', '-m',
                    'Rework main', 'feature', input='me\n')
    workspace.commit('Add a helper', write=HELPER)
    shown = workspace.p4son('--output', 'json', 'update',
                            '--shelve', 'feature', input='me\n')

    assert [run['answer'] for run in workspace.recorded('rec')] == [
        'me', 'end of input']
    events = [json.loads(line) for line in shown.stdout.splitlines()]
    [change] = workspace.pending()
    # The question, unanswered, has no line end of its own.
    assert [event['line'] for event in events if event['kind'] == 'output'] == [
        f'Reviewer? recorded {" ".join(_argv(workspace, change, "update"))}']
