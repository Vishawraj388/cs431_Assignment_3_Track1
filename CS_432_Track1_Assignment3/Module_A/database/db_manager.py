"""
db_manager.py  –  DatabaseManager (unchanged from prior submission)
"""
from database.table import Table


class DatabaseManager:
    def __init__(self):
        self._tables = {}

    def create_table(self, name, primary_key="id", order=4):
        if name in self._tables:
            raise ValueError(f"Table '{name}' already exists")
        self._tables[name] = Table(name, primary_key=primary_key, order=order)
        return self._tables[name]

    def get_table(self, name):
        if name not in self._tables:
            raise KeyError(f"Table '{name}' does not exist")
        return self._tables[name]

    def drop_table(self, name):
        if name not in self._tables:
            raise KeyError(f"Table '{name}' does not exist")
        del self._tables[name]

    def list_tables(self):
        return list(self._tables.keys())
