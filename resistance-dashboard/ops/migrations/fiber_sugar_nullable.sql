-- Additive nullable fiber and total-sugar fields for FitDash recipe import.
-- Do NOT apply this to the Pi Turso from the agent. Apply only after a Turso backup.
--
-- Pantry ingredients live in nutrition_inventory.payload JSON.
-- Recipes live in nutrition_recipes.payload JSON.
-- Absent fiber_g or sugar_g stays unknown. This migration does not backfill 0.
--
-- SQLite/Turso JSON payloads do not need a table rewrite for new nullable keys.
-- The statements below are the additive schema record for this change.
-- They are safe to re-run: they only document the nullable keys and do not
-- rewrite existing rows.

SELECT 'fiber_g' AS nullable_field, 'nutrition_inventory.payload.ingredients[]' AS stored_on
UNION ALL
SELECT 'sugar_g', 'nutrition_inventory.payload.ingredients[]'
UNION ALL
SELECT 'fiber_g', 'nutrition_recipes.payload.ingredients[]'
UNION ALL
SELECT 'sugar_g', 'nutrition_recipes.payload.ingredients[]';
