-- =====================================================================
--  BARANGAY EVACUATION MONITORING SYSTEM
--  Database schema for XAMPP (MariaDB / MySQL)
-- =====================================================================

CREATE DATABASE IF NOT EXISTS `barangay_evacuation`
  CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

USE `barangay_evacuation`;

-- ---------------------------------------------------------------------
--  This script is safe to import into an existing database: it only
--  creates missing tables/indexes and never drops data.
-- ---------------------------------------------------------------------


-- =====================================================================
--  BARANGAYS
-- =====================================================================
CREATE TABLE IF NOT EXISTS `barangays` (
  `id`                INT AUTO_INCREMENT PRIMARY KEY,
  `name`              VARCHAR(150) NOT NULL,
  `evacuation_center` VARCHAR(150) DEFAULT NULL,
  `camera_index`      INT          DEFAULT 0,
  `created_at`        TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;


-- =====================================================================
--  USERS
-- =====================================================================
CREATE TABLE IF NOT EXISTS `users` (
  `id`          INT AUTO_INCREMENT PRIMARY KEY,
  `barangay_id` INT          DEFAULT NULL COMMENT 'NULL for SUPERADMIN accounts',
  `username`    VARCHAR(100) NOT NULL UNIQUE,
  `password`    VARCHAR(255) NOT NULL COMMENT 'werkzeug pbkdf2/scrypt hash',
  `fullname`    VARCHAR(150) NOT NULL DEFAULT 'Administrator',
  `role`        VARCHAR(30)  NOT NULL DEFAULT 'ADMIN' COMMENT 'ADMIN | SUPERADMIN',
  `is_active`   TINYINT(1)   NOT NULL DEFAULT 1,
  `created_at`  TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT `fk_user_barangay`
    FOREIGN KEY (`barangay_id`) REFERENCES `barangays` (`id`)
    ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE INDEX `idx_users_barangay` ON `users` (`barangay_id`);


-- =====================================================================
--  RESIDENTS
-- =====================================================================
CREATE TABLE IF NOT EXISTS `residents` (
  `id`            INT AUTO_INCREMENT PRIMARY KEY,
  `barangay_id`   INT          NOT NULL,
  `resident_id`   VARCHAR(30)  NOT NULL COMMENT 'e.g. RES-0001',
  `fullname`      VARCHAR(150) NOT NULL,
  `age`           INT          DEFAULT NULL,
  `gender`        VARCHAR(20)  DEFAULT NULL,
  `contact`       VARCHAR(50)  DEFAULT NULL,
  `address`       VARCHAR(255) DEFAULT NULL,
  `family_name`   VARCHAR(150) NOT NULL,
  `status`        VARCHAR(30)  NOT NULL DEFAULT 'NOT EVACUATED'
                  COMMENT 'NOT EVACUATED | SAFE | MISSING',
  `photo_count`   INT          NOT NULL DEFAULT 0,
  `last_seen_at`  DATETIME     DEFAULT NULL,
  `notes`         VARCHAR(255) DEFAULT NULL,
  `registered_at` TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE KEY `uniq_resident_per_barangay` (`barangay_id`, `resident_id`),
  CONSTRAINT `fk_resident_barangay`
    FOREIGN KEY (`barangay_id`) REFERENCES `barangays` (`id`)
    ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE INDEX `idx_residents_status`  ON `residents` (`status`);
CREATE INDEX `idx_residents_family`  ON `residents` (`family_name`);
CREATE INDEX `idx_residents_brg`     ON `residents` (`barangay_id`);


-- =====================================================================
--  FACE_ENCODINGS
-- =====================================================================
CREATE TABLE IF NOT EXISTS `face_encodings` (
  `id`          INT AUTO_INCREMENT PRIMARY KEY,
  `resident_id` INT         NOT NULL,
  `encoding`    BLOB        NOT NULL COMMENT '128 x float32 = 512 bytes',
  `model`       VARCHAR(50) NOT NULL DEFAULT 'sface-128',
  `created_at`  TIMESTAMP   NOT NULL DEFAULT CURRENT_TIMESTAMP,
  CONSTRAINT `fk_encoding_resident`
    FOREIGN KEY (`resident_id`) REFERENCES `residents` (`id`)
    ON DELETE CASCADE ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE INDEX `idx_encodings_resident` ON `face_encodings` (`resident_id`);


-- =====================================================================
--  EVACUATION_EVENTS
-- =====================================================================
CREATE TABLE IF NOT EXISTS `evacuation_events` (
  `id`               INT AUTO_INCREMENT PRIMARY KEY,
  `barangay_id`      INT          NOT NULL,
  `event_name`       VARCHAR(150) NOT NULL,
  `disaster_type`    VARCHAR(120) DEFAULT NULL,
  `started_at`       DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `ended_at`         DATETIME     DEFAULT NULL,
  `status`           VARCHAR(20)  NOT NULL DEFAULT 'ACTIVE' COMMENT 'ACTIVE | CLOSED',
  `total_registered` INT          NOT NULL DEFAULT 0,
  `total_safe`       INT          NOT NULL DEFAULT 0,
  CONSTRAINT `fk_event_barangay`
    FOREIGN KEY (`barangay_id`) REFERENCES `barangays` (`id`)
    ON DELETE RESTRICT ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE INDEX `idx_events_barangay` ON `evacuation_events` (`barangay_id`);


-- =====================================================================
--  EVACUATION_RECORDS
-- =====================================================================
CREATE TABLE IF NOT EXISTS `evacuation_records` (
  `id`            INT AUTO_INCREMENT PRIMARY KEY,
  `barangay_id`   INT          NOT NULL,
  `event_id`      INT          DEFAULT NULL,
  `resident_id`   INT          DEFAULT NULL,
  `resident_code` VARCHAR(30)  DEFAULT NULL,
  `fullname`      VARCHAR(150) DEFAULT NULL,
  `family_name`   VARCHAR(150) DEFAULT NULL,
  `checkin_time`  DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `status`        VARCHAR(30)  NOT NULL DEFAULT 'SAFE',
  `confidence`    DECIMAL(6,4) DEFAULT NULL COMMENT 'face distance (lower = better)',
  `method`        VARCHAR(30)  NOT NULL DEFAULT 'FACE' COMMENT 'FACE | MANUAL',
  `snapshot`      VARCHAR(255) DEFAULT NULL,
  CONSTRAINT `fk_record_barangay`
    FOREIGN KEY (`barangay_id`) REFERENCES `barangays` (`id`)
    ON DELETE RESTRICT ON UPDATE CASCADE,
  CONSTRAINT `fk_record_resident`
    FOREIGN KEY (`resident_id`) REFERENCES `residents` (`id`)
    ON DELETE SET NULL ON UPDATE CASCADE,
  CONSTRAINT `fk_record_event`
    FOREIGN KEY (`event_id`) REFERENCES `evacuation_events` (`id`)
    ON DELETE SET NULL ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE INDEX `idx_records_time`      ON `evacuation_records` (`checkin_time`);
CREATE INDEX `idx_records_event`     ON `evacuation_records` (`event_id`);
CREATE INDEX `idx_records_resident`  ON `evacuation_records` (`resident_id`);
CREATE INDEX `idx_records_barangay`  ON `evacuation_records` (`barangay_id`);


-- =====================================================================
--  SYSTEM_LOGS
-- =====================================================================
CREATE TABLE IF NOT EXISTS `system_logs` (
  `id`          INT AUTO_INCREMENT PRIMARY KEY,
  `barangay_id` INT          DEFAULT NULL,
  `log_time`    DATETIME     NOT NULL DEFAULT CURRENT_TIMESTAMP,
  `level`       VARCHAR(20)  NOT NULL DEFAULT 'INFO',
  `message`     VARCHAR(500) NOT NULL,
  CONSTRAINT `fk_log_barangay`
    FOREIGN KEY (`barangay_id`) REFERENCES `barangays` (`id`)
    ON DELETE SET NULL ON UPDATE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
