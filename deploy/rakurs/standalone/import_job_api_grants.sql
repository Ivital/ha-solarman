-- DBA-only. Provision this account with its own generated password and
-- REQUIRE SSL before applying grants. Verify no existing excess privileges.
USE rakurs;
GRANT EXECUTE ON PROCEDURE rakurs.rakurs_import_job_mutate
 TO 'rakurs_import_api'@'192.168.5.31';
GRANT EXECUTE ON PROCEDURE rakurs.rakurs_import_job_read
 TO 'rakurs_import_api'@'192.168.5.31';
SHOW GRANTS FOR 'rakurs_import_api'@'192.168.5.31';
SHOW GRANTS FOR 'rakurs_import_api_definer'@'localhost';
-- Never grant direct table DML to the API account.
