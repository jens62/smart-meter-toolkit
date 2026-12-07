-- Tables that receive the rtl_433 frames (see README.md in this folder).
--
-- rtl_433_events is created by telegraf with only its known columns; the other three are created
-- by hand because telegraf's SQL output cannot add columns. Safe to run again at any time:
-- everything is CREATE ... IF NOT EXISTS / ADD COLUMN IF NOT EXISTS, and adding a nullable column
-- does not change what telegraf writes. ALWAYS run this BEFORE the telegraf config that uses a
-- new column or table (a field in the Starlark known-field list without its column makes every
-- INSERT into that table fail).

SET sql_mode = 'ANSI_QUOTES';

-- Sensors: columns for fields that appear in the same frame as the temperature.
ALTER TABLE rtl_433_events
    ADD COLUMN IF NOT EXISTS moisture DOUBLE NULL,
    ADD COLUMN IF NOT EXISTS transmit VARCHAR(16) NULL;

-- Remote controls: one row per button press (repeated frames within 2 s are dropped by telegraf).
CREATE TABLE IF NOT EXISTS rtl_433_remote (
    "no" INT NOT NULL AUTO_INCREMENT,
    "host" VARCHAR(32) DEFAULT NULL,
    "topic" VARCHAR(64) DEFAULT NULL,
    "time" DATETIME(3) NOT NULL,
    "model" VARCHAR(32) NOT NULL,
    "id" INT UNSIGNED NOT NULL,
    "cmd" SMALLINT DEFAULT NULL,
    "tristate" VARCHAR(32) DEFAULT NULL,
    PRIMARY KEY ("no"),
    KEY "idx_time" ("time")
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

ALTER TABLE rtl_433_remote
    ADD COLUMN IF NOT EXISTS channel TINYINT NULL,
    ADD COLUMN IF NOT EXISTS control VARCHAR(32) NULL,
    ADD COLUMN IF NOT EXISTS zone SMALLINT NULL;

-- Known devices, one table per rtl_433 model, one typed column per JSON field (DEVICE_MODELS in telegraf).
CREATE TABLE IF NOT EXISTS rtl_433_dev_smoke_gs558 (
    "no" INT NOT NULL AUTO_INCREMENT,
    "host" VARCHAR(32) DEFAULT NULL,
    "topic" VARCHAR(64) DEFAULT NULL,
    "time" DATETIME(3) NOT NULL,
    "model" VARCHAR(32) NOT NULL,
    "id" INT UNSIGNED DEFAULT NULL,
    "unit" TINYINT UNSIGNED DEFAULT NULL,
    "learn" TINYINT UNSIGNED DEFAULT NULL,
    "code" VARCHAR(8) DEFAULT NULL,
    PRIMARY KEY ("no"),
    KEY "idx_time" ("time"),
    KEY "idx_id_time" ("id", "time")
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

CREATE TABLE IF NOT EXISTS rtl_433_dev_secplus_v1 (
    "no" INT NOT NULL AUTO_INCREMENT,
    "host" VARCHAR(32) DEFAULT NULL,
    "topic" VARCHAR(64) DEFAULT NULL,
    "time" DATETIME(3) NOT NULL,
    "model" VARCHAR(32) NOT NULL,
    "id" BIGINT UNSIGNED DEFAULT NULL,
    "id0" TINYINT UNSIGNED DEFAULT NULL,
    "id1" TINYINT UNSIGNED DEFAULT NULL,
    "switch_id" TINYINT UNSIGNED DEFAULT NULL,
    "pad_id" INT UNSIGNED DEFAULT NULL,
    "pin" VARCHAR(16) DEFAULT NULL,
    "remote_id" BIGINT UNSIGNED DEFAULT NULL,
    "button_id" VARCHAR(16) DEFAULT NULL,
    "fixed" VARCHAR(16) DEFAULT NULL,
    "rolling" VARCHAR(16) DEFAULT NULL,
    PRIMARY KEY ("no"),
    KEY "idx_time" ("time"),
    KEY "idx_id_time" ("id", "time")
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

CREATE TABLE IF NOT EXISTS rtl_433_dev_regency_remote (
    "no" INT NOT NULL AUTO_INCREMENT,
    "host" VARCHAR(32) DEFAULT NULL,
    "topic" VARCHAR(64) DEFAULT NULL,
    "time" DATETIME(3) NOT NULL,
    "model" VARCHAR(32) NOT NULL,
    "type" VARCHAR(16) DEFAULT NULL,
    "channel" TINYINT UNSIGNED DEFAULT NULL,
    "command" VARCHAR(32) DEFAULT NULL,
    "value" VARCHAR(32) DEFAULT NULL,
    "mic" VARCHAR(10) DEFAULT NULL,
    PRIMARY KEY ("no"),
    KEY "idx_time" ("time"),
    KEY "idx_channel_time" ("channel", "time")
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;

-- Alarm table: whatever telegraf could not place anywhere else (a new model, a new field, a frame
-- without a required field). It should be empty; a new row is a reason to look (Grafana alert).
CREATE TABLE IF NOT EXISTS rtl_433_unknown (
    "no" INT NOT NULL AUTO_INCREMENT,
    "time" DATETIME(3) NOT NULL,
    "host" VARCHAR(32) DEFAULT NULL,
    "topic" VARCHAR(64) DEFAULT NULL,
    "model" VARCHAR(64) DEFAULT NULL,
    "id" BIGINT DEFAULT NULL,
    "payload" LONGTEXT NOT NULL CHECK (JSON_VALID("payload")),
    PRIMARY KEY ("no"),
    KEY "idx_time" ("time")
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci;
