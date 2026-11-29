"""Questions a job asks, as data of a shape the frontends draw and answer: the terminal by typing, an agent or a test
by answers given up front under the question's key."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Question:
    """A choice among options, asked as text, with what it is about first.

    key names the question for an answer given up front. default is what an empty answer picks; descriptions, one per
    option, list the options on lines of their own, and numbered numbers them, for names that share a first letter."""
    key: str
    text: str
    options: tuple[str, ...]
    default: str | None = None
    descriptions: tuple[str, ...] = ()
    numbered: bool = False
    about: tuple[str, ...] = ()

    def data(self) -> dict[str, Any]:
        return {'key': self.key, 'text': self.text, 'options': list(self.options), 'default': self.default,
                'descriptions': list(self.descriptions), 'numbered': self.numbered, 'about': list(self.about)}

    def match(self, response: str) -> str | None:
        """The option response names, as typed at the prompt: the option, its first letter or its number."""
        response = response.strip()
        if not response:
            return self.default
        for number, option in enumerate(self.options, 1):
            if response.lower() == option.lower() or response == str(number) and self.numbered or \
                    not self.numbered and response.lower() == option[0].lower():
                return option
        return None


def yes_no(key: str, text: str, default: bool, about: tuple[str, ...] = ()) -> Question:
    """A yes or no question, where an empty answer picks default."""
    return Question(key, text, ('yes', 'no'), 'yes' if default else 'no', about=about)
