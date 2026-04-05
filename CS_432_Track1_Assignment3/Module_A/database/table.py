"""
table.py  –  Table abstraction backed by B+ Tree index (unchanged from prior submission)
"""
from database.bplustree import BPlusTree


class Table:
    def __init__(self, name, primary_key="id", order=4):
        self.name = name
        self.primary_key = primary_key
        self.records = {}
        self.index = BPlusTree(order)

    def insert(self, record):
        if self.primary_key not in record:
            raise ValueError("Primary key missing in record")
        key = record[self.primary_key]
        if key in self.records:
            raise ValueError(f"Duplicate primary key: {key}")
        self.records[key] = record
        self.index.insert(key, record)

    def search(self, key):
        return self.index.search(key)

    def update(self, key, new_record):
        if key not in self.records:
            return False
        self.records[key] = new_record
        self.index.update(key, new_record)
        return True

    def delete(self, key):
        if key not in self.records:
            return False
        del self.records[key]
        self.index.delete(key)
        return True

    def range_query(self, start_key, end_key):
        return self.index.range_query(start_key, end_key)

    def get_all(self):
        return list(self.records.values())

    def visualize_index(self):
        return self.index.visualize_tree()
