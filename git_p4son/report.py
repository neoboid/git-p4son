"""Report items: what a job tells about what it did, or about how it failed, as data of a shape the frontends draw.

A job decides what its data means and which shape fits it; a frontend knows only the shapes."""

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Fact:
    """One labelled value, such as Synced: 804 files."""
    label: str
    value: str

    def data(self) -> dict[str, Any]:
        return {'shape': 'fact', 'label': self.label, 'value': self.value}


@dataclass(frozen=True)
class Items:
    """A labelled list of lines."""
    label: str
    entries: list[str]

    def data(self) -> dict[str, Any]:
        return {'shape': 'items', 'label': self.label, 'entries': self.entries}


@dataclass(frozen=True)
class Files:
    """A labelled list of files, each with its change: add, modify, delete, move or untracked."""
    label: str
    files: list[tuple[str, str]]

    def data(self) -> dict[str, Any]:
        return {'shape': 'files', 'label': self.label,
                'files': [{'path': path, 'change': change} for path, change in self.files]}


@dataclass(frozen=True)
class Table:
    """A labelled list of rows, drawn in aligned columns."""
    label: str
    rows: list[list[str]]

    def data(self) -> dict[str, Any]:
        return {'shape': 'table', 'label': self.label, 'rows': self.rows}


Item = Fact | Items | Files | Table
