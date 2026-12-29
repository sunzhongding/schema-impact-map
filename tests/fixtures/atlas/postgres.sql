-- Load into PostgreSQL, then: atlas schema inspect --url <postgres url> --format '{{ json . }}'
-- See tests/atlas_live.py and .github/workflows/atlas.yml. Synthetic data only.
CREATE TABLE public.customers (
  id bigserial PRIMARY KEY,
  email varchar(255) NOT NULL UNIQUE,
  name varchar(128),
  tier varchar(16) NOT NULL DEFAULT 'free'
);
COMMENT ON TABLE public.customers IS 'Enterprise customers';
COMMENT ON COLUMN public.customers.email IS 'Login email';
CREATE INDEX idx_customers_tier ON public.customers USING btree (tier);

CREATE TABLE public.order_statuses (
  code varchar(24) PRIMARY KEY,
  label varchar(64) NOT NULL
);

CREATE TABLE public.orders (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  customer_id bigint NOT NULL REFERENCES public.customers (id) ON DELETE CASCADE,
  status varchar(24) REFERENCES public.order_statuses (code),
  total numeric(12,2)
);
CREATE UNIQUE INDEX uq_orders_status ON public.orders USING btree (status) WHERE status IS NOT NULL;

CREATE TABLE public.order_items (
  order_id bigint NOT NULL REFERENCES public.orders (id),
  line_no integer NOT NULL,
  sku varchar(64) NOT NULL,
  PRIMARY KEY (order_id, line_no)
);

CREATE SCHEMA audit;
CREATE TABLE audit.events (
  id bigserial PRIMARY KEY,
  order_id bigint NOT NULL REFERENCES public.orders (id),
  note text
);
