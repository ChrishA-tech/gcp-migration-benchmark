CREATE TABLE orders (
    order_id INT64 NOT NULL,
    customer_id INT64 NOT NULL,
    amount_cents INT64 NOT NULL
) PRIMARY KEY (order_id);
