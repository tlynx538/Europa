"""Local profiles and browser sessions in `{EUROPA_APPLICATION_ROOT}/identity.sqlite3`.

The file sits beside application.sqlite3 and uses that store's private, owner-locked
directory descriptor. Passwords are argon2 hashes; session cookies are stored only as
SHA-256 digests. Neither a hash nor a password is ever returned or logged.
"""
import hashlib
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import threading
import time
import uuid

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from notebooks.store import NotebookError

SCHEMA_VERSION = 1
SESSION_SECONDS = 14 * 24 * 3600
SLIDE_SECONDS = 3600
FILES = ('identity.sqlite3', 'identity.sqlite3-wal', 'identity.sqlite3-shm', 'identity.sqlite3-journal')
SCHEMA = [
    """CREATE TABLE profiles (
        id TEXT PRIMARY KEY,
        slug TEXT NOT NULL UNIQUE,
        display_name TEXT NOT NULL COLLATE NOCASE UNIQUE,
        password_hash TEXT NOT NULL,
        created_at REAL NOT NULL,
        notebook_root TEXT NOT NULL,
        application_root TEXT NOT NULL,
        workspace_root TEXT NOT NULL)""",
    """CREATE TABLE sessions (
        token_hash TEXT PRIMARY KEY,
        profile_id TEXT NOT NULL REFERENCES profiles(id),
        created_at REAL NOT NULL,
        last_seen REAL NOT NULL,
        expires_at REAL NOT NULL)""",
]
PUBLIC = ('id', 'display_name', 'slug')


class IdentityError(NotebookError):
    pass


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def clean_name(value):
    value = value.strip()
    if not 1 <= len(value) <= 40 or any(ord(c) < 32 for c in value):
        raise IdentityError('Name must be 1 to 40 characters', 422)
    return value


def check_password(value):
    if not 8 <= len(value) <= 200:
        raise IdentityError('Password must be 8 to 200 characters', 422)
    return value


class IdentityStore:
    def __init__(self, boundary, root):
        """`boundary` is the ApplicationStore's owner-locked NotebookStore for `root`."""
        self.root = Path(root).expanduser().absolute()
        self.mutex = threading.RLock()
        self.hasher = PasswordHasher()
        self._dummy = self.hasher.hash(secrets.token_urlsafe(16))
        self.db = None
        for name in FILES:
            try:
                fd = os.open(name, os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=boundary.fd)
            except FileNotFoundError:
                if name != FILES[0]:
                    continue
                fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=boundary.fd)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
                    raise IdentityError('Unsafe identity database', 503)
            finally:
                os.close(fd)
        try:
            self.db = sqlite3.connect(self.root / FILES[0], timeout=5, check_same_thread=False)
            self.db.row_factory = sqlite3.Row
            self.db.execute('PRAGMA foreign_keys=ON')
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('PRAGMA synchronous=FULL')
            version = self.db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, SCHEMA_VERSION):
                raise IdentityError('Unsupported identity schema version', 503)
            if version == 0:
                with self.db:
                    for statement in SCHEMA:
                        self.db.execute(statement)
                    self.db.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
            if self.db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise IdentityError('Identity database integrity check failed', 503)
        except BaseException:
            self.close()
            raise

    def close(self):
        with self.mutex:
            if self.db is not None:
                self.db.close()
                self.db = None

    # ------------------------------------------------------------------ profiles
    def needs_setup(self):
        with self.mutex:
            return self.db.execute('SELECT 1 FROM profiles LIMIT 1').fetchone() is None

    def hash_password(self, password):
        return self.hasher.hash(check_password(password))

    def _slug(self, name, profile_id):
        slug = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:40]
        if not slug or self.db.execute('SELECT 1 FROM profiles WHERE slug=?', (slug,)).fetchone():
            slug = f'{slug}-{profile_id[:8]}' if slug else profile_id[:8]
        return slug

    def create_profile(self, display_name, password_hash, roots, *, first=False, profile_id=None):
        """Insert a profile. `roots(profile_id)` returns its three absolute paths.

        `first=True` refuses when any profile exists (setup is one-shot)."""
        name = clean_name(display_name)
        profile_id = profile_id or uuid.uuid4().hex
        with self.mutex, self.db:
            if first and self.db.execute('SELECT 1 FROM profiles LIMIT 1').fetchone():
                raise IdentityError('Europa already has an account', 409)
            if self.db.execute('SELECT 1 FROM profiles WHERE display_name=?', (name,)).fetchone():
                raise IdentityError('That name is already used', 409)
            notebook_root, application_root, workspace_root = roots(profile_id)
            self.db.execute('INSERT INTO profiles VALUES (?,?,?,?,?,?,?,?)', (
                profile_id, self._slug(name, profile_id), name, password_hash, time.time(),
                str(notebook_root), str(application_root), str(workspace_root)))
            return self.profile(profile_id)

    def profile(self, profile_id):
        with self.mutex:
            row = self.db.execute('SELECT * FROM profiles WHERE id=?', (profile_id,)).fetchone()
            return None if row is None else {k: row[k] for k in row.keys() if k != 'password_hash'}

    def verify(self, display_name, password):
        """Profile for a correct name and password, else None (same work either way)."""
        with self.mutex:
            row = self.db.execute('SELECT id,password_hash FROM profiles WHERE display_name=?',
                                  (display_name.strip(),)).fetchone()
        try:
            self.hasher.verify(row['password_hash'] if row else self._dummy, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return None
        return self.profile(row['id']) if row else None

    # ------------------------------------------------------------------ sessions
    def create_session(self, profile_id):
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self.mutex, self.db:
            self.db.execute('DELETE FROM sessions WHERE expires_at<?', (now,))
            self.db.execute('INSERT INTO sessions VALUES (?,?,?,?,?)',
                            (token_hash(token), profile_id, now, now, now + SESSION_SECONDS))
        return token

    def session(self, token):
        """Profile for a live session token; slides expiry at most once an hour."""
        if not token or len(token) > 256:
            return None
        digest = token_hash(token)
        now = time.time()
        with self.mutex:
            row = self.db.execute('SELECT * FROM sessions WHERE token_hash=?', (digest,)).fetchone()
            if row is None or row['expires_at'] <= now:
                return None
            if now - row['last_seen'] > SLIDE_SECONDS:
                with self.db:
                    self.db.execute('UPDATE sessions SET last_seen=?,expires_at=? WHERE token_hash=?',
                                    (now, now + SESSION_SECONDS, digest))
            return self.profile(row['profile_id'])

    def delete_session(self, token):
        if not token:
            return
        with self.mutex, self.db:
            self.db.execute('DELETE FROM sessions WHERE token_hash=?', (token_hash(token),))
