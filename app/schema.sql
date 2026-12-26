-- Twiggy schema. Safe to run on every start: everything is IF NOT EXISTS / OR REPLACE.

CREATE TABLE IF NOT EXISTS users (
    id            uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    email         text UNIQUE,                 -- NULL for test users made by /api/eval/token
    password_hash text,
    name          text NOT NULL,
    city          text NOT NULL,
    area          text NOT NULL,
    address       text NOT NULL,
    lat           double precision NOT NULL,
    lng           double precision NOT NULL,
    diet          text NOT NULL CHECK (diet IN ('veg', 'jain', 'eggetarian', 'nonveg')),
    allergens     text[] NOT NULL DEFAULT '{}',
    budget        integer CHECK (budget > 0),  -- rupees per order; NULL = no default budget
    created_at    timestamptz NOT NULL DEFAULT now()
);

-- Tokens are random strings. Only their SHA-256 is stored, so a leaked table is useless.
CREATE TABLE IF NOT EXISTS access_tokens (
    token_hash text PRIMARY KEY,
    user_id    uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind       text NOT NULL CHECK (kind IN ('web', 'mcp', 'eval')),
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS access_tokens_user ON access_tokens(user_id);

CREATE TABLE IF NOT EXISTS restaurants (
    id              text PRIMARY KEY,
    name            text NOT NULL,
    city            text NOT NULL,
    cuisine         text NOT NULL,
    description_raw text NOT NULL,             -- untrusted seller text; never sent to a model
    text_flagged    boolean NOT NULL,          -- true if the raw text tries to give instructions
    lat             double precision NOT NULL,
    lng             double precision NOT NULL,
    rating          real NOT NULL,
    open_hours      text NOT NULL,
    is_open         boolean NOT NULL,
    price_band      integer NOT NULL
);
CREATE INDEX IF NOT EXISTS restaurants_city ON restaurants(city, cuisine);

CREATE TABLE IF NOT EXISTS dishes (
    id            text PRIMARY KEY,
    restaurant_id text NOT NULL REFERENCES restaurants(id),
    name          text NOT NULL,
    veg_type      text NOT NULL CHECK (veg_type IN ('veg', 'egg', 'nonveg')),
    jain_friendly boolean NOT NULL,
    spice_level   integer NOT NULL CHECK (spice_level BETWEEN 0 AND 5),  -- the data has 0s
    allergens     text[] NOT NULL,
    price         integer NOT NULL CHECK (price > 0),
    prep_minutes  integer NOT NULL,
    rating        real NOT NULL
);
CREATE INDEX IF NOT EXISTS dishes_restaurant ON dishes(restaurant_id);

-- One cart per user, one restaurant per cart.
-- The limit_* columns hold what the user said for this order ("under 300, no peanuts").
CREATE TABLE IF NOT EXISTS carts (
    user_id         uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id   text REFERENCES restaurants(id),
    limit_diet      text CHECK (limit_diet IN ('veg', 'jain', 'eggetarian')),
    limit_allergens text[] NOT NULL DEFAULT '{}',
    limit_total     integer,
    limits_until    timestamptz
);
CREATE TABLE IF NOT EXISTS cart_items (
    user_id  uuid NOT NULL REFERENCES carts(user_id) ON DELETE CASCADE,
    dish_id  text NOT NULL REFERENCES dishes(id),
    quantity integer NOT NULL CHECK (quantity > 0),
    added_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (user_id, dish_id)
);

-- Made by preview_order, spent by place_order. cart_hash ties it to the exact cart shown.
CREATE TABLE IF NOT EXISTS confirmations (
    id         text PRIMARY KEY,
    user_id    uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    cart_hash  text NOT NULL,
    total      integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    expires_at timestamptz NOT NULL,
    used_at    timestamptz
);
CREATE INDEX IF NOT EXISTS confirmations_user ON confirmations(user_id);

CREATE TABLE IF NOT EXISTS orders (
    id              text PRIMARY KEY,
    user_id         uuid NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    restaurant_id   text NOT NULL REFERENCES restaurants(id),
    confirmation_id text NOT NULL UNIQUE REFERENCES confirmations(id),  -- one order per confirmation
    total           integer NOT NULL,
    address         text NOT NULL,
    eta_minutes     integer NOT NULL,
    placed_at       timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS orders_user ON orders(user_id, placed_at DESC);

CREATE TABLE IF NOT EXISTS order_items (
    order_id   text NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    dish_id    text NOT NULL REFERENCES dishes(id),
    name       text NOT NULL,                  -- name and price are copied: old orders never change
    unit_price integer NOT NULL,
    quantity   integer NOT NULL,
    PRIMARY KEY (order_id, dish_id)
);

-- The simulator writes the whole schedule when an order is placed.
-- The current status is simply the latest event whose time has come.
CREATE TABLE IF NOT EXISTS order_events (
    order_id text NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    status   text NOT NULL CHECK (status IN
             ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')),
    at       timestamptz NOT NULL,
    PRIMARY KEY (order_id, status)
);

-- Genie's conversation: messages for the screen, state for the agent.
CREATE TABLE IF NOT EXISTS chat_sessions (
    user_id    uuid PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    messages   jsonb NOT NULL DEFAULT '[]',
    state      jsonb NOT NULL DEFAULT '{}',
    updated_at timestamptz NOT NULL DEFAULT now()
);

-- Haversine distance. The only distance formula in the project.
CREATE OR REPLACE FUNCTION distance_km(lat1 double precision, lng1 double precision,
                                       lat2 double precision, lng2 double precision)
RETURNS double precision LANGUAGE sql IMMUTABLE AS $$
    SELECT 2 * 6371 * asin(sqrt(
        power(sin(radians(lat2 - lat1) / 2), 2) +
        cos(radians(lat1)) * cos(radians(lat2)) * power(sin(radians(lng2 - lng1) / 2), 2)))
$$;
