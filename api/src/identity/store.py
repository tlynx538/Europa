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

SCHEMA_VERSION = 2
SESSION_SECONDS = 14 * 24 * 3600
SLIDE_SECONDS = 3600
FILES = ('identity.sqlite3', 'identity.sqlite3-wal', 'identity.sqlite3-shm', 'identity.sqlite3-journal')
PROFILES = """CREATE TABLE profiles (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
    password_hash TEXT NOT NULL,
    created_at REAL NOT NULL,
    notebook_root TEXT NOT NULL,
    application_root TEXT NOT NULL,
    workspace_root TEXT NOT NULL)"""
SESSIONS = """CREATE TABLE sessions (
    token_hash TEXT PRIMARY KEY,
    profile_id TEXT NOT NULL REFERENCES profiles(id),
    created_at REAL NOT NULL,
    last_seen REAL NOT NULL,
    expires_at REAL NOT NULL)"""
USERNAME = re.compile(r'[a-z0-9][a-z0-9_.-]{2,31}')


class IdentityError(NotebookError):
    pass


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def clean_username(value):
    """Signup rule only; sign-in looks names up as stored (v1 slugs may be shorter)."""
    value = value.strip().lower()
    if not USERNAME.fullmatch(value):
        raise IdentityError('Usernames are 3 to 32 characters: letters, digits, dot, dash or underscore.', 422)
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
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('PRAGMA synchronous=FULL')
            version = self.db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1, SCHEMA_VERSION):
                raise IdentityError('Unsupported identity schema version', 503)
            if version != SCHEMA_VERSION:
                # The v1 rebuild drops the table sessions reference; FK enforcement can
                # only be switched off outside a transaction, and is checked before commit.
                with self.db:
                    self.db.execute('BEGIN IMMEDIATE')
                    if version == 0:
                        self.db.execute(PROFILES)
                        self.db.execute(SESSIONS)
                    else:
                        self._migrate_v1()
                    if self.db.execute('PRAGMA foreign_key_check').fetchall():
                        raise IdentityError('Identity database integrity check failed', 503)
                    self.db.execute(f'PRAGMA user_version={SCHEMA_VERSION}')
            self.db.execute('PRAGMA foreign_keys=ON')
            if self.db.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
                raise IdentityError('Identity database integrity check failed', 503)
        except BaseException:
            self.close()
            raise

    def _migrate_v1(self):
        # Display names go away; the v1 slug (unique, lowercase [a-z0-9-]) becomes the username.
        self.db.execute(PROFILES.replace('CREATE TABLE profiles', 'CREATE TABLE profiles_v2'))
        self.db.execute('INSERT INTO profiles_v2 SELECT id,slug,password_hash,created_at,'
                        'notebook_root,application_root,workspace_root FROM profiles')
        self.db.execute('DROP TABLE profiles')
        self.db.execute('ALTER TABLE profiles_v2 RENAME TO profiles')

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

    def create_profile(self, username, password_hash, roots, *, profile_id=None):
        """Insert a profile for a `clean_username` result.

        `roots(profile_id, first)` returns its three absolute paths; `first` is decided in
        the inserting transaction, so concurrent signups never both get the first roots."""
        profile_id = profile_id or uuid.uuid4().hex
        with self.mutex, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if self.db.execute('SELECT 1 FROM profiles WHERE username=?', (username,)).fetchone():
                raise IdentityError('That username is taken', 409)
            first = self.db.execute('SELECT 1 FROM profiles LIMIT 1').fetchone() is None
            notebook_root, application_root, workspace_root = roots(profile_id, first)
            self.db.execute('INSERT INTO profiles VALUES (?,?,?,?,?,?,?)', (
                profile_id, username, password_hash, time.time(),
                str(notebook_root), str(application_root), str(workspace_root)))
        return self.profile(profile_id)

    def profile(self, profile_id):
        with self.mutex:
            row = self.db.execute('SELECT * FROM profiles WHERE id=?', (profile_id,)).fetchone()
            return None if row is None else {k: row[k] for k in row.keys() if k != 'password_hash'}

    def verify(self, username, password):
        """Profile for a correct username (any case) and password, else None (same work either way)."""
        with self.mutex:
            row = self.db.execute('SELECT id,password_hash FROM profiles WHERE username=?',
                                  (username.strip(),)).fetchone()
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
