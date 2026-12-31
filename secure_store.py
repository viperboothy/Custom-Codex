"""Only the current user's native credential store can persist API keys.

One generic password per verified account and Codex profile. Its search attributes
are public, so they contain only an application ID and an opaque scope. Keys are
inside the secret value, never in a filename, command line, log or setting.
"""
import ctypes as c
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import sys

from locations import BUNDLE, MAC, WINDOWS


class StorageError(Exception):
    """Only fixed, user-facing messages may leave the native adapter."""


class Unconfirmed(StorageError):
    """An OS write reported success, but we could not verify the value."""


STORE_NAME = ("Windows Credential Manager" if WINDOWS else "macOS Keychain" if MAC else
              "KDE Wallet" if "KDE" in os.getenv("XDG_CURRENT_DESKTOP", "").upper() else
              "system keyring")
UNAVAILABLE = f"Could not access {STORE_NAME}. Unlock it and retry, or use a session-only key."
_APP = "Custom Codex"
_PTR = c.c_void_p
_STR = c.c_char_p
_INT = c.c_int
_OUT = c.POINTER(_PTR)


def scope_id(account, profile, directory):
    if not account or not profile:
        raise StorageError("Sign in to remember keys on this device.")
    data = [account, profile, os.path.normcase(str(Path(directory).resolve()))]
    return hashlib.sha256(json.dumps(data, ensure_ascii=True).encode()).hexdigest()


def _function(lib, name, result, *args):
    fn = getattr(lib, name)
    fn.restype = result
    fn.argtypes = list(args)
    return fn


def _linux(scope, operation, payload):
    """Use libsecret's Secret Service API directly. Never use a file backend."""
    try:
        lib = c.CDLL("libsecret-1.so.0")
    except OSError:
        if not BUNDLE:
            raise
        lib = c.CDLL(str(BUNDLE / "keyring" / "libsecret-1.so.0"))
    glib = c.CDLL("libglib-2.0.so.0")
    gobject = c.CDLL("libgobject-2.0.so.0")
    unref = _function(gobject, "g_object_unref", None, _PTR)
    free_error = _function(glib, "g_error_free", None, _PTR)
    new_table = _function(glib, "g_hash_table_new", _PTR, _PTR, _PTR)
    insert = _function(glib, "g_hash_table_insert", _INT, _PTR, _STR, _STR)
    free_table = _function(glib, "g_hash_table_unref", None, _PTR)
    get_service = _function(lib, "secret_service_get_sync", _PTR, _INT, _PTR, _OUT)
    new_value = _function(lib, "secret_value_new", _PTR, _STR, c.c_ssize_t, _STR)
    free_value = _function(lib, "secret_value_unref", None, _PTR)
    get_text = _function(lib, "secret_value_get_text", _STR, _PTR)
    lookup = _function(lib, "secret_service_lookup_sync", _PTR, _PTR, _PTR, _PTR, _PTR, _OUT)
    store = _function(lib, "secret_service_store_sync", _INT, _PTR, _PTR, _PTR, _STR, _STR, _PTR, _PTR, _OUT)
    remove = _function(lib, "secret_service_clear_sync", _INT, _PTR, _PTR, _PTR, _PTR, _OUT)
    search = _function(lib, "secret_service_search_sync", _PTR, _PTR, _PTR, _PTR, _INT, _PTR, _OUT)
    free_list = _function(glib, "g_list_free_full", None, _PTR, _PTR)

    def checked(fn, *args):
        error = _PTR()
        out = fn(*args, None, c.byref(error))
        if error:
            free_error(error)
            raise StorageError(UNAVAILABLE)
        return out

    with ExitStack() as stack:
        service = checked(get_service, 2)  # SECRET_SERVICE_OPEN_SESSION
        if not service:
            raise StorageError(UNAVAILABLE)
        stack.callback(unref, service)
        attrs = new_table(glib.g_str_hash, glib.g_str_equal)
        stack.callback(free_table, attrs)
        # Keep both key and value bytes alive until after the native call.
        attributes = {b"application": b"local.customcodex.desktop",
                      b"purpose": b"api-v1", b"scope": scope.encode("ascii")}
        for k, value in attributes.items():
            insert(attrs, k, value)
        args = (service, None, attrs)
        if operation == "write":
            value = new_value(payload, len(payload), b"text/plain")
            if not value:
                raise StorageError(UNAVAILABLE)
            stack.callback(free_value, value)
            label = f"{_APP} API keys ({scope[:10]})".encode()
            if not checked(store, *args, None, label, value):
                raise StorageError(UNAVAILABLE)
        elif operation == "delete":
            # clear_sync removes unlocked matches only. A locked item must
            # never be reported as successfully forgotten.
            checked(remove, *args)
            items = checked(search, *args, 1)  # SECRET_SEARCH_ALL
            if items:
                free_list(items, unref)
                raise StorageError(UNAVAILABLE)
        else:
            value = checked(lookup, *args)
            if value:
                stack.callback(free_value, value)
                return get_text(value)
    return None


def _windows(scope, operation, payload):
    from ctypes import wintypes as w

    class Credential(c.Structure):
        _fields_ = [("Flags", w.DWORD), ("Type", w.DWORD), ("TargetName", w.LPWSTR),
                    ("Comment", w.LPWSTR), ("LastWritten", w.FILETIME), ("CredentialBlobSize", w.DWORD),
                    ("CredentialBlob", _PTR), ("Persist", w.DWORD), ("AttributeCount", w.DWORD),
                    ("Attributes", _PTR), ("TargetAlias", w.LPWSTR), ("UserName", w.LPWSTR)]

    dll = c.WinDLL("advapi32", use_last_error=True)
    ptr = c.POINTER(Credential)
    read = _function(dll, "CredReadW", w.BOOL, w.LPCWSTR, w.DWORD, w.DWORD, c.POINTER(ptr))
    write = _function(dll, "CredWriteW", w.BOOL, ptr, w.DWORD)
    remove = _function(dll, "CredDeleteW", w.BOOL, w.LPCWSTR, w.DWORD, w.DWORD)
    release = _function(dll, "CredFree", None, _PTR)
    target = f"{_APP}/api-v1/{scope}"
    if operation == "write":
        if len(payload) > 2560:
            raise StorageError("These keys exceed Windows Credential Manager's entry size.")
        buffer = c.create_string_buffer(payload)
        try:
            # CRED_TYPE_GENERIC, CRED_PERSIST_LOCAL_MACHINE (current user only).
            cred = Credential(Type=1, TargetName=target, UserName=_APP, Persist=2,
                              CredentialBlobSize=len(payload), CredentialBlob=c.cast(buffer, _PTR))
            if not write(c.byref(cred), 0):
                raise StorageError(UNAVAILABLE)
        finally:
            c.memset(buffer, 0, len(buffer))
    elif operation == "delete":
        if not remove(target, 1, 0) and c.get_last_error() != 1168:
            raise StorageError(UNAVAILABLE)
    else:
        item = ptr()
        if not read(target, 1, 0, c.byref(item)):
            if c.get_last_error() == 1168:  # ERROR_NOT_FOUND
                return None
            raise StorageError(UNAVAILABLE)
        try:
            return c.string_at(item.contents.CredentialBlob, item.contents.CredentialBlobSize)
        finally:
            release(item)


def _mac(scope, operation, payload):
    """Use the login keychain without putting a password in security(1) arguments."""
    root = "/System/Library/Frameworks/"
    cf = c.CDLL(root + "CoreFoundation.framework/CoreFoundation")
    sec = c.CDLL(root + "Security.framework/Security")
    release = _function(cf, "CFRelease", None, _PTR)
    string = _function(cf, "CFStringCreateWithCString", _PTR, _PTR, _STR, c.c_uint32)
    binary = _function(cf, "CFDataCreate", _PTR, _PTR, _STR, c.c_long)
    length = _function(cf, "CFDataGetLength", c.c_long, _PTR)
    address = _function(cf, "CFDataGetBytePtr", _PTR, _PTR)
    dictionary = _function(cf, "CFDictionaryCreateMutable", _PTR, _PTR, c.c_long, _PTR, _PTR)
    put = _function(cf, "CFDictionarySetValue", None, _PTR, _PTR, _PTR)
    copy = _function(sec, "SecItemCopyMatching", _INT, _PTR, _OUT)
    update = _function(sec, "SecItemUpdate", _INT, _PTR, _PTR)
    add = _function(sec, "SecItemAdd", _INT, _PTR, _OUT)
    delete = _function(sec, "SecItemDelete", _INT, _PTR)

    def constant(key):
        return _PTR.in_dll(sec, "kSec" + key)

    with ExitStack() as stack:
        def own(item):
            if not item:
                raise StorageError(UNAVAILABLE)
            stack.callback(release, item)
            return item

        def new_dict():
            # The dictionary borrows entries. The stack owns all created objects.
            return own(dictionary(None, 0, None, None))

        service = own(string(None, b"Custom Codex API keys", 0x08000100))
        account = own(string(None, scope.encode("ascii"), 0x08000100))
        query = new_dict()
        put(query, constant("Class"), constant("ClassGenericPassword"))
        put(query, constant("AttrService"), service)
        put(query, constant("AttrAccount"), account)
        put(query, constant("AttrSynchronizable"), _PTR.in_dll(cf, "kCFBooleanFalse"))
        if operation == "write":
            value = own(binary(None, payload, len(payload)))
            attrs = new_dict()
            put(attrs, constant("ValueData"), value)
            status = update(query, attrs)
            if status == -25300:  # errSecItemNotFound
                put(query, constant("ValueData"), value)
                status = add(query, None)
        elif operation == "delete":
            status = delete(query)
            if status == -25300:
                return None
        else:
            put(query, constant("ReturnData"), _PTR.in_dll(cf, "kCFBooleanTrue"))
            value = _PTR()
            status = copy(query, c.byref(value))
            if status == -25300:
                return None
            if status == 0:
                own(value)
                return c.string_at(address(value), length(value))
        if status:
            raise StorageError(UNAVAILABLE)


def _access(scope, operation, payload=None):
    if len(scope) != 64 or any(ch not in "0123456789abcdef" for ch in scope):
        raise StorageError("Invalid credential scope.")
    try:
        adapter = _windows if WINDOWS else _mac if MAC else _linux if sys.platform.startswith("linux") else None
        if adapter is None:
            raise StorageError("Secure storage is unavailable on this system.")
        return adapter(scope, operation, payload)
    except StorageError:
        raise
    except Exception:
        raise StorageError(UNAVAILABLE) from None


def read(scope):
    blob = _access(scope, "read")
    try:
        if not blob or len(blob) > 16384:
            raise ValueError
        data = json.loads(blob)
        if (not isinstance(data, dict) or not data or set(data) - {"project", "admin"} or
                not all(isinstance(v, str) and v for v in data.values())):
            raise ValueError
        return data
    except (ValueError, RecursionError):
        raise StorageError(f"Saved keys unavailable. Unlock {STORE_NAME} or replace the saved keys.") from None


def replace(scope, keys):
    if keys:
        if set(keys) - {"project", "admin"} or not all(isinstance(v, str) and v for v in keys.values()):
            raise StorageError("Invalid credential selection.")
        payload = json.dumps(keys, separators=(",", ":")).encode()
        if len(payload) > 16384:
            raise StorageError("These keys are too large to save securely.")
        _access(scope, "write", payload)
        try:
            if _access(scope, "read") == payload:
                return
        except StorageError:
            pass
        raise Unconfirmed("Could not confirm the saved keys. Unlock the credential store and retry.")
    else:
        _access(scope, "delete")
