import json
import sqlite3
import unittest
from unittest.mock import patch

from license_store import LicenseStore, LicenseStoreError, create_license_store
from postgres_license_store import PostgresLicenseStore

from tests.support import TempDirMixin


class LicenseStoreTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        self.temp = self.make_temp_dir()
        self.path = self.temp / "licenses.json"
        self.store = LicenseStore(self.path)

    def test_activate_verify_deactivate_and_persist(self):
        self.assertTrue(self.store.activate("Owner@Example.COM", " key-123 ", "prod"))
        self.assertTrue(self.store.is_active("owner@example.com"))
        record = self.store.get_license("OWNER@EXAMPLE.COM")
        self.assertEqual(record["license_key"], "key-123")
        self.assertEqual(record["product_key"], "prod")
        self.assertEqual(record["status"], "active")

        reloaded = LicenseStore(self.path)
        self.assertTrue(reloaded.is_active("owner@example.com"))
        self.assertTrue(reloaded.deactivate("Owner@Example.com"))
        self.assertFalse(reloaded.is_active("owner@example.com"))
        self.assertEqual(reloaded.get_license("owner@example.com")["status"], "cancelled")
        self.assertIn("cancelled_at", reloaded.get_license("owner@example.com"))

    def test_reactivation_keeps_original_activation_time(self):
        self.store.activate("owner@example.com", "first")
        first = self.store.get_license("owner@example.com")
        self.store.deactivate("owner@example.com")
        self.store.activate("owner@example.com", "second")
        second = self.store.get_license("owner@example.com")
        self.assertEqual(first["activated_at"], second["activated_at"])
        self.assertIsNone(second["cancelled_at"])

    def test_invalid_activation_inputs_are_rejected(self):
        for email, key in (
            ("not-an-email", "key"),
            ("", "key"),
            ("owner@example.com", ""),
            ("owner@example.com", "   "),
        ):
            with self.subTest(email=email, key=key):
                self.assertFalse(self.store.activate(email, key))
        self.assertFalse(self.store.is_active("not-an-email"))

    def test_deactivating_unknown_license_returns_false(self):
        self.assertFalse(self.store.deactivate("nobody@example.com"))

    def test_existing_store_picks_up_changes_from_another_process(self):
        other = LicenseStore(self.path)
        self.assertTrue(other.activate("owner@example.com", "external-key"))
        self.assertTrue(self.store.is_active("owner@example.com"))
        self.assertEqual(self.store.get_license("owner@example.com")["license_key"], "external-key")

        self.assertTrue(other.deactivate("owner@example.com"))
        self.assertFalse(self.store.is_active("owner@example.com"))

    def test_corrupt_store_raises_instead_of_silently_dropping_licenses(self):
        self.path.write_text("{not-json", encoding="utf-8")
        with self.assertRaises(LicenseStoreError):
            LicenseStore(self.path)

    def test_non_object_store_raises(self):
        self.path.write_text(json.dumps(["wrong"]), encoding="utf-8")
        with self.assertRaises(LicenseStoreError):
            LicenseStore(self.path)


class PostgresLicenseStoreTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        self.temp = self.make_temp_dir()
        self.path = self.temp / "licenses.sqlite3"
        self.store = PostgresLicenseStore(
            connection_factory=lambda: sqlite3.connect(self.path, timeout=5),
            parameter_style="qmark",
        )

    def test_sql_store_lifecycle_and_persistence(self):
        self.assertTrue(
            self.store.activate("Owner@Example.com", " key-123 ", "prod")
        )
        self.assertTrue(self.store.is_active("owner@example.com"))
        record = self.store.get_license("OWNER@EXAMPLE.COM")
        self.assertEqual(record["license_key"], "key-123")
        self.assertEqual(record["product_key"], "prod")
        self.assertEqual(record["status"], "active")
        self.assertIsNone(record["cancelled_at"])

        reloaded = PostgresLicenseStore(
            connection_factory=lambda: sqlite3.connect(self.path, timeout=5),
            parameter_style="qmark",
        )
        self.assertTrue(reloaded.is_active("owner@example.com"))
        first = reloaded.get_license("owner@example.com")
        self.assertTrue(reloaded.deactivate("owner@example.com"))
        self.assertFalse(reloaded.is_active("owner@example.com"))
        cancelled = reloaded.get_license("owner@example.com")
        self.assertEqual(cancelled["status"], "cancelled")
        self.assertIsNotNone(cancelled["cancelled_at"])

        self.assertTrue(reloaded.activate("owner@example.com", "new-key"))
        reactivated = reloaded.get_license("owner@example.com")
        self.assertEqual(reactivated["status"], "active")
        self.assertEqual(reactivated["license_key"], "new-key")
        self.assertIsNone(reactivated["cancelled_at"])
        self.assertEqual(reactivated["activated_at"], first["activated_at"])

    def test_sql_store_validates_and_deactivates_unknown(self):
        self.assertFalse(self.store.activate("not-an-email", "key"))
        self.assertFalse(self.store.activate("owner@example.com", "   "))
        self.assertFalse(self.store.deactivate("nobody@example.com"))
        self.assertFalse(self.store.is_active("nobody@example.com"))
        self.assertEqual(self.store.get_license("nobody@example.com"), {})

    def test_postgres_store_requires_database_url(self):
        with self.assertRaisesRegex(LicenseStoreError, "DATABASE_URL"):
            PostgresLicenseStore()

    def test_factory_selects_json_or_postgres(self):
        json_store = create_license_store(filepath=self.temp / "fallback.json")
        self.assertIsInstance(json_store, LicenseStore)
        self.assertEqual(json_store.backend, "json")

        with patch("postgres_license_store.PostgresLicenseStore") as sql_class:
            selected = create_license_store("postgresql://example/database")
        sql_class.assert_called_once_with("postgresql://example/database")
        self.assertIs(selected, sql_class.return_value)


if __name__ == "__main__":
    unittest.main()
