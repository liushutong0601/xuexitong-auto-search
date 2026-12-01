"""Keep API keys in the current user's Windows Credential Manager."""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from functools import lru_cache


class CredentialStoreError(RuntimeError):
    """The system could not read or update a saved API key."""


_TARGETS = {"deepseek": "AutoQuiz/API/DeepSeek", "kimi": "AutoQuiz/API/Kimi"}
_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_MAX_BLOB_BYTES = 5 * 512
_ERROR_NOT_FOUND = 1168


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.c_void_p),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


_CredentialPointer = ctypes.POINTER(_Credential)


@lru_cache(maxsize=1)
def _credential_api():
    if sys.platform != "win32":
        raise CredentialStoreError("保存 API Key 需要 Windows 凭据管理器。")
    try:
        api = ctypes.WinDLL("advapi32", use_last_error=True)
        api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.POINTER(_CredentialPointer)]
        api.CredReadW.restype = wintypes.BOOL
        api.CredWriteW.argtypes = [_CredentialPointer, wintypes.DWORD]
        api.CredWriteW.restype = wintypes.BOOL
        api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        api.CredDeleteW.restype = wintypes.BOOL
        api.CredFree.argtypes = [ctypes.c_void_p]
        api.CredFree.restype = None
    except (OSError, AttributeError):
        raise CredentialStoreError("Windows 凭据管理器不可用。") from None
    return api


def _target(provider: str) -> str:
    try:
        return _TARGETS[provider]
    except KeyError:
        raise CredentialStoreError("无法识别 API 服务商。") from None


def load_api_key(provider: str) -> str | None:
    """Read a previously saved key, or return None if one is absent."""
    target = _target(provider)
    api = _credential_api()
    pointer = _CredentialPointer()
    if not api.CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
        if ctypes.get_last_error() == _ERROR_NOT_FOUND:
            return None
        raise CredentialStoreError("无法从 Windows 凭据管理器读取 API Key。")

    try:
        credential = pointer.contents
        size = credential.CredentialBlobSize
        if not 0 < size <= _MAX_BLOB_BYTES or not credential.CredentialBlob:
            raise CredentialStoreError("Windows 保存的 API Key 格式无效。")
        try:
            return ctypes.string_at(credential.CredentialBlob, size).decode("utf-8")
        except UnicodeDecodeError:
            raise CredentialStoreError("Windows 保存的 API Key 格式无效。") from None
    finally:
        api.CredFree(pointer)


def save_api_key(provider: str, key: str) -> None:
    """Save or replace one provider's key on this machine."""
    target = _target(provider)
    try:
        value = key.strip().encode("utf-8")
    except UnicodeEncodeError:
        raise CredentialStoreError("API Key 格式无效。") from None
    if not value or b"\0" in value or len(value) > _MAX_BLOB_BYTES:
        raise CredentialStoreError("API Key 格式无效。")

    api = _credential_api()
    buffer = ctypes.create_string_buffer(value)
    credential = _Credential(
        Type=_CRED_TYPE_GENERIC,
        TargetName=target,
        CredentialBlobSize=len(value),
        CredentialBlob=ctypes.addressof(buffer),
        Persist=_CRED_PERSIST_LOCAL_MACHINE,
    )
    try:
        if not api.CredWriteW(ctypes.byref(credential), 0):
            raise CredentialStoreError("无法将 API Key 保存到 Windows 凭据管理器。")
    finally:
        ctypes.memset(buffer, 0, len(buffer))


def delete_api_key(provider: str) -> None:
    """Remove a saved key, including when it has already been removed."""
    target = _target(provider)
    api = _credential_api()
    if not api.CredDeleteW(target, _CRED_TYPE_GENERIC, 0) and ctypes.get_last_error() != _ERROR_NOT_FOUND:
        raise CredentialStoreError("无法从 Windows 凭据管理器删除 API Key。")
