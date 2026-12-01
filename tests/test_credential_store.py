from __future__ import annotations

import ctypes
import unittest
from unittest.mock import Mock, patch

from autoquiz import credential_store as store


class CredentialStoreTests(unittest.TestCase):
    def setUp(self):
        self.values = {}
        self.last_error = 0
        self.api = Mock()
        self.api.CredWriteW.side_effect = self.write
        self.api.CredReadW.side_effect = self.read
        self.api.CredDeleteW.side_effect = self.delete
        api_patch = patch.object(store, "_credential_api", return_value=self.api)
        error_patch = patch.object(ctypes, "get_last_error", lambda: self.last_error, create=True)
        api_patch.start()
        error_patch.start()
        self.addCleanup(error_patch.stop)
        self.addCleanup(api_patch.stop)

    def write(self, pointer, flags):
        credential = ctypes.cast(pointer, store._CredentialPointer).contents
        self.assertEqual(flags, 0)
        self.assertEqual(credential.Type, store._CRED_TYPE_GENERIC)
        self.assertEqual(credential.Persist, store._CRED_PERSIST_LOCAL_MACHINE)
        self.values[credential.TargetName] = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
        return True

    def read(self, target, kind, flags, output):
        if target not in self.values:
            self.last_error = store._ERROR_NOT_FOUND
            return False
        value = self.values[target]
        self.blob = ctypes.create_string_buffer(value)
        self.credential = store._Credential(CredentialBlobSize=len(value), CredentialBlob=ctypes.addressof(self.blob))
        ctypes.cast(output, ctypes.POINTER(store._CredentialPointer))[0] = ctypes.pointer(self.credential)
        return True

    def delete(self, target, kind, flags):
        if target not in self.values:
            self.last_error = store._ERROR_NOT_FOUND
            return False
        del self.values[target]
        return True

    def test_load_replace_and_remove_are_independent_by_provider(self):
        self.assertIsNone(store.load_api_key("deepseek"))
        store.save_api_key("deepseek", "  fixture-deepseek  ")
        store.save_api_key("kimi", "fixture-kimi")
        self.assertEqual(store.load_api_key("deepseek"), "fixture-deepseek")
        self.assertEqual(store.load_api_key("kimi"), "fixture-kimi")

        store.save_api_key("deepseek", "fixture-replacement")
        self.assertEqual(store.load_api_key("deepseek"), "fixture-replacement")
        store.delete_api_key("deepseek")
        store.delete_api_key("deepseek")
        self.assertIsNone(store.load_api_key("deepseek"))
        self.assertEqual(store.load_api_key("kimi"), "fixture-kimi")
        self.assertEqual(self.api.CredFree.call_count, 4)

    def test_invalid_values_are_rejected_without_calling_windows(self):
        for value in ("  ", "bad\0value", "x" * (store._MAX_BLOB_BYTES + 1)):
            with self.subTest(size=len(value)):
                with self.assertRaisesRegex(store.CredentialStoreError, "API Key 格式无效"):
                    store.save_api_key("deepseek", value)
        self.api.CredWriteW.assert_not_called()

    def test_system_failure_does_not_expose_key_in_error_text(self):
        self.api.CredWriteW.side_effect = None
        self.api.CredWriteW.return_value = False
        with self.assertRaises(store.CredentialStoreError) as failed:
            store.save_api_key("deepseek", "fixture-sensitive-value")
        self.assertNotIn("fixture-sensitive-value", str(failed.exception))

        self.api.CredReadW.side_effect = None
        self.api.CredReadW.return_value = False
        self.last_error = 5
        with self.assertRaisesRegex(store.CredentialStoreError, "无法读取|无法从"):
            store.load_api_key("deepseek")


if __name__ == "__main__":
    unittest.main()
