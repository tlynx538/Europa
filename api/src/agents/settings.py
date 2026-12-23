"""Per-account Assistant settings: `assistant.json` in the account's private application root.

The file holds the provider choice, model, base URL and the API key. It is created 0600 and
replaced atomically through the private directory descriptor; nothing here logs or returns
the key. Environment variables (including api/.env, copied into os.environ at startup) win
field by field over saved values.
"""
import json
import os
import stat
import uuid

from notebooks.store import NotebookError

FILE = 'assistant.json'
LIMIT = 16 * 1024
PROVIDERS = ('off', 'demo', 'openrouter', 'openai')
FIELDS = ('provider', 'model', 'base_url', 'api_key')
# Field -> environment variable that overrides it.
ENV = {'provider': 'EUROPA_AGENT_PROVIDER', 'model': 'EUROPA_AGENT_MODEL', 'base_url': 'EUROPA_AGENT_BASE_URL'}
# Any of these in the environment means the saved key is not used.
KEY_ENV = ('EUROPA_AGENT_API_KEY', 'OPENROUTER_API_KEY', 'OPENAI_API_KEY')


class SettingsError(NotebookError):
    pass


def _safe(fd):
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1:
        raise SettingsError('Unsafe Assistant settings file', 503)


def read(fd):
    """Saved values; missing file means nothing saved. Unknown keys and non-strings are dropped."""
    try:
        handle = os.open(FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        return {}
    except OSError as exc:
        raise SettingsError('Unsafe Assistant settings file', 503) from exc
    try:
        _safe(handle)
        with os.fdopen(handle, 'rb', closefd=False) as stream:
            data = stream.read(LIMIT + 1)
    finally:
        os.close(handle)
    if len(data) > LIMIT:
        raise SettingsError('Assistant settings file is too large', 503)
    try:
        value = json.loads(data)
    except (ValueError, UnicodeError):
        raise SettingsError('Assistant settings file is not valid JSON', 503) from None
    if not isinstance(value, dict):
        raise SettingsError('Assistant settings file is not valid JSON', 503)
    saved = {key: value[key] for key in FIELDS if isinstance(value.get(key), str)}
    if saved.get('provider') not in PROVIDERS:
        saved.pop('provider', None)
    return saved


def write(fd, values):
    """Atomically replace the file with `values` (only FIELDS; empty strings are dropped)."""
    data = json.dumps({key: values[key] for key in FIELDS if values.get(key)}).encode()
    try:
        existing = os.open(FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise SettingsError('Unsafe Assistant settings file', 503) from exc
    else:
        try:
            _safe(existing)
        finally:
            os.close(existing)
    temporary = '.assistant-' + uuid.uuid4().hex + '.tmp'
    handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
    try:
        with os.fdopen(handle, 'wb', closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(handle)
        os.replace(temporary, FILE, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)
    finally:
        os.close(handle)
        try:
            os.unlink(temporary, dir_fd=fd)
        except FileNotFoundError:
            pass


def effective_env(saved, environ):
    """The variables `configured_provider` reads: environment values, then saved ones where unset."""
    env = {name: environ[name] for name in (*ENV.values(), *KEY_ENV) if name in environ}
    for field, name in ENV.items():
        value = saved.get(field, '')
        if name not in env and value and not (field == 'provider' and value == 'off'):
            env[name] = value
    if not any(name in env for name in KEY_ENV) and saved.get('api_key'):
        env['EUROPA_AGENT_API_KEY'] = saved['api_key']
    return env


def off_reason(saved, environ):
    """Why no provider is selected, in the words the settings form shows after "Off ·"."""
    if ENV['provider'] in environ:
        return 'Turned off by an environment variable'
    return 'Turned off in Assistant settings' if saved.get('provider') == 'off' else 'Not set up yet'


def locked(environ, injected=False):
    """Fields the environment (or an app-injected provider) decides; the form shows them disabled."""
    if injected:
        return list(FIELDS)
    fields = [field for field, name in ENV.items() if name in environ]
    if any(name in environ for name in KEY_ENV):
        fields.append('api_key')
    return fields
