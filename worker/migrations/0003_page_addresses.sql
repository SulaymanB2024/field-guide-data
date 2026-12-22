-- Distinct street addresses on the page, so a manager's list is not credited to one property.
ALTER TABLE price_sets ADD COLUMN addresses INTEGER NOT NULL DEFAULT 0;

-- A property page that now lists homes near Seattle. Its facts stay, but its rents are not published.
UPDATE price_sets SET rents='[]', rent_count=0 WHERE source_id='housing-9d05d728da6c4fbda3f8';
UPDATE source_state SET paused=1, pause_reason='wrong_area' WHERE id='housing-9d05d728da6c4fbda3f8';
