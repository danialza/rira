DROP TABLE IF EXISTS orders;

CREATE TABLE orders (
    order_id TEXT PRIMARY KEY,
    customer_name TEXT NOT NULL,
    items_summary TEXT NOT NULL,
    total_gbp TEXT NOT NULL,
    status TEXT NOT NULL,
    delivery_address TEXT NOT NULL,
    updated_via TEXT NOT NULL DEFAULT 'checkout',
    updated_version INTEGER NOT NULL DEFAULT 1
);

INSERT INTO orders (order_id, customer_name, items_summary, total_gbp, status, delivery_address, updated_via, updated_version) VALUES
('1038', 'Liam O''Connor', 'Braille Tactile Labeler + USB-C Dock', '£149.00', 'Preparing Dispatch', '72 Camden High St, London NW1 0LT', 'checkout', 1),
('1040', 'Amira Patel', 'Ergonomic Mechanical Split Keyboard', '£189.00', 'Preparing Dispatch', '19 King''s Rd, Chelsea, London SW3 4RP', 'checkout', 1),
('1042', 'Sara Rahimi', 'Smart Acoustic Desk Lamp + MagSafe Stand', '£124.00', 'Preparing Dispatch', '14 Bishopsgate, City of London, London EC2N 4BQ', 'checkout', 1);
