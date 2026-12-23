"""repair_wp_yoast_migration.py 的纯逻辑回归测试。

运行：
    python -X utf8 -m unittest discover -s wp/woocommerce/woo_df/sh/tests -p "test_repair_wp_yoast_migration.py" -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SH_DIR = Path(__file__).resolve().parent.parent
if str(SH_DIR) not in sys.path:
    sys.path.insert(0, str(SH_DIR))

from repair_wp_yoast_migration import (
    build_indexable_update_sql,
    build_permalink_hash_update_sql,
    build_replace_expression,
    build_seo_links_update_sql,
    derive_old_domains,
    normalize_host,
)


class RepairYoastMigrationTest(unittest.TestCase):
    def test_normalize_host_strips_scheme_path_port_and_www(self) -> None:
        self.assertEqual(
            normalize_host("https://WWW.Old.Example.com:8443/path"),
            "old.example.com",
        )
        self.assertEqual(normalize_host("old.example.com"), "old.example.com")

    def test_derive_old_domains_merges_and_filters(self) -> None:
        domains = derive_old_domains(
            "new.example.com",
            ["explicit.example.com", "www.New.Example.com"],
            [
                "old.example.com",
                "www.explicit.example.com",
                "old.example.com",
                "not a domain",
                "localhost",
                "www.frenchhoneyfarm.com",
            ],
        )
        self.assertEqual(
            domains,
            [
                "explicit.example.com",
                "old.example.com",
                "frenchhoneyfarm.com",
            ],
        )

    def test_replace_expression_covers_plain_and_escaped_variants(self) -> None:
        expression = build_replace_expression(
            "permalink", "old.example.com", "new.example.org", "7"
        )
        for variant in (
            "http://old.example.com",
            "https://old.example.com",
            "http://www.old.example.com",
            "https://www.old.example.com",
        ):
            self.assertIn(f"'{variant}/'", expression)
            self.assertIn(f"'{variant}\"'", expression)
            self.assertIn(f"'{variant},'", expression)
            self.assertIn(f"CONCAT('{variant}', CHAR(92))", expression)
        self.assertIn("CONCAT('https:', CHAR(92), '/', CHAR(92), '/', 'old.example.com')", expression)
        self.assertIn("CONCAT('https:', CHAR(92), '/', CHAR(92), '/', 'www.new.example.org')", expression)
        self.assertIn("'__YOAST_MIGRATION_URL_7__'", expression)
        self.assertIn("'https://www.new.example.org'", expression)
        self.assertIn("REPLACE(", expression)
        self.assertNotIn("CHAR_LENGTH", expression)

    def test_replace_expression_replaces_bare_path_host(self) -> None:
        expression = build_replace_expression(
            "open_graph_image_meta", "old.example.com", "new.example.org"
        )
        self.assertIn("'/old.example.com/'", expression)
        self.assertIn("'/www.old.example.com/'", expression)
        self.assertIn("'/new.example.org/'", expression)
        self.assertIn("'old.example.com/'", expression)
        self.assertIn("'new.example.org/'", expression)

    def test_replace_expression_rejects_unknown_column_and_invalid_domains(self) -> None:
        with self.assertRaises(ValueError):
            build_replace_expression("title", "old.example.com", "new.example.org")
        with self.assertRaises(ValueError):
            build_replace_expression("permalink", "bad domain", "new.example.org")
        with self.assertRaises(ValueError):
            build_replace_expression("permalink", "old.example.com", "new.example.org; DROP TABLE x")

    def test_indexable_update_sql_targets_present_columns(self) -> None:
        sql, params = build_indexable_update_sql(
            "wordpress_db",
            "wp_",
            ["permalink", "twitter_image", "open_graph_image"],
            "old.example.com",
            "new.example.org",
            "2",
        )
        self.assertIn("UPDATE `wordpress_db`.`wp_yoast_indexable`", sql)
        for column in ("permalink", "twitter_image", "open_graph_image"):
            self.assertIn(f"`{column}` = REPLACE(", sql)
            self.assertIn(f"`{column}` LIKE %s", sql)
        self.assertNotIn("`canonical`", sql)
        self.assertEqual(params, ["%old.example.com%"] * 3)

    def test_seo_links_update_sql_uses_url_column(self) -> None:
        sql, params = build_seo_links_update_sql(
            "wordpress_db", "wp_", "old.example.com", "new.example.org", "3"
        )
        self.assertIn("UPDATE `wordpress_db`.`wp_yoast_seo_links`", sql)
        self.assertIn("SET `url` = REPLACE(", sql)
        self.assertEqual(params, ["%old.example.com%"])

    def test_permalink_hash_uses_byte_length_and_md5(self) -> None:
        sql = build_permalink_hash_update_sql("wordpress_db", "wp_")
        self.assertIn("CONCAT(LENGTH(`permalink`), ':', MD5(`permalink`))", sql)
        self.assertIn("`permalink_hash` IS NULL OR `permalink_hash` <>", sql)

    def test_invalid_table_prefix_rejected(self) -> None:
        with self.assertRaises(ValueError):
            build_indexable_update_sql(
                "db", "wp_;DROP", ["permalink"], "old.example.com", "new.example.org"
            )
        with self.assertRaises(ValueError):
            build_seo_links_update_sql(
                "db", "bad-prefix", "old.example.com", "new.example.org"
            )


if __name__ == "__main__":
    unittest.main()
