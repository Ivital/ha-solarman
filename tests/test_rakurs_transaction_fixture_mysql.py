"""Integration tests on a disposable MySQL fixture, never the RAKURS archive.

The fixture has no file input, archive schema mapping or production connection
configuration. All rows and credentials are test constants.
"""
import os
import unittest
from decimal import Decimal

ENABLED = os.environ.get("RAKURS_TRANSACTION_FIXTURE") == "1"
DB = "rakurs_ci_transaction_fixture"


@unittest.skipUnless(ENABLED, "requires disposable MySQL service in fixture CI")
class MySQLTransactionFixtureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import pymysql
        cls.mysql = pymysql
        cls.root = pymysql.connect(host="127.0.0.1", port=3306, user="root",
                                   password="fixture-root-only", database=DB,
                                   autocommit=True, connect_timeout=5)
        with cls.root.cursor() as cur:
            cur.execute("SELECT DATABASE()")
            if cur.fetchone()[0] != DB:
                raise RuntimeError("Fixture database required")
            cur.execute("CREATE TABLE fixture_measurements (fixture_key INT PRIMARY KEY, fixture_value DECIMAL(10,3) NOT NULL) ENGINE=InnoDB")
            cur.execute("CREATE TABLE fixture_commits (fixture_batch VARCHAR(32) PRIMARY KEY, row_count INT NOT NULL) ENGINE=InnoDB")
            cur.execute("CREATE USER 'fixture_writer'@'%' IDENTIFIED BY 'fixture-writer-only'")
            cur.execute("GRANT SELECT, INSERT ON rakurs_ci_transaction_fixture.fixture_measurements TO 'fixture_writer'@'%'")
            cur.execute("GRANT SELECT, INSERT ON rakurs_ci_transaction_fixture.fixture_commits TO 'fixture_writer'@'%'")

    @classmethod
    def tearDownClass(cls):
        cls.root.close()

    def setUp(self):
        self.db = self.mysql.connect(host="127.0.0.1", port=3306,
                                     user="fixture_writer", password="fixture-writer-only",
                                     database=DB, autocommit=False, connect_timeout=5)

    def tearDown(self):
        self.db.rollback()
        self.db.close()

    def test_atomic_commit_and_duplicate_batch(self):
        with self.db.cursor() as cur:
            cur.execute("INSERT INTO fixture_commits VALUES ('fixture-A',2)")
            cur.execute("INSERT INTO fixture_measurements VALUES (101,1.250),(102,2.500)")
        self.db.commit()
        with self.db.cursor() as cur:
            with self.assertRaises(self.mysql.err.IntegrityError):
                cur.execute("INSERT INTO fixture_commits VALUES ('fixture-A',2)")
        self.db.rollback()
        with self.root.cursor() as cur:
            cur.execute("SELECT fixture_key,fixture_value FROM fixture_measurements WHERE fixture_key IN (101,102) ORDER BY fixture_key")
            self.assertEqual(cur.fetchall(), ((101,Decimal("1.250")),(102,Decimal("2.500"))))
            cur.execute("SELECT row_count FROM fixture_commits WHERE fixture_batch='fixture-A'")
            self.assertEqual(cur.fetchall(), ((2,),))

    def test_conflict_rolls_back_prior_insert_and_commit_marker(self):
        with self.root.cursor() as cur:
            cur.execute("INSERT INTO fixture_measurements VALUES (201,7.000)")
        with self.db.cursor() as cur:
            cur.execute("INSERT INTO fixture_commits VALUES ('fixture-B',2)")
            cur.execute("INSERT INTO fixture_measurements VALUES (202,3.000)")
            with self.assertRaises(self.mysql.err.IntegrityError):
                cur.execute("INSERT INTO fixture_measurements VALUES (201,99.000)")
        self.db.rollback()
        with self.root.cursor() as cur:
            cur.execute("SELECT fixture_key,fixture_value FROM fixture_measurements WHERE fixture_key IN (201,202)")
            self.assertEqual(cur.fetchall(), ((201,Decimal("7.000")),))
            cur.execute("SELECT COUNT(*) FROM fixture_commits WHERE fixture_batch='fixture-B'")
            self.assertEqual(cur.fetchone()[0], 0)

    def test_writer_cannot_modify_or_delete_existing_rows(self):
        with self.root.cursor() as cur:
            cur.execute("INSERT INTO fixture_measurements VALUES (301,8.000)")
        with self.db.cursor() as cur:
            for statement in ("UPDATE fixture_measurements SET fixture_value=9 WHERE fixture_key=301",
                              "DELETE FROM fixture_measurements WHERE fixture_key=301"):
                with self.assertRaises(self.mysql.err.OperationalError) as error:
                    cur.execute(statement)
                self.assertEqual(error.exception.args[0], 1142)
        self.db.rollback()
        with self.root.cursor() as cur:
            cur.execute("SELECT fixture_value FROM fixture_measurements WHERE fixture_key=301")
            self.assertEqual(cur.fetchone(), (Decimal("8.000"),))


if __name__ == "__main__":
    unittest.main()
