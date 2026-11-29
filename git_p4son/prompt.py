"""Questions asked on the terminal, answered by typing an option, its first letter or its number."""


def _ask(prompt: str, options: list[str], default: str | None,
         shorthands: dict[str, str] | None = None) -> str | None:
    """Ask until the response is an option or its shorthand, by default its first letter; empty picks default.

    Returns None on EOF."""
    if shorthands is None:
        shorthands = {option[0]: option for option in options}
        if len(shorthands) != len(options):
            raise ValueError(f'options need distinct first letters: {options}')
    keys = list(shorthands)
    while True:
        try:
            response = input(prompt).strip().lower()
        except EOFError:
            print()
            return None

        if not response and default is not None:
            return default
        if response in shorthands:
            return shorthands[response]
        if response in options:
            return response
        print('Please enter ' + ', '.join(keys[:-1]) + f' or {keys[-1]}')


def _shorthand(option: str, default: str | None) -> str:
    """The option's letter, capitalized when it is the default."""
    return option[0].upper() if option == default else option[0]


def prompt_choice(question: str, options: list[str],
                  default: str | None = None) -> str | None:
    """Ask for one of options, listed inline, by name or first letter; empty picks default; None on EOF."""
    rendered = ' / '.join(f'[{_shorthand(option, default)}]{option[1:]}'
                          for option in options)
    return _ask(f'{question} {rendered}: ', options, default)


def prompt_menu(question: str, options: list[tuple[str, str]],
                default: str | None = None) -> str | None:
    """Like prompt_choice, but lists each (option, description) on its own line."""
    names = [name for name, _ in options]
    width = max(len(name) for name in names)
    print(question)
    for name, description in options:
        print(f'  [{name[0]}]{name[1:]:<{width + 1}}{description}'.rstrip())
    letters = '/'.join(_shorthand(name, default) for name in names)
    return _ask(f'Choice [{letters}]: ', names, default)


def prompt_numbered(question: str, options: list[str]) -> str | None:
    """Like prompt_menu, but numbers the options, for names that may share a first letter."""
    print(question)
    for number, option in enumerate(options, 1):
        print(f'  [{number}] {option}')
    numbers = {str(number): option for number, option in enumerate(options, 1)}
    return _ask(f'Choice [1-{len(options)}]: ', options, None, numbers)
