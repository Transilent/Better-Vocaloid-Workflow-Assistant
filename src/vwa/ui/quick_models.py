"""Reusable typed QAbstractListModel and QSortFilterProxyModel primitives for Quick UI."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from PySide6.QtCore import Property, QAbstractListModel, QModelIndex, QObject, QSortFilterProxyModel, Qt, Signal, Slot


class TypedDictListModel(QAbstractListModel):
    """Incremental diff-updating list model backed by typed role mappings.

    Replaces full QVariantList property resets with minimal beginInsertRows /
    beginRemoveRows / dataChanged updates via `vwa.app.list_diff.compute_list_diff`.
    """

    _first = int(Qt.ItemDataRole.UserRole) + 1
    countChanged = Signal()

    def __init__(
        self,
        parent: QObject | None,
        roles: Iterable[tuple[str, str]],
        *,
        key_field: str | None = None,
        display_field: str = 'title',
    ) -> None:
        super().__init__(parent)
        self.roles: tuple[tuple[str, str], ...] = tuple(roles)
        self.rows: tuple[Mapping[str, Any], ...] = ()
        self._key_field = key_field or (self.roles[0][1] if self.roles else None)
        self._display_field = display_field
        self._role_by_name = {name: self._first + idx for idx, (name, _) in enumerate(self.roles)}

    @Property(int, notify=countChanged)
    def count(self) -> int:
        return len(self.rows)

    def role_id(self, name: str) -> int:
        return self._role_by_name.get(name, -1)

    def _row_key(self, row: Any) -> Any:
        if isinstance(row, Mapping):
            for candidate in (self._key_field, 'jobId', 'id', 'path', 'key', 'title'):
                if candidate and candidate in row and row[candidate] not in (None, ''):
                    return row[candidate]
        return None

    def replace_rows(self, rows: Iterable[Mapping[str, Any]]) -> None:
        from vwa.app.list_diff import compute_list_diff

        incoming = tuple(rows)
        if incoming == self.rows:
            return
        previous_len = len(self.rows)
        ops = compute_list_diff(self.rows, incoming, self._row_key)
        if not ops:
            return
        if len(ops) == 1 and ops[0].kind == 'reset':
            self.beginResetModel()
            self.rows = incoming
            self.endResetModel()
            if len(self.rows) != previous_len:
                self.countChanged.emit()
            return
        working = list(self.rows)
        for op in ops:
            if op.kind == 'remove':
                self.beginRemoveRows(QModelIndex(), op.first, op.last)
                del working[op.first : op.last + 1]
                self.rows = tuple(working)
                self.endRemoveRows()
            elif op.kind == 'insert':
                self.beginInsertRows(QModelIndex(), op.first, op.last)
                for idx in range(op.first, op.last + 1):
                    working.insert(idx, incoming[idx])
                self.rows = tuple(working)
                self.endInsertRows()
            elif op.kind == 'update':
                for idx in range(op.first, op.last + 1):
                    working[idx] = incoming[idx]
                self.rows = tuple(working)
                self.dataChanged.emit(self.index(op.first, 0), self.index(op.last, 0))
        if len(self.rows) != previous_len:
            self.countChanged.emit()

    @Slot(int, result='QVariantMap')
    def rowAt(self, row_index: int) -> dict[str, Any]:
        if 0 <= row_index < len(self.rows):
            return dict(self.rows[row_index])
        return {}

    def roleNames(self) -> dict[int, bytes]:
        return {self._first + index: name.encode() for index, (name, _) in enumerate(self.roles)}

    def rowCount(self, parent: QModelIndex | None = None) -> int:
        return 0 if (parent is not None and parent.isValid()) else len(self.rows)

    def data(self, index: QModelIndex, role: int = int(Qt.ItemDataRole.DisplayRole)) -> Any:
        if not index.isValid() or not 0 <= index.row() < len(self.rows):
            return None
        row = self.rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return row.get(self._display_field, row.get('title'))
        if self._first <= role < self._first + len(self.roles):
            return row.get(self.roles[role - self._first][1])
        return None


class FilteredListProxyModel(QSortFilterProxyModel):
    """Composable QSortFilterProxyModel for TypedDictListModel search and predicate filtering."""

    queryChanged = Signal()

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        search_fields: Iterable[str] = ('title',),
        predicate: Callable[[Mapping[str, Any]], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self._query = ''
        self._search_fields = tuple(search_fields)
        self._predicate = predicate
        self.setDynamicSortFilter(True)

    @Property(str, notify=queryChanged)
    def query(self) -> str:
        return self._query

    def _refresh_filter(self) -> None:
        if hasattr(self, 'beginFilterChange') and hasattr(self, 'endFilterChange'):
            self.beginFilterChange()
            self.endFilterChange(QSortFilterProxyModel.Direction.Rows)
        else:
            self.invalidateFilter()

    @Slot(str)
    def setQuery(self, text: str) -> None:
        cleaned = str(text or '').strip()
        if cleaned == self._query:
            return
        self._query = cleaned
        self._refresh_filter()
        self.queryChanged.emit()

    def set_predicate(self, predicate: Callable[[Mapping[str, Any]], bool] | None) -> None:
        self._predicate = predicate
        self._refresh_filter()

    def filterAcceptsRow(self, source_row: int, source_parent: QModelIndex) -> bool:
        model = self.sourceModel()
        if not isinstance(model, TypedDictListModel):
            return True
        if not 0 <= source_row < len(model.rows):
            return False
        row = model.rows[source_row]
        if self._predicate is not None and not self._predicate(row):
            return False
        if not self._query:
            return True
        needle = self._query.casefold()
        for field in self._search_fields:
            value = row.get(field)
            if value is not None and needle in str(value).casefold():
                return True
        return False


# Preserve the existing RowsModel name used by QuickBridge.
RowsModel = TypedDictListModel

__all__ = ('TypedDictListModel', 'FilteredListProxyModel', 'RowsModel')
