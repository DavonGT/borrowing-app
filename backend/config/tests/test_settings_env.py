from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from config.settings.env import env_bool, env_list, postgres_database_from_env, required_env


class EnvironmentHelperTests(SimpleTestCase):
    def test_required_env_rejects_missing_or_blank(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "DJANGO_SECRET_KEY is required"):
            required_env("DJANGO_SECRET_KEY", {})
        with self.assertRaises(ImproperlyConfigured):
            required_env("DB_PASSWORD", {"DB_PASSWORD": "   "})

    def test_env_bool_parses_supported_values_and_rejects_other_text(self):
        self.assertTrue(env_bool("FLAG", False, {"FLAG": "yes"}))
        self.assertFalse(env_bool("FLAG", True, {"FLAG": "0"}))
        self.assertTrue(env_bool("FLAG", True, {}))
        with self.assertRaises(ImproperlyConfigured):
            env_bool("FLAG", False, {"FLAG": "maybe"})

    def test_env_list_splits_and_trims(self):
        self.assertEqual(env_list("HOSTS", "", {"HOSTS": " a.example, b.example ,"}), ["a.example", "b.example"])

    def test_production_database_requires_postgresql_and_credentials(self):
        base = {
            "DB_ENGINE": "django.db.backends.postgresql",
            "DB_NAME": "borrowing",
            "DB_USER": "borrowing",
            "DB_PASSWORD": "secret",
            "DB_HOST": "db.internal",
            "DB_PORT": "5432",
        }
        database = postgres_database_from_env(base)
        self.assertEqual(database["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(database["NAME"], "borrowing")

        with self.assertRaisesMessage(ImproperlyConfigured, "Production requires PostgreSQL"):
            postgres_database_from_env({**base, "DB_ENGINE": "django.db.backends.sqlite3"})
        missing_password = dict(base)
        missing_password.pop("DB_PASSWORD")
        with self.assertRaisesMessage(ImproperlyConfigured, "DB_PASSWORD is required"):
            postgres_database_from_env(missing_password)
