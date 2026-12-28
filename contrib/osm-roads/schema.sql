-- osm_roads schema
-- Shared, brand-agnostic PostGIS road index.

CREATE EXTENSION IF NOT EXISTS postgis;

CREATE TABLE IF NOT EXISTS road_segments (
    id          bigserial PRIMARY KEY,
    osm_id      bigint,
    state       text NOT NULL CHECK (state IN ('AL', 'AK', 'AZ', 'AR', 'CA', 'CO', 'CT', 'DE', 'DC', 'FL', 'GA', 'HI', 'ID', 'IL', 'IN', 'IA', 'KS', 'KY', 'LA', 'ME', 'MD', 'MA', 'MI', 'MN', 'MS', 'MO', 'MT', 'NE', 'NV', 'NH', 'NJ', 'NM', 'NY', 'NC', 'ND', 'OH', 'OK', 'OR', 'PA', 'PR', 'RI', 'SC', 'SD', 'TN', 'TX', 'UT', 'VT', 'VA', 'VI', 'WA', 'WV', 'WI', 'WY')),
    name        text,
    ref         text,
    highway     text,
    oneway      text,
    length_m    double precision,
    geom        geometry(LineString, 5070) NOT NULL
);

CREATE TABLE IF NOT EXISTS road_db_meta (
    state         text PRIMARY KEY CHECK (state IN ('AL', 'AK', 'AZ', 'AR', 'CA', 'CO', 'CT', 'DE', 'DC', 'FL', 'GA', 'HI', 'ID', 'IL', 'IN', 'IA', 'KS', 'KY', 'LA', 'ME', 'MD', 'MA', 'MI', 'MN', 'MS', 'MO', 'MT', 'NE', 'NV', 'NH', 'NJ', 'NM', 'NY', 'NC', 'ND', 'OH', 'OK', 'OR', 'PA', 'PR', 'RI', 'SC', 'SD', 'TN', 'TX', 'UT', 'VT', 'VA', 'VI', 'WA', 'WV', 'WI', 'WY')),
    source_file   text,
    source_date   timestamptz,
    source_md5    text,
    loaded_at     timestamptz,
    segment_count bigint
);

CREATE INDEX IF NOT EXISTS road_segments_geom_gix
    ON road_segments USING GIST (geom);

CREATE INDEX IF NOT EXISTS road_segments_state_idx
    ON road_segments (state);

CREATE UNIQUE INDEX IF NOT EXISTS road_segments_unique_idx
    ON road_segments (state, osm_id, geom);
