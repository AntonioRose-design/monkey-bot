"""Local profile catalog; deleting a profile never deletes its disk."""
import sqlite3
import uuid
from pathlib import Path

class Profiles:
    def __init__(self, root):
        root = Path(root).expanduser()
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(root / 'profiles.sqlite3')
        self.db.execute('CREATE TABLE IF NOT EXISTS profiles (id TEXT PRIMARY KEY, name TEXT NOT NULL, disk TEXT UNIQUE NOT NULL)')
        self.db.commit()

    def add(self, name, disk):
        disk = Path(disk).resolve(strict=True)
        if not disk.is_file() or not name.strip():
            raise ValueError('Name and existing disk required')
        key = uuid.uuid4().hex
        with self.db:
            self.db.execute('INSERT INTO profiles VALUES (?, ?, ?)', (key, name.strip(), str(disk)))
        return key

    def list(self):
        return self.db.execute('SELECT id, name, disk FROM profiles ORDER BY name, id').fetchall()

    def remove(self, key):
        with self.db:
            self.db.execute('DELETE FROM profiles WHERE id = ?', (key,))
