-- Load into MySQL, then: atlas schema inspect --url <mysql url> --format '{{ json . }}'
-- See tests/atlas_live.py and .github/workflows/atlas.yml. Synthetic data only.
CREATE TABLE customers (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT COMMENT 'Customer id',
  email VARCHAR(255) NOT NULL COMMENT 'Login email',
  name VARCHAR(128) DEFAULT NULL,
  tier VARCHAR(16) NOT NULL DEFAULT 'free',
  created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_customers_email (email),
  KEY idx_customers_tier (tier),
  CONSTRAINT chk_customers_tier CHECK (tier IN ('free', 'pro'))
) ENGINE=InnoDB COMMENT='Enterprise customers';

CREATE TABLE order_statuses (
  code VARCHAR(24) NOT NULL COMMENT 'Status code',
  label VARCHAR(64) NOT NULL,
  PRIMARY KEY (code)
);

CREATE TABLE orders (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  customer_id BIGINT UNSIGNED NOT NULL,
  status VARCHAR(24) NOT NULL DEFAULT 'new',
  total DECIMAL(12,2) DEFAULT NULL,
  PRIMARY KEY (id),
  KEY idx_orders_status (status),
  CONSTRAINT fk_orders_customer FOREIGN KEY (customer_id) REFERENCES customers (id) ON DELETE CASCADE ON UPDATE RESTRICT,
  CONSTRAINT fk_orders_status FOREIGN KEY (status) REFERENCES order_statuses (code)
) COMMENT='Commerce orders';

CREATE TABLE order_items (
  order_id BIGINT UNSIGNED NOT NULL,
  line_no INT UNSIGNED NOT NULL,
  sku VARCHAR(64) NOT NULL,
  qty INT NOT NULL DEFAULT 1,
  PRIMARY KEY (order_id, line_no),
  CONSTRAINT fk_items_order FOREIGN KEY (order_id) REFERENCES orders (id)
);
