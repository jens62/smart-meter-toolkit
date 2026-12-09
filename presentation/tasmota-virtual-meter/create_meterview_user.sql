-- Read-only database user for tasmota_manual.php (SELECT on the one table the page reads).
-- Replace <password> (e.g. `openssl rand -hex 16`) and <db_name>, run as root: sudo mysql < create_meterview_user.sql
-- Single quotes on purpose: with sql_mode ANSI_QUOTES, "..." would be read as an identifier.
CREATE USER IF NOT EXISTS 'meterview'@'localhost' IDENTIFIED BY '<password>';
GRANT SELECT ON <db_name>.tasmota_DB2090_SENSOR TO 'meterview'@'localhost';
